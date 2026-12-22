"""Run static WPT testharness pages in fresh RV8 renderer processes."""

import argparse
import json
import mimetypes
import subprocess
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
WPT = (ROOT / 'third_party/servo/tests/wpt/tests').resolve()
RENDERER = ROOT / 'target/release/rv8-conformance-renderer'
# A module that never loads can silently skip registering its tests.
SMOKE_MINIMUMS = {
    'dom/nodes/Document-getElementById.html': 18,
    'dom/nodes/Document-createTextNode.html': 6,
    'dom/nodes/Element-children.html': 2,
    'dom/nodes/Element-classlist.html': 1420,
    'dom/nodes/Node-childNodes.html': 6,
    'dom/nodes/Node-cloneNode.html': 135,
    'dom/nodes/Node-lookupNamespaceURI.html': 75,
    'dom/nodes/Node-nodeValue.html': 7,
    'dom/nodes/Node-textContent.html': 81,
    'dom/nodes/MutationObserver-childList.html': 38,
    'dom/nodes/MutationObserver-attributes.html': 42,
    'html/dom/documents/resource-metadata-management/document-compatmode-03.html': 1,
    'html/semantics/document-metadata/the-title-element/title.text-01.html': 1,
    'html/semantics/scripting-1/the-script-element/module/imports.html': 5,
    'html/semantics/scripting-1/the-script-element/module/duplicated-imports-1.html': 1,
    'html/semantics/scripting-1/the-script-element/module/compilation-error-1.html': 1,
    'html/semantics/scripting-1/the-script-element/module/import-subgraph-404.html': 1,
}

# WPT reserves testharnessreport.js for the browser vendor's reporter.
REPORT = b'''
window.__rv8_wpt = 'pending';
window.add_completion_callback(function(tests, harness) {
    window.__rv8_wpt = JSON.stringify({
        status: harness.format_status(), message: harness.message, stack: harness.stack,
        tests: tests.map(t => [t.format_status(), t.name, t.message])
    });
});
'''


def local_file(name):
    path = (WPT / name).resolve()
    if path.is_relative_to(WPT) and path.is_file():
        return path


class WPTServer(ThreadingHTTPServer):
    # A single module graph can burst past Python's five pending connections.
    request_queue_size = 64


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        name = unquote(urlsplit(self.path).path).lstrip('/')
        path = local_file(name)
        if not path:
            self.send_error(404)
            return
        body = REPORT if name == 'resources/testharnessreport.js' else path.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(name)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def request(child, **command):
    print(json.dumps(command), file=child.stdin, flush=True)
    for line in child.stdout:
        if line.startswith('RV8:'):
            reply = json.loads(line[4:])
            if 'Err' in reply:
                reason = reply['Err']
                if reason.startswith(('JavaScript evaluation timed out', 'load did not finish within',
                                      'no frame arrived within')):
                    raise TimeoutError(reason)
                raise RuntimeError(reason)
            return reply['Ok']
    raise RuntimeError('renderer exited without a reply')


def run(url, timeout, renderer):
    with subprocess.Popen([renderer], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding='utf-8', bufsize=0) as child:
        # Bound even a blocked Navigate or Evaluate, not just the polling loop.
        deadline = time.monotonic() + timeout
        timer = threading.Timer(timeout, child.kill)
        timer.start()
        stage = 'navigation'
        try:
            request(child, Navigate=url)
            stage = 'testharness completion'
            while True:
                result = request(child, Evaluate="window.__rv8_wpt || 'missing'")
                if result == 'missing':
                    raise RuntimeError('testharness reporter did not load')
                if result != 'pending':
                    return json.loads(result)
                time.sleep(0.1)
        except (RuntimeError, BrokenPipeError):
            if time.monotonic() >= deadline:
                raise TimeoutError(f'{stage} exceeded {timeout}s page budget') from None
            raise
        finally:
            timer.cancel()
            child.kill()


def report(name, result):
    counts = Counter(status for status, _, _ in result['tests'])
    harness = result['status']
    if harness == 'Timeout' or counts['Timeout']:
        outcome = 'TIMEOUT'
    elif harness != 'OK' or not counts:
        outcome = 'ERROR'
    elif len(result['tests']) < SMOKE_MINIMUMS.get(name, 1):
        outcome = 'ERROR'
        print(f"Incomplete report: expected at least {SMOKE_MINIMUMS[name]} subtests for {name}")
    elif set(counts) != {'Pass'}:
        outcome = 'FAIL'
    else:
        outcome = 'PASS'
    print(outcome, name, f'harness={harness}', dict(counts), result.get('message') or '')
    if result.get('stack'):
        print(result['stack'])
    for status, title, message in result['tests']:
        if status != 'Pass':
            print(' ', status, title, message or '')
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--renderer', type=Path, default=RENDERER)
    parser.add_argument('pages', nargs='*', help='paths relative to WPT tests/')
    parser.add_argument('--dom-nodes', action='store_true',
                        help='run dom/nodes HTML pages that include the WPT reporter')
    parser.add_argument('--timeout', type=int, default=20, help='seconds per page')
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error('timeout must be positive')
    if args.dom_nodes:
        if args.pages:
            parser.error('choose --dom-nodes or individual pages')
        args.pages = sorted(str(p.relative_to(WPT)) for p in (WPT / 'dom/nodes').glob('*.html')
                            if b'testharnessreport.js' in p.read_bytes())
        if not args.pages:
            parser.error('no dom/nodes tests found; check the Servo submodule')
    elif not args.pages:
        args.pages = list(SMOKE_MINIMUMS)
    for page in args.pages:
        if Path(page).is_absolute() or not page.endswith('.html') or not local_file(page):
            parser.error(f'expected a local WPT HTML file: {page}')
    totals = Counter()
    subtests = Counter()
    with WPTServer(('127.0.0.1', 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for page in args.pages:
            try:
                result = run(f'http://127.0.0.1:{server.server_port}/{quote(page)}', args.timeout, args.renderer)
                outcome = report(page, result)
                subtests.update(status for status, _, _ in result['tests'])
            except TimeoutError as error:
                outcome = 'TIMEOUT'
                print(outcome, page, error)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
                outcome = 'ERROR'
                print(outcome, page, error)
            totals[outcome] += 1
        server.shutdown()
    print('Reported subtests:', dict(subtests))
    print('Pages:', dict(totals))
    return int(totals['PASS'] != len(args.pages))


if __name__ == '__main__':
    raise SystemExit(main())
