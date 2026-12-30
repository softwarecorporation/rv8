#!/usr/bin/env python3
"""Run the pinned, unmodified Speedometer 3.1 on macOS, one engine at a time.

The default checks compatibility without retaining scores. Only --score at
850x650 can export the suite's own validated results. No downloads or builds.
"""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import fcntl
from functools import partial
import hashlib
from http.client import HTTPConnection
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import site
import subprocess
import sys
import tarfile
import tempfile
from threading import Lock, Thread
import time
import traceback


DRIVER = Path(__file__).resolve()
PIN = '1386415be8fef2f6b6bbdbe1828872471c5d802a'
ARCHIVE_SHA = 'cfefa818d7789ed2f2b9f3f1bf608cc35e4e8241489eef47049296ce92791313'
ENGINES = ('rv8', 'ladybird', 'chromium', 'webkit', 'firefox')
CHROME = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
VIEWPORT = (850, 650)
FRAME = (800, 600)
COMPLETE = {'iterations': 10, 'workloads': 20, 'steps': 580, 'valid': True}


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def verify_suite(archive_path, root, *, extract=False):
    suite = root / f'Speedometer-{PIN}'
    data = archive_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA or suite.is_symlink():
        raise ValueError('Unexpected Speedometer archive or root')
    files = set()
    with tarfile.open(fileobj=BytesIO(data), mode='r:gz') as archive:
        if archive.pax_headers.get('comment') != PIN:
            raise ValueError('Unexpected archive revision')
        for member in archive:
            path = root / member.name
            if path.is_symlink() or not path.resolve().is_relative_to(suite):
                raise ValueError(f'Unsafe path: {member.name}')
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError(f'Unexpected archive entry: {member.name}')
            contents = archive.extractfile(member).read()
            if extract:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('xb') as target:
                    target.write(contents)
            if path.read_bytes() != contents:
                raise ValueError(f'Changed asset: {member.name}')
            files.add(path)
    actual = {p for p in suite.rglob('*') if p.is_file() or p.is_symlink()}
    if len(files) != 1118 or actual != files:
        raise ValueError('Unexpected extracted asset set')
    return suite


def workloads(root):
    text = (root / 'resources/tests.mjs').read_text(encoding='utf-8')
    items = re.search(r'const numberOfItemsToAdd = (\d+);', text)[1]
    suites = {}
    required = {'/', '/resources/main.mjs', '/resources/tests.mjs', '/resources/benchmark-runner.mjs'}
    for suite in text.split('Suites.push({')[1:]:
        if 'disabled: true' in suite:
            continue
        name = re.search(r'\bname: "([^"]+)"', suite)[1]
        url = re.search(r'\burl: "([^"]+)"', suite)[1]
        required.add('/resources/' + url.partition('#')[0])
        steps = re.findall(r'new BenchmarkTestStep\(["`]([^"`]+)["`],', suite)
        suites[name] = [step.replace('${numberOfItemsToAdd}', items) for step in steps]
    if len(suites) != 20 or sum(map(len, suites.values())) != 58:
        raise ValueError('Unexpected default test manifest')
    return suites, required


def check_page(state, url, score=False):
    if state['errors']:
        raise RuntimeError(f"First page error: {state['errors'][0]['message']}")
    if (state['url'].partition('#')[0] != url or state['document'] != 'complete'
            or state['mode'] != 'CSS1Compat' or state['hidden'] is not False
            or state['viewport'] != list(VIEWPORT) or not matches(state['dpr'], 1)):
        raise RuntimeError('Unexpected page, viewport, visibility, standards mode or device scale')
    if score and state.get('focused') is not True:
        # Speedometer removes the focused iframe after each complete iteration.
        # Chromium and WebKit can report no focus until the next workload loads.
        if not (state['frameSize'] is None and state['iterations'] > 0
                and state['completed'] == state['iterations'] * 58):
            raise RuntimeError('Cannot confirm the benchmark page has focus')
    if state['warningHidden'] is not True:
        raise RuntimeError('Speedometer did not clear its size warning')
    if state['frameSize'] is not None and state['frameSize'] != list(FRAME):
        raise RuntimeError('Workload iframe is not 800x600')


def matches(actual, expected):
    return (type(actual) in (int, float) and math.isfinite(actual)
            and math.isclose(actual, expected, rel_tol=1e-10))


