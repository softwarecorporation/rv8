"""Run static WPT testharness pages in fresh RV8 renderer processes."""

import argparse
import json
import mimetypes
import re
import subprocess
import threading
import time
from collections import Counter
from contextlib import ExitStack
from html import escape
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
    'dom/nodes/Node-properties.html': 726,
    'dom/nodes/Node-textContent.html': 81,
    'dom/nodes/remove-unscopable.html': 6,
    'dom/nodes/MutationObserver-childList.html': 38,
    'dom/nodes/MutationObserver-attributes.html': 42,
    'html/dom/documents/resource-metadata-management/document-compatmode-03.html': 1,
    'html/semantics/document-metadata/the-title-element/title.text-01.html': 1,
    'html/semantics/scripting-1/the-script-element/module/imports.html': 5,
    'html/semantics/scripting-1/the-script-element/module/duplicated-imports-1.html': 1,
    'html/semantics/scripting-1/the-script-element/module/compilation-error-1.html': 1,
    'html/semantics/scripting-1/the-script-element/module/import-subgraph-404.html': 1,
    'webidl/ecmascript-binding/class-string-interface.any.html': 8,
    'webidl/ecmascript-binding/builtin-function-properties.any.html': 3,
    'webidl/ecmascript-binding/class-string-iterator-prototype-object.any.html': 5,
    'webidl/ecmascript-binding/default-iterator-object.html': 3,
    'webidl/ecmascript-binding/iterator-invalidation-foreach.html': 3,
    'webidl/ecmascript-binding/iterator-prototype-object.html': 4,
}

# WPT reserves testharnessreport.js for the browser vendor's reporter.
REPORT = b'''
globalThis.__rv8_wpt = 'pending';
globalThis.add_completion_callback(function(tests, harness) {
    globalThis.__rv8_wpt = JSON.stringify({
        status: harness.format_status(), message: harness.message, stack: harness.stack,
        tests: tests.map(t => [t.format_status(), t.name, t.message])
    });
});
'''


def local_file(name):
    path = (WPT / name).resolve()
    if path.is_relative_to(WPT) and path.is_file():
        return path


def window_page(script):
    """Static subset of WPT tools/serve/serve.py's AnyHtmlHandler."""
    meta = []
    globals_seen = False
    for line in local_file(script).read_text(encoding='utf-8-sig').splitlines():
        match = re.match(r'^//\s*META:\s*(\w*)=(.*)$', line)
        if not match:
            break
        key, value = match.groups()
        if key == 'global':
            if not globals_seen and value and 'window' not in map(str.strip, value.split(',')):
                raise ValueError(f'{script} does not target window')
            globals_seen = True
        elif key == 'title':
            meta.append(f'<title>{escape(value)}</title>')
        elif key == 'timeout' and value == 'long':
            meta.append('<meta name=timeout content=long>')
        else:
            raise ValueError(f'{script}: unsupported META {key}={value}')
    return f'''<!doctype html><meta charset=utf-8>{''.join(meta)}
<script>self.GLOBAL = {{isWindow: () => true, isWorker: () => false, isShadowRealm: () => false}};</script>
<script src="/resources/testharness.js"></script>
<script src="/resources/testharnessreport.js"></script>
<div id=log></div><script src="/{quote(script)}"></script>'''.encode()


class WPTServer(ThreadingHTTPServer):
    # A single module graph can burst past Python's five pending connections.
    request_queue_size = 64


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        name = unquote(urlsplit(self.path).path).lstrip('/')
        body = self.server.generated.get(name)
        if body is None:
            path = local_file(name)
            if not path:
                self.send_error(404)
                return
            body = path.read_bytes()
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
                result = request(child, Evaluate="globalThis.__rv8_wpt || 'missing'")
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


def run_reference(url, timeout, browser):
    from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout

    with browser.new_context(viewport={'width': 800, 'height': 600}) as context:
        page = context.new_page()
        deadline = time.monotonic() + timeout
        try:
            page.goto(url, timeout=timeout * 1000)
            result = page.wait_for_function(
                "() => globalThis.__rv8_wpt !== 'pending' && globalThis.__rv8_wpt",
                timeout=max(1, (deadline - time.monotonic()) * 1000))
            return json.loads(result.json_value())
        except PlaywrightTimeout as error:
            raise TimeoutError(str(error)) from error
        except Error as error:
            raise RuntimeError(str(error)) from error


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
    engines = parser.add_mutually_exclusive_group()
    engines.add_argument('--renderer', type=Path, default=RENDERER)
    engines.add_argument('--reference', choices=['chromium', 'webkit', 'firefox'],
                         help='run the same pages in a Playwright reference browser instead of RV8')
    parser.add_argument('pages', nargs='*', help='paths relative to WPT tests/')
    suites = parser.add_mutually_exclusive_group()
    suites.add_argument('--dom-nodes', action='store_true',
                        help='run dom/nodes HTML pages that include the WPT reporter')
    suites.add_argument('--webidl', action='store_true',
                        help='run static HTTP WebIDL ECMAScript binding pages and window .any.js tests')
    parser.add_argument('--timeout', type=int, default=20, help='seconds per page')
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error('timeout must be positive')
    if args.dom_nodes or args.webidl:
        if args.pages:
            parser.error('choose a suite or individual pages')
        directory = 'dom/nodes' if args.dom_nodes else 'webidl/ecmascript-binding'
        for path in sorted((WPT / directory).glob('*')):
            if args.webidl and '.https.' in path.name:
                continue
            if args.webidl and path.name.endswith('.any.js'):
                args.pages.append(str(path.relative_to(WPT).with_suffix('.html')))
            elif path.suffix == '.html' and b'testharnessreport.js' in path.read_bytes():
                args.pages.append(str(path.relative_to(WPT)))
        if not args.pages:
            parser.error(f'no {directory} tests found; check the Servo submodule')
    elif not args.pages:
        args.pages = list(SMOKE_MINIMUMS)
    generated = {'resources/testharnessreport.js': REPORT}
    for page in args.pages:
        if page.endswith('.any.html') and not local_file(page):
            script = page.removesuffix('.html') + '.js'
            if not Path(page).is_absolute() and local_file(script):
                try:
                    generated[page] = window_page(script)
                except ValueError as error:
                    parser.error(str(error))
                continue
        if Path(page).is_absolute() or not page.endswith('.html') or not local_file(page):
            parser.error(f'expected a local WPT HTML file or window .any.html URL: {page}')
    totals = Counter()
    subtests = Counter()
    with ExitStack() as stack, WPTServer(('127.0.0.1', 0), Handler) as server:
        if args.reference:
            from playwright.sync_api import sync_playwright

            driver = stack.enter_context(sync_playwright())
            browser = stack.enter_context(getattr(driver, args.reference).launch(headless=True))
            print(args.reference, browser.version)
        server.generated = generated
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for page in args.pages:
            try:
                url = f'http://127.0.0.1:{server.server_port}/{quote(page)}'
                if args.reference:
                    result = run_reference(url, args.timeout, browser)
                else:
                    result = run(url, args.timeout, args.renderer)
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
