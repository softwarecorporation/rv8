import subprocess
import tempfile
import unittest
from pathlib import Path

from servo_intake import compare


class Intake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git('init', '-q', '-b', 'fork')
        self.base = self.commit('shared\nfile', 'base')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', self.repo, '-c', 'user.name=test',
                                        '-c', 'user.email=test@example.org',
                                        '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', *args]).decode().strip()

    def commit(self, name, value):
        (self.repo / name).write_text(value)
        self.git('add', name)
        self.git('commit', '-qm', value)
        return self.git('rev-parse', 'HEAD')

    def test_divergence_and_reverted_overlap(self):
        self.commit('shared\nfile', 'fork')
        self.commit('temporary', 'fork')
        self.git('revert', '--no-edit', 'HEAD')
        self.git('checkout', '-qb', 'main', self.base)
        self.commit('temporary', 'upstream')
        self.commit('shared\nfile', 'main')
        (self.repo / 'temporary').write_text('dirty')
        before = self.git('show-ref', '--head'), self.git('diff')
        result = compare(self.repo, 'fork', 'main')
        self.assertEqual(result['base'], self.base)
        self.assertEqual(result['local']['unique_commits'], 3)
        self.assertEqual(result['upstream']['unique_commits'], 2)
        self.assertEqual(result['changed_overlap'], ['shared\nfile'])
        self.assertEqual(result['touched_overlap'], ['shared\nfile', 'temporary'])
        self.assertEqual(before, (self.git('show-ref', '--head'), self.git('diff')))

    def test_fast_forward_and_same_commit(self):
        tip = self.commit('added', 'next')
        for ref, count in [(self.base, 1), (tip, 0)]:
            result = compare(self.repo, ref, tip)
            self.assertEqual(result['base'], ref)
            self.assertEqual(result['upstream']['unique_commits'], count)
            self.assertEqual(result['changed_overlap'], [])

    def test_truncated_merge_side(self):
        side = self.commit('second', 'branch')
        tree = self.git('rev-parse', 'HEAD^{tree}')
        tip = self.git('commit-tree', tree, '-p', self.base, '-p', side, '-m', 'two parents')
        (self.repo / '.git/shallow').write_text(side + '\n')
        with self.assertRaisesRegex(ValueError, 'Shallow'):
            compare(self.repo, tip, self.base)