def check_summary(state):
    if not (state['done'] is True and state['running'] is False and state['summary'] == 'valid'
            and state['section'] == 'summary' and state['completed'] == state['total'] == 580
            and state['suites'] == 20 and state['iterations'] == 10):
        raise ValueError('No complete valid 20-suite × 10-iteration summary')


def validate(state, rows, metrics, expected):
    check_summary(state)
    scores = metrics['Score']
    if scores['unit'] != 'score' or len(rows) != 10 or len(scores['values']) != 10:
        raise ValueError('Missing score samples')
    for index, (row, value) in enumerate(zip(rows, scores['values'])):
        def check_metric(key, target):
            metric = metrics[key]
            if (metric['unit'] != 'ms' or len(metric['values']) != 10
                    or not matches(metric['values'][index], target)):
                raise ValueError(f'Inconsistent metric {key}, iteration {index + 1}')

        if list(row['tests']) != list(expected):
            raise ValueError(f'Wrong suite set at iteration {index + 1}')
        if not (type(value) in (int, float) and value > 0 and matches(row['score'], value)):
            raise ValueError(f'Invalid score at iteration {index + 1}')
        for name, steps in expected.items():
            suite = row['tests'][name]
            if list(suite['tests']) != steps or not 0 < suite['total'] < math.inf:
                raise ValueError(f'Invalid or incomplete {name}, iteration {index + 1}')
            for step_name, step in suite['tests'].items():
                phases = step['tests']
                if (set(phases) != {'Sync', 'Async'}
                        or not all(type(t) in (int, float) and 0 <= t < math.inf for t in phases.values())
                        or not matches(step['total'], phases['Sync'] + phases['Async'])):
                    raise ValueError(f'Invalid step in {name}, iteration {index + 1}')
                check_metric(f'{name}/{step_name}', step['total'])
                for phase, duration in phases.items():
                    check_metric(f'{name}/{step_name}/{phase}', duration)
            if not matches(suite['total'], math.fsum(step['total'] for step in suite['tests'].values())):
                raise ValueError(f'Inconsistent total for {name}, iteration {index + 1}')
            check_metric(name, suite['total'])
        totals = [suite['total'] for suite in row['tests'].values()]
        geomean = math.exp(math.fsum(map(math.log, totals)) / len(totals))
        check_metric('Geomean', geomean)
        if not (metrics[f'Iteration-{index}-Total']['values'] == totals
                and matches(row['total'], math.fsum(totals)) and matches(row['geomean'], geomean)
                and matches(row['mean'], math.fsum(totals) / len(totals)) and matches(value, 1000 / geomean)):
            raise ValueError(f'Inconsistent aggregate at iteration {index + 1}')
    if not matches(scores['mean'], math.fsum(scores['values']) / 10):
        raise ValueError('Inconsistent mean')


# A loaded page can still be waiting on a cold graphics process. Keep that
# startup cost outside the suite's first-step watchdog on every engine.
PREPARE = r'''(() => {
    const frames = globalThis.__sp31Frames = [];
    requestAnimationFrame(function sample(now) {
        if (Number.isFinite(now) && (!frames.length || now > frames[0])) frames.push(now);
        if (frames.length < 2) requestAnimationFrame(sample);
    });
    return 'scheduled';
})()'''

# Observe the normal Start Test button without changing the benchmark or its APIs.
STATUS = r'''JSON.stringify((() => {
    const c = globalThis.benchmarkClient, f = document.querySelector('iframe.test-runner');
    const loaded = f?.contentDocument?.readyState === 'complete' && f.contentDocument.URL !== 'about:blank';
    const b = document.querySelector('.start-tests-button');
    return {url: location.href, document: document.readyState, title: document.title,
        startupFrames: globalThis.__sp31Frames,
        loadError: document.title === 'Error loading page' ? document.body?.textContent?.trim().slice(0,900) : null,
        viewport: [innerWidth,innerHeight], client: !!c, start: typeof b?.onclick,
        dpr: devicePixelRatio, mode: document.compatMode, hidden: document.hidden, focused: document.hasFocus?.(),
        warningHidden: document.getElementById('screen-size-warning')?.style.display === 'none',
        frameSize: loaded ? [f.contentWindow?.innerWidth, f.contentWindow?.innerHeight] : null,
        section: document.documentElement.getAttribute('data-visible-section'),
        summary: document.getElementById('summary')?.className,
        running: c?._isRunning, done: c?._hasResults, completed: c?._finishedTestCount,
        total: c?.stepCount, suites: c?.suitesCount, iterations: c?._measuredValuesList.length,
        label: document.getElementById('info-label')?.textContent,
        frame: f?.getAttribute('src'), errors: globalThis.__sp31ObservedErrors || []};
})())'''

