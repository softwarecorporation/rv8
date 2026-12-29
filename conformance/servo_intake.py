"""Compare two Servo commits offline. Print JSON; never fetch or update refs."""

import argparse
import json
import os
from pathlib import Path
import subprocess


def compare(repo, local, upstream):
    def git(*args):
        return subprocess.check_output(
            ['git', '--no-lazy-fetch', '--no-optional-locks', '--no-replace-objects',
             '-C', repo, *args])

    def resolve(ref):
        return git('rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode().strip()

    local, upstream = resolve(local), resolve(upstream)
    bases = git('merge-base', '--all', local, upstream).decode().split()
    if len(bases) != 1:
        raise ValueError('Need one merge base; inspect the history manually')
    base = bases[0]
    shallow = Path(os.fsdecode(git('rev-parse', '--path-format=absolute',
                                   '--git-path', 'shallow').rstrip(b'\n')))
    if shallow.exists():
        boundaries = set(shallow.read_bytes().split())
        for tip in (local, upstream):
            if boundaries.intersection(git('rev-list', base + '..' + tip).split()):
                raise ValueError('Shallow history above merge base; deepen an isolated copy')

    def paths(*args):
        return {os.fsdecode(p) for p in git(*args).split(b'\0') if p}

    def changes(tip, other):
        net = paths('diff', '--no-renames', '--name-only', '-z', base, tip)
        # Include reverted edits without counting every imported path as a fork edit.
        touched = paths('log', '--no-merges', '--format=', '--no-renames',
                        '--name-only', '-z', other + '..' + tip) | net
        return net, touched

    left, right = map(int, git('rev-list', '--left-right', '--count',
                               local + '...' + upstream).split())
    a, at = changes(local, upstream)
    b, bt = changes(upstream, local)
    return {
        'base': base,
        'local': dict(commit=local, unique_commits=left, changed=len(a), touched=len(at)),
        'upstream': dict(commit=upstream, unique_commits=right, changed=len(b), touched=len(bt)),
        'changed_overlap': sorted(a & b),
        'touched_overlap': sorted(at & bt),
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', help='Git repository containing both commits')
    parser.add_argument('local', help='RV8 Servo gitlink SHA')
    parser.add_argument('upstream', help='Servo main SHA')
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.repo, args.local, args.upstream), indent=2))
    except (subprocess.CalledProcessError, ValueError, OSError) as error:
        parser.error(f'{error}. Check both commits and their history in an isolated copy')
