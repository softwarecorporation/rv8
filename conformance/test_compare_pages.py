"""Run with python3 conformance/test_compare_pages.py. No browser or Playwright needed.

Exercise the real Python runner and result checks. The synthetic page returns
wire replies; it does not execute the JavaScript or check browser behavior.
"""

import json
import sys
import unittest
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from http.client import HTTPConnection
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

with patch.dict(sys.modules, {'playwright.sync_api': SimpleNamespace(sync_playwright=None)}):
    if __package__:
        from . import compare_calendar, compare_pages as pages, compare_search
    else:
        import compare_calendar, compare_pages as pages, compare_search


PAGE = '[800,600,1,"CSS1Compat",false,0]'


def fixtures():
    # Fields after the timer: valid, wrong type, wrong content of the right type.
    yield 'rows', [5000, 12_497_500], ['5000', 12_497_500], [5000, 12_497_499]
    counts = [4096, 4096]
    yield 'table-edits', [counts, counts], [counts, [4096, '4096']], [counts, [4096, 4095]]
    html = ''.join(
        f'<p>Day {i}: At dawn, <mark>crew {i}</mark> crossed the <mark>estuary</mark> by ferry. '
        'Near the café they recorded <mark>water levels</mark> and mapped the <mark>reed beds</mark> before sunset.</p>'
        for i in range(1, 97))
    article = [html, 1, 'crew 96', True, 0, True, 7]
    yield 'article-edits', article, [html, True, *article[2:]], [*article[:-1], 6]
    # Enumerate rank buckets independently of the validator's stable sort.
    feed = '\n'.join(f'{i}:Café {i} 🦊' for rank in range(96, -1, -1)
                     for i in range(rank, 32768, 97) if i % 5)
    first, second, rest = feed.split('\n', 2)
    yield 'javascript-feed', [feed], [[feed]], [f'{second}\n{first}\n{rest}']
    yield 'wide-blocks', [4096, 512], [4096, '512'], [4096, 511]
    for key, expected in [('javascript-calendar', compare_calendar.EXPECTED),
                          ('javascript-search', compare_search.EXPECTED)]:
        typed = deepcopy(expected)
        pair = next(p for group in typed for p in group if p[0] in (0, 1))
        pair[0] = bool(pair[0])  # Equal in Python, distinct on the wire.
        wrong = deepcopy(expected)
        if key == 'javascript-calendar':
            wrong[-1][-1][1] -= 1
        else:
            wrong[0][:2] = reversed(wrong[0][:2])  # Equally ranked hits, wrong ID order.
        yield key, [expected], [typed], [wrong]


def run_page(key, warmup, measurement, *, page=PAGE, truncate_source=False):
    replies = iter((warmup, measurement))
    chunks = []

    def evaluate(script):
        if script.startswith('globalThis.pageToken = '):
            return page
        if script in ('globalThis.benchmarkSource = ""', 'document.querySelector("main").textContent = ""; 0'):
            return 0
        if script.startswith('globalThis.benchmarkSource += '):
            chunks.append(json.loads(script.split(' += ', 1)[1].removesuffix('; 0')))
            return 0
        if script.startswith('Object.defineProperty(globalThis, "benchmarkSource"'):
            source = ''.join(chunks)
            return source[:-1] if truncate_source else source
        return next(replies)

    def session(*args, **kwargs):
        return nullcontext((None, evaluate, lambda url: None))

    # Schedule one synthetic engine and one workload. Keep the real warmup,
    # source transfer, freshness check, decoder and measured-time selection.
    driver = SimpleNamespace(chromium=None, webkit=None, firefox=None)
    extra = {k: v for k, v in pages.EXTRA_JS.items() if k == key}
    with (patch.multiple(pages.compare, rv8=session, reference=session, ladybird=session,
                         balanced_order=lambda items, _: [k for k in ('rv8', key) if k in items]),
          patch.multiple(pages, sync_playwright=lambda: nullcontext(driver), EXTRA_JS=extra,
                         time=SimpleNamespace(time_ns=lambda: 17, sleep=lambda _: None),
                         os=SimpleNamespace(cpu_count=lambda: 1, getloadavg=lambda: (0,)),
                         subprocess=SimpleNamespace(check_output=lambda *a, **kw: 'offline'),
                         platform=SimpleNamespace(mac_ver=lambda: ('offline',), python_version=lambda: 'test')),
          redirect_stdout(StringIO())):
        run, = pages.run(Path(__file__), 1)['runs']
        return run['ms']


class PageChecks(unittest.TestCase):
    def test_same_origin_documents(self):
        with pages.page_urls(False) as original, pages.page_urls(True) as urls:
            self.assertEqual(set(urls), {'initial', *pages.WORKLOADS, *pages.EXTRA_JS})
            origin = urlsplit(urls['initial'])
            self.assertEqual((origin.scheme, origin.hostname), ('http', '127.0.0.1'))
            self.assertEqual(len(set(urls.values())), len(urls))
            for key, url in urls.items():
                address = urlsplit(url)
                self.assertEqual((address.scheme, address.netloc), (origin.scheme, origin.netloc))
                conn = HTTPConnection(origin.netloc, timeout=5)
                try:
                    conn.request('GET', address.path)
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual('data:text/html,' + response.read().decode(), original[key])
                finally:
                    conn.close()

    def test_results(self):
        cases = list(fixtures())
        self.assertCountEqual([case[0] for case in cases], pages.WORKLOADS | pages.EXTRA_JS)
        for key, good, typed, wrong in cases:
            warm = '17/1:' + json.dumps([1, *good])
            sample = '17/2:' + json.dumps([2.5, *good])
            with self.subTest(key=key, case='fresh'):
                self.assertEqual(run_page(key, warm, sample), {key: 2.5})
            for case, reply in [('warmup replay', warm), ('previous page', sample.replace('17/', '16/', 1))]:
                with (self.subTest(key=key, case=case),
                      self.assertRaisesRegex(RuntimeError, 'expected fresh evaluation 2')):
                    run_page(key, warm, reply)
            for case, result in [('boolean time', [True, *good]), ('wrong type', [2.5, *typed]),
                                 ('wrong result', [2.5, *wrong])]:
                with self.subTest(key=key, case=case), self.assertRaises(RuntimeError):
                    run_page(key, warm, '17/2:' + json.dumps(result))
            with self.subTest(key=key, case='truncated JSON'), self.assertRaises(json.JSONDecodeError):
                run_page(key, warm, sample[:-1])
            if key in pages.EXTRA_JS:
                with (self.subTest(key=key, case='missing last result'),
                      self.assertRaisesRegex(RuntimeError, 'wrong number of')):
                    run_page(key, warm, '17/2:' + json.dumps([2.5, good[0][:-1]]))

    def test_wrong_page_types(self):
        with self.assertRaisesRegex(RuntimeError, 'unexpected page state'):
            run_page('rows', None, None, page='[800,600,true,"CSS1Compat",0,false]')

    def test_truncated_source(self):
        for key in ('javascript-calendar', 'javascript-search'):
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, 'source changed in transit'):
                run_page(key, None, None, truncate_source=True)


if __name__ == '__main__':
    unittest.main()