START = r'''(() => {
    const errors = globalThis.__sp31ObservedErrors = [];
    const w = innerWidth, h = innerHeight;
    window.addEventListener('resize', () => {
        if (innerWidth !== w || innerHeight !== h || devicePixelRatio !== 1)
            errors.push({message: 'Viewport changed during run'});
    });
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) errors.push({message: 'Page hidden during run'});
    });
    for (const type of ['error','unhandledrejection','securitypolicyviolation']) {
        window.addEventListener(type, e => {
            if (errors.length >= 4) return;
            const cause = e.error || e.reason;
            errors.push({type, message: String(cause || e.message || e.blockedURI || e.target?.src || type),
                source: e.filename, line: e.lineno, stack: String(cause?.stack || '').slice(0,2000)});
        }, true);
    }
    document.querySelector('.start-tests-button').click();
    return 'clicked';
})()'''

DETAIL = r'''JSON.stringify((() => {
    const f = document.querySelector('iframe.test-runner'), c = globalThis.benchmarkClient;
    const out = {mark: typeof performance?.mark, measure: typeof performance?.measure,
        raf: typeof requestAnimationFrame, suites: typeof globalThis.Suites,
        button: typeof document.querySelector('.start-tests-button')?.onclick};
    try { out.marks = performance.getEntriesByType('mark').slice(-8).map(x=>x.name); }
    catch(e) { out.markError = String(e); }
    try { out.resources = performance.getEntriesByType('resource').slice(-12).map(x=>[x.name,x.responseStatus,x.transferSize]); }
    catch(e) { out.resourceError = String(e); }
    if (c && globalThis.Suites) try {
        const steps = globalThis.Suites.filter(s=>!s.disabled).flatMap(s=>s.tests.map(t=>[s.name,t.name]));
        out.expectedNext = steps[c._finishedTestCount % steps.length];
    } catch(e) { out.testError = String(e); }
    if (f) try {
        const d = f.contentDocument;
        out.child = {url:d?.URL, ready:d?.readyState, title:d?.title, doc:!!d,
            window:!!f.contentWindow, inputs:d?.querySelectorAll('input').length,
            todoField:!!d?.querySelector('.new-todo'), toggles:d?.querySelectorAll('.toggle').length,
            scriptCount:d?.scripts?.length, body:d?.body?.innerHTML?.slice(0,500)};
    } catch(e) { out.frameError = String(e); }
    return out;
})())'''


def save(path, data):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf-8')
    pending.replace(path)


def worker(engine, port, out, renderer, stall, score, expected):
    out = Path(out)
    http = HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        http.request('HEAD', '/')
        if http.getresponse().status != 200:
            raise RuntimeError('Loopback control failed before browser launch')
    finally:
        http.close()
    import compare
    url = f'http://127.0.0.1:{port}/'
    versions = {}
    with ExitStack() as stack:
        if engine == 'rv8':
            session = compare.rv8(renderer, url)
        elif engine == 'ladybird':
            session = compare.ladybird(url, versions=versions, viewport=VIEWPORT)
        else:
            from playwright.sync_api import sync_playwright
            p = stack.enter_context(sync_playwright())
            # Browser-native proxy settings leave the HTTP cache enabled. Playwright
            # request interception would disable caching on the Playwright engines.
            options = {'proxy': {'server': 'http://127.0.0.1:1', 'bypass': '127.0.0.1,localhost'}}
            if engine in ('chromium', 'chrome'):
                options['chromium_sandbox'] = True
            if engine == 'chrome':
                options['channel'] = 'chrome'
            browser_type = p.chromium if engine == 'chrome' else getattr(p, engine)
            session = compare.reference(browser_type, url, versions=versions, viewport=VIEWPORT, **options)
        pid, evaluate, _ = stack.enter_context(session)
        if engine == 'chrome':
            versions['chrome'] = versions.pop('chromium')
        if engine != 'rv8' and not versions.get(engine):
            raise RuntimeError('Missing browser version')
        save(out / 'session.json', {'engine': engine, 'pid': pid, 'versions': versions, 'url': url})
        previous = None
        with (out / 'states.jsonl').open('w', buffering=1) as states:
            def observe():
                nonlocal previous
                state = json.loads(evaluate(STATUS))
                if state != previous:
                    print(json.dumps({'observed': datetime.now(timezone.utc).isoformat(), **state}), file=states)
                    if previous and state.get('iterations') and state['iterations'] != previous.get('iterations'):
                        print(f"{engine}: observed {state['iterations']}/10 iterations", flush=True)
                    previous = state
                return state

            try:
                complete_since = None
                while True:
                    state = observe()
                    if state['loadError']:
                        raise RuntimeError(f"Navigation failed: {state['loadError']}")
                    if state['document'] == 'complete':
                        if state['client'] and state['start'] == 'function':
                            break
                        complete_since = complete_since or time.monotonic()
                        if time.monotonic() - complete_since > 12:
                            raise RuntimeError('Document loaded but benchmark client or Start listener missing')
                    time.sleep(.5)
                if evaluate(PREPARE) != 'scheduled':
                    raise RuntimeError('Could not schedule startup frames')
                while True:
                    state = observe()
                    check_page(state, url, score=True)
                    if len(state['startupFrames']) == 2:
                        break
                    time.sleep(.1)
                if (state['url'] != url or state['running'] is not False or state['done'] is not False
                        or state['completed'] != 0 or state['iterations'] != 0
                        or state['section'] != 'home' or state['title'] != 'Speedometer 3.1'):
                    raise RuntimeError('Unexpected starting page or benchmark state')
                enabled = json.loads(evaluate('JSON.stringify(Suites.filter(s=>!s.disabled).map(s=>[s.name,s.tests.map(t=>t.name)]))'))
                if enabled != [list(item) for item in expected.items()]:
                    raise RuntimeError('Unexpected enabled workloads or steps')
                save(out / 'ready.json', {'workloads': enabled, 'viewport': state['viewport']})
                if evaluate(START) != 'clicked':
                    raise RuntimeError('Start Test click failed')
                last_count, last_change = -1, time.monotonic()
                saw_frame = False
                while True:
                    state = observe()
                    check_page(state, url, score)
                    if state['done']:
                        if state['summary'] != 'valid' or not saw_frame:
                            raise RuntimeError('Invalid result or no workload frame observed')
                        rows = json.loads(evaluate('benchmarkClient._formattedJSONResult({modern:false})'))
                        metrics = json.loads(evaluate('benchmarkClient._formattedJSONResult({modern:true})'))
                        validate(state, rows, metrics, expected)
                        if observe() != state:
                            raise RuntimeError('Summary changed during export')
                        break
                    if (state['running'] is not True or state['section'] != 'running'
                            or state['total'] != 580 or state['suites'] != 20
                            or not 0 <= state['completed'] <= 580 or state['completed'] < last_count):
                        raise RuntimeError('Unexpected full-suite progress')
                    saw_frame |= state['frameSize'] is not None
                    if state['completed'] > last_count:
                        last_count, last_change = state['completed'], time.monotonic()
                    elif time.monotonic() - last_change > stall:
                        raise TimeoutError(f'No step completed for {stall}s')
                    time.sleep(.5)
            except Exception as error:
                save(out / 'failure.json', {'reason': str(error), 'state': previous})
                try:
                    save(out / 'detail.json', json.loads(evaluate(DETAIL)))
                except Exception:
                    traceback.print_exc()
                raise
    # Stage scores in the disposable profile, after normal engine shutdown. Only
    # the supervising process can publish them after all HTTP requests settle.
    if score:
        save(Path('exports.json'), {'classic': rows, 'modern': metrics})
    save(out / 'validated.json', COMPLETE)


class LoopbackServer(ThreadingHTTPServer):
    # Match RV8's WPT host: one document can initiate many requests at once.
    request_queue_size = 256
    daemon_threads = False  # Finish logging handlers before judging the run.


