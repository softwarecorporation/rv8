"""Run the packaged Ladybird WebDriver headlessly with a temporary profile."""

import json
import os
import select
import shutil
import subprocess
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def ladybird(url, *, versions=None, viewport=(800, 600)):
    driver = os.environ.get('LADYBIRD_DRIVER') or shutil.which('ladybird-driver')
    if not driver:
        driver = '/Applications/Ladybird.app/Contents/MacOS/ladybird-driver'
    binary = Path(driver).resolve(strict=True)
    with TemporaryDirectory(prefix='rv8-ladybird-') as home:
        env = dict(os.environ, HOME=home, CFFIXED_USER_HOME=home)
        with subprocess.Popen([binary, '--headless', '--listen-address', '127.0.0.1',
                               '--port', '0', '--profiles-directory', home],
                              env=env, cwd=home, stdout=subprocess.PIPE, text=True) as proc:
            try:
                if not select.select([proc.stdout], [], [], 720)[0]:
                    raise TimeoutError('Ladybird WebDriver did not start')
                line = proc.stdout.readline().strip()
                prefix = 'Listening on 127.0.0.1:'
                if not line.startswith(prefix):
                    raise RuntimeError(f'Ladybird WebDriver did not report its port: {line!r}')
                port = int(line[len(prefix):])

                def request(method, path, body=None):
                    http = HTTPConnection('127.0.0.1', port, timeout=720 if path == '/session' else 120)
                    try:
                        http.request(method, path, None if body is None else json.dumps(body),
                                     {'Content-Type': 'application/json'})
                        response = http.getresponse()
                        value = json.loads(response.read())['value']
                        if response.status != 200:
                            raise RuntimeError(f'Ladybird {path}: {response.status}: {value}')
                        return value
                    finally:
                        http.close()

                session = request('POST', '/session', {
                    'capabilities': {'alwaysMatch': {'ladybird:headless': True}},
                })
                endpoint = '/session/' + session['sessionId']

                def navigate(address):
                    request('POST', endpoint + '/url', {'url': address})

                def evaluate(script):
                    return request('POST', endpoint + '/execute/sync', {
                        'script': 'return (0, eval)(arguments[0]);', 'args': [script],
                    })

                try:
                    version = session['capabilities']['browserVersion']
                    print('ladybird', version, flush=True)
                    if versions is not None:
                        versions['ladybird'] = version
                    request('POST', endpoint + '/timeouts', {'pageLoad': 90000, 'script': 90000})
                    if viewport != (800, 600):
                        request('POST', endpoint + '/window/rect',
                                {'width': viewport[0], 'height': viewport[1]})
                    navigate(url)
                    actual = evaluate('[innerWidth, innerHeight]')
                    if actual != list(viewport):
                        raise RuntimeError(f'Ladybird viewport {actual}, expected {viewport}')
                    yield None, evaluate, navigate
                finally:
                    request('DELETE', endpoint)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise
