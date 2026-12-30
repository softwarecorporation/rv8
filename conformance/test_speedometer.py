"""Offline checks for the Speedometer comparison. No browser or suite required."""

from collections import Counter
from itertools import pairwise, permutations
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __package__:
    from . import speedometer as sp
else:
    import speedometer as sp


URL = 'http://127.0.0.1:1234/'
DONE = dict(done=True, running=False, summary='valid', section='summary',
            completed=580, total=580, suites=20, iterations=10)
WORKLOADS = {f'Example {i}': ['A', 'B', 'C'] if i < 18 else ['A', 'B'] for i in range(20)}


class Comparison(unittest.TestCase):
    def test_only_complete_matching_exports_count(self):
        # Ten pairs of totals x and 4x have a geometric mean of 2x.
        rows, metrics = [], {}

        def sample(key, value, unit='ms'):
            metrics.setdefault(key, {'unit': unit, 'values': []})['values'].append(value)

        for i in range(10):
            x = 12 * (i + 1)
            tests = {}
            for j, (name, steps) in enumerate(WORKLOADS.items()):
                total = x if j < 10 else 4 * x
                duration = total / len(steps)
                tests[name] = {'tests': {}, 'total': total}
                sample(name, total)
                sample(f'Iteration-{i}-Total', total)
                for step in steps:
                    phases = {'Sync': duration / 4, 'Async': duration * 3 / 4}
                    tests[name]['tests'][step] = {'tests': phases, 'total': duration}
                    sample(f'{name}/{step}', duration)
                    for phase, value in phases.items():
                        sample(f'{name}/{step}/{phase}', value)
            sample('Geomean', 2 * x)
            sample('Score', 1000 / (2 * x), 'score')
            rows.append(dict(tests=tests, total=50 * x, mean=2.5 * x, geomean=2 * x, score=1000 / (2 * x)))
        metrics['Score']['mean'] = sum(metrics['Score']['values']) / 10
        sp.validate(DONE, rows, metrics, WORKLOADS)
        for target, key, bad in [(DONE, 'completed', 579), (DONE, 'summary', 'invalid'),
                                 (metrics['Score'], 'mean', 0), (rows[5], 'geomean', 0),
                                 (metrics['Score'], 'values', []), (rows[1], 'tests', {}),
                                 (metrics['Example 3/B/Sync'], 'values', [0] * 10),
                                 (metrics['Example 5/C/Async'], 'values', [float('nan')] * 10)]:
            with self.subTest(key=key), patch.dict(target, {key: bad}), self.assertRaises(ValueError):
                sp.validate(DONE, rows, metrics, WORKLOADS)

    def test_wrong_geometry_and_inactive_pages_are_not_scored(self):
        page = dict(url=URL + '#running', document='complete', viewport=[850, 650], frameSize=[800, 600],
                    mode='CSS1Compat', dpr=1, hidden=False, focused=True, warningHidden=True, errors=[])
        sp.check_page(page, URL, score=True)
        for key, bad in [('viewport', [849, 650]), ('frameSize', [850, 650]), ('dpr', 2), ('hidden', True),
                         ('url', URL + '?viewport=850x650'), ('focused', False), ('warningHidden', False)]:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                sp.check_page({**page, key: bad}, URL, score=True)

        teardown = {**page, 'frameSize': None, 'focused': False, 'iterations': 4, 'completed': 232}
        sp.check_page(teardown, URL, score=True)
        for change in ({'completed': 233}, {'frameSize': [800, 600]}, {'hidden': True},
                       {'iterations': 0, 'completed': 0}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                sp.check_page({**teardown, **change}, URL, score=True)

    def comparison(self, *options, score=False, failure=None, selection='all'):
        def run(engine, config, *_):
            missing = engine in ('firefox', 'chrome') and failure
            return {'passed': missing != 'timeout'}, None if missing or not config.score else {'fixture': engine}

        with TemporaryDirectory() as tmp:
            output = Path(tmp) / 'out'
            driver = Path(tmp) / 'driver.py'
            driver.touch()
            cmd = ['speedometer.py', selection, '--archive', __file__, '--output', str(output),
                   '--renderer', __file__, '--renderer-sha256', '0' * 64, '--ladybird-driver', __file__, *options]
            if score:
                cmd.append('--score')
            with patch.object(sys, 'platform', 'darwin'), patch.object(sys, 'argv', cmd), \
                    patch.object(sp, 'DRIVER', driver), \
                    patch.object(sp.os, 'access', return_value=True), patch.object(sp, 'run', side_effect=run), \
                    patch.object(sp, 'verify_suite'), patch.object(sp, 'workloads', return_value=(WORKLOADS, set())):
                self.assertEqual(sp.main(), int(bool(failure)))
            return json.loads((output / 'result.json').read_text())

    def test_no_partial_leaderboard(self):
        for score, failure in [(False, None), (True, None), (True, 'timeout'), (True, 'missing export')]:
            with self.subTest(score=score, failure=failure):
                report = self.comparison(score=score, failure=failure)
                engines = {'rv8', 'ladybird', 'chromium', 'webkit', 'firefox'}
                self.assertEqual(set(report['runs']), engines)
                self.assertEqual(report['score_exported'], score and not failure)
                self.assertEqual(set(report.get('scores', {})), engines if score and not failure else set())

    def test_balanced_rounds(self):
        rounds = [list(self.comparison('--round', str(i), score=True)['runs']) for i in range(1, 11)]
        engines = list(self.comparison()['runs'])
        self.assertEqual(rounds[0], engines)
        for position in zip(*rounds, strict=True):
            self.assertEqual(Counter(position), Counter(engines * 2))
        pairs = Counter(pair for run in rounds for pair in pairwise(run))
        self.assertEqual(pairs, Counter(list(permutations(engines, 2)) * 2))

    def test_chrome_pairs_alternate_without_publishing_incomplete_pairs(self):
        for i in range(1, 11):
            report = self.comparison('--round', str(i), selection='rv8-chrome', score=True)
            self.assertEqual(list(report['scores']), ['rv8', 'chrome'] if i % 2 else ['chrome', 'rv8'])
        failed = self.comparison(selection='rv8-chrome', score=True, failure='missing export')
        self.assertNotIn('scores', failed)


if __name__ == '__main__':
    unittest.main()