class Assets(SimpleHTTPRequestHandler):
    timeout = 10
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.mjs': 'text/javascript'}

    def parse_request(self):
        if not super().parse_request():
            return False
        if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}' or not self.path.startswith('/'):
            self.send_error(400, 'Expected the benchmark loopback origin')
            return False
        return True

    def end_headers(self):
        # Apply to every document, including the workloads. Ladybird's WebDriver
        # uses eval; inline scripts and styles are part of the pinned applications.
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
                         "worker-src 'self' blob:; connect-src 'self'; frame-src 'self'; "
                         "object-src 'none'; base-uri 'self'; form-action 'self'")
        self.send_header('X-DNS-Prefetch-Control', 'off')
        super().end_headers()

    def log_request(self, code='-', size='-'):
        record = {'method': self.command, 'path': self.path, 'status': int(code)}
        with self.server.log_lock:
            print(json.dumps(record), file=self.server.log, flush=True)

    def log_message(self, *args):
        pass

    def list_directory(self, path):
        self.send_error(404)


def http_errors(path, required):
    missing = required.copy()
    errors = []
    for line in path.read_text().splitlines():
        request = json.loads(line)
        resource, status = request['path'], request['status']
        if status == 200 and request['method'] == 'GET':
            missing.discard(resource)
        elif status >= 400 and (resource, status) != ('/favicon.ico', 404):
            errors.append([resource, status])
    return errors + [[resource, 'missing GET'] for resource in sorted(missing)]


def supervise(proc, out, args):
    deadline = time.monotonic() + args.startup
    stage = 'startup'
    try:
        while proc.poll() is None:
            now = time.monotonic()
            if now >= deadline:
                return f'{stage} deadline exceeded'
            if stage == 'startup' and (out / 'ready.json').exists():
                stage, deadline = 'suite', now + args.timeout
                observed_size, last_observation = 0, now
                print('Start Test ready, suite budget starts now', flush=True)
            if stage == 'suite':
                # A stuck evaluator cannot run the worker's step watchdog.
                size = (out / 'states.jsonl').stat().st_size
                if size != observed_size:
                    observed_size, last_observation = size, now
                elif now - last_observation >= args.stall + 5:
                    return 'No new state before stall deadline and cleanup grace'
            time.sleep(.25)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


def run(engine, args, suite, expected, required):
    files = [DRIVER, *(DRIVER.with_name(name) for name in ('compare.py', 'compare_ladybird.py', 'compare_wide_blocks.py'))]
    if engine == 'rv8':
        files.append(args.renderer)
    elif engine == 'ladybird':
        files.append(args.ladybird_driver)
    elif engine == 'chrome':
        files.append(CHROME)
    hashes = {p: sha(p) for p in files}
    if engine == 'rv8' and hashes[args.renderer] != args.renderer_sha256:
        raise RuntimeError('Unexpected RV8 renderer SHA-256')
    out = args.output / engine
    out.mkdir()
    print(f'{engine}: starting {VIEWPORT[0]}x{VIEWPORT[1]}', flush=True)
    manifest = {'engine': engine, 'kind': 'score' if args.score else 'compatibility only',
                'revision': PIN, 'archive_sha256': ARCHIVE_SHA, 'viewport': VIEWPORT,
                'sandbox': 'sandbox-exec' if engine == 'rv8' else 'native',
                'file_sha256': {p.name: digest for p, digest in hashes.items()},
                'started': datetime.now(timezone.utc).isoformat(), 'load1': os.getloadavg()[0],
                'macos': platform.mac_ver()[0], 'machine': platform.machine(), 'cores': os.cpu_count(),
                'limits_seconds': {'startup': args.startup, 'suite': args.timeout, 'stall': args.stall}}
    save(out / 'manifest.json', manifest)
    with tempfile.TemporaryDirectory(dir=args.output, prefix='profile-') as profile:
        # If macOS provisions these folders it adds ACLs that prevent cleanup.
        for folder in ('Documents', 'Downloads', 'Desktop', 'Library', 'Library/Application Support',
                       'Library/Caches', 'Library/Preferences'):
            (Path(profile) / folder).mkdir(mode=0o700)
        env = {'HOME': profile, 'CFFIXED_USER_HOME': profile, 'TMPDIR': profile,
               'XDG_CACHE_HOME': profile, 'XDG_CONFIG_HOME': profile, 'XDG_DATA_HOME': profile,
               'PATH': os.defpath, 'LANG': 'en_US.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
        if engine == 'rv8':
            env['RV8_LOAD_TIMEOUT_SECS'] = str(args.startup)
            env['RV8_CONFORMANCE_VIEWPORT'] = '%dx%d' % VIEWPORT
            for key in 'PROFILE CACHE DOWNLOADS STATE LOG TERMINAL_STATE'.split():
                env[f'SOLILOQUY_{key}_DIR'] = f'{profile}/{key.lower()}'
        elif engine == 'ladybird':
            # Ladybird's RequestServer cannot initialize under a second seatbelt.
            env.update(LADYBIRD_DRIVER=str(args.ladybird_driver),
                       NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost',
                       http_proxy='http://127.0.0.1:1', https_proxy='http://127.0.0.1:1')
        else:
            env['PYTHONPATH'] = site.getusersitepackages()
            env['PLAYWRIGHT_BROWSERS_PATH'] = os.environ.get(
                'PLAYWRIGHT_BROWSERS_PATH', str(Path.home() / 'Library/Caches/ms-playwright'))
        rules = f'''(version 1)(allow default)
            (deny network-outbound (remote ip "*:*"))
            (allow network-outbound (remote tcp "localhost:*"))
            (deny file-write* (subpath "/"))
            (allow file-write* (subpath {json.dumps(profile, ensure_ascii=False)})
                (subpath {json.dumps(str(out), ensure_ascii=False)}) (literal "/dev/null"))'''
        with (out / 'http.jsonl').open('w') as requests, (out / 'worker.log').open('w') as log, \
                LoopbackServer(('127.0.0.1', 0), partial(Assets, directory=str(suite))) as server:
            server.log, server.log_lock = requests, Lock()
            config = dict(engine=engine, port=server.server_port, out=str(out),
                          renderer=str(args.renderer) if engine == 'rv8' else None, stall=args.stall,
                          score=args.score, expected=expected)
            cmd = [sys.executable, '-B', '-u', str(DRIVER), '--worker', json.dumps(config)]
            if engine == 'ladybird':
                cmd.insert(1, '-S')
            elif engine == 'rv8':
                cmd[:0] = ['/usr/bin/sandbox-exec', '-p', rules]
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                proc = subprocess.Popen(cmd, cwd=profile, env=env, start_new_session=True,
                                        stderr=log, stdin=subprocess.DEVNULL)
                failure = supervise(proc, out, args)
            finally:
                server.shutdown()
                thread.join()
        errors = http_errors(out / 'http.jsonl', required)
        if (out / 'failure.json').exists():
            failure = json.loads((out / 'failure.json').read_text())['reason'] or 'Worker failed'
        if not failure and proc.returncode != 0:
            failure = f'Worker exited {proc.returncode}. See worker.log.'
        if not failure and errors:
            failure = 'HTTP asset errors or missing suite requests'
        if not failure and any(not path.is_file() or sha(path) != digest for path, digest in hashes.items()):
            failure = 'Runner, helper or executable changed during the run'
        exports = None
        if not failure:
            try:
                ready = json.loads((out / 'ready.json').read_text())
                if ready != {'workloads': [list(item) for item in expected.items()], 'viewport': list(VIEWPORT)}:
                    raise ValueError('Incorrect starting workloads or viewport')
                if json.loads((out / 'validated.json').read_text()) != COMPLETE:
                    raise ValueError('Incomplete validation receipt')
                verify_suite(args.archive, suite.parent)
                final = json.loads((out / 'states.jsonl').read_text().splitlines()[-1])
                check_page(final, f'http://127.0.0.1:{server.server_port}/', args.score)
                if args.score:
                    candidate = json.loads((Path(profile) / 'exports.json').read_text())
                    validate(final, candidate['classic'], candidate['modern'], expected)
                    exports = candidate
                else:
                    check_summary(final)
            except (OSError, RuntimeError, ValueError, LookupError, TypeError, tarfile.TarError) as error:
                failure = f'Cannot verify final evidence: {error}'
    result = {'engine': engine, 'passed': failure is None, 'reason': failure,
              'kind': manifest['kind'], 'viewport': VIEWPORT,
              'stage': 'suite' if (out / 'ready.json').exists() else 'startup',
              'worker_exit': proc.returncode, 'http_errors': errors, 'finished': datetime.now(timezone.utc).isoformat()}
    if (out / 'states.jsonl').exists():
        for line in (out / 'states.jsonl').read_text().splitlines():
            try:
                last = json.loads(line)
            except json.JSONDecodeError:
                break  # A deadline can interrupt an observation in progress.
            result.update(completed_steps=last.get('completed'), iterations=last.get('iterations'))
    save(out / 'result.json', result)
    print(json.dumps(result), flush=True)
    return result, exports


def main():
    os.umask(0o077)
    if sys.argv[1:2] == ['--worker']:
        worker(**json.loads(sys.argv[2]))
        return 0
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('engine', choices=(*ENGINES, 'all', 'chrome', 'rv8-chrome'))
    parser.add_argument('--archive', type=Path, required=True, help='pinned WebKit Speedometer 3.1 tar.gz')
    parser.add_argument('--output', type=Path, required=True, help='new evidence directory, must not exist')
    parser.add_argument('--renderer', type=Path, default=Path('target/release/rv8-conformance-renderer'),
                        help='RV8 conformance renderer (default: target/release/rv8-conformance-renderer)')
    parser.add_argument('--renderer-sha256', help='required expected binary digest for RV8')
    parser.add_argument('--ladybird-driver', type=Path,
                        default=os.environ.get('LADYBIRD_DRIVER') or shutil.which('ladybird-driver'))
    parser.add_argument('--score', action='store_true', help='export validated suite JSON at 850x650 only')
    parser.add_argument('--round', type=int, choices=range(1, 11),
                        help='rotate all five engines or alternate RV8 and Google Chrome')
    parser.add_argument('--startup', type=int, default=600, help='seconds until the Start Test listener and two frames')
    parser.add_argument('--timeout', type=int, default=1200, help='independent suite deadline in seconds')
    parser.add_argument('--stall', type=int, default=120, help='maximum seconds without a completed step')
    args = parser.parse_args()
    engines = ENGINES if args.engine == 'all' else (args.engine,)
    if args.engine == 'rv8-chrome':
        engines = ('rv8', 'chrome') if (args.round or 1) % 2 else ('chrome', 'rv8')
    elif args.round is not None:
        if args.engine != 'all':
            parser.error('--round requires all or rv8-chrome')
        if __package__:
            from .compare import balanced_order
        else:
            from compare import balanced_order
        # The first round matches the original invocation without --round.
        engines = balanced_order(('rv8', 'ladybird', 'webkit', 'firefox', 'chromium'), args.round - 1)
    if not all(0 < limit <= 1800 for limit in (args.startup, args.timeout, args.stall)):
        parser.error('timeouts must be 1..1800 seconds')
    if sys.platform != 'darwin':
        parser.error('This runner requires macOS')
    if 'chrome' in engines and not os.access(CHROME, os.X_OK):
        parser.error(f'Google Chrome is not installed at {CHROME}')
    if 'rv8' in engines and not os.access('/usr/bin/sandbox-exec', os.X_OK):
        parser.error('RV8 requires sandbox-exec')
    if 'rv8' in engines:
        if not re.fullmatch('[0-9a-f]{64}', args.renderer_sha256 or ''):
            parser.error('RV8 requires --renderer-sha256')
        args.renderer = args.renderer.resolve(strict=True)
    if 'ladybird' in engines:
        if not args.ladybird_driver:
            parser.error('Ladybird requires --ladybird-driver or LADYBIRD_DRIVER')
        args.ladybird_driver = args.ladybird_driver.resolve(strict=True)
    args.archive = args.archive.resolve(strict=True)
    args.output = args.output.resolve()
    with DRIVER.open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.output.exists():
            parser.error('--output must name a new directory')
        args.output.mkdir(parents=True)
        runs, scores = {}, {}
        with tempfile.TemporaryDirectory(dir=args.output, prefix='suite-') as root:
            suite = verify_suite(args.archive, Path(root), extract=True)
            expected, required = workloads(suite)
            for engine in engines:
                result, exports = run(engine, args, suite, expected, required)
                runs[engine] = result
                if exports is not None:
                    scores[engine] = exports
        # Publish the entire comparison in one rename, never a subset of its scores.
        passed = all(run['passed'] for run in runs.values()) and (not args.score or set(scores) == set(engines))
        report = {'passed': passed, 'score_exported': passed and args.score, 'runs': runs}
        if passed and args.score:
            report['scores'] = scores
        save(args.output / 'result.json', report)
        return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
