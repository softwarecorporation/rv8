"""Compare two wpt.py --report files. Only changes to Pass are improvements."""

import argparse
import json
from pathlib import Path


def read_report(path):
    pages = set()
    tests = {}
    for record in json.loads(path.read_text(encoding='utf-8')):
        page = record['page']
        if page in pages:
            raise ValueError(f'{path}: duplicate page {page}')
        pages.add(page)
        if (record['outcome'] not in ('PASS', 'FAIL', 'OPTIONAL')
                or record['harness'] != 'OK' or not record['tests']):
            raise ValueError(f"{path}: {page}: {record['outcome']} harness={record['harness']} "
                             f"{record.get('message') or ''}")
        for name, status in record['tests']:
            if (page, name) in tests:
                raise ValueError(f'{path}: duplicate subtest {page} {name!r}')
            if status not in ('Pass', 'Fail', 'Optional Feature Unsupported'):
                raise ValueError(f'{path}: {page} {name!r}: {status}')
            tests[page, name] = status
    if not tests:
        raise ValueError(f'{path}: empty report')
    return tests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    args = parser.parse_args()
    try:
        before = read_report(args.baseline)
        after = read_report(args.candidate)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    missing = before.keys() - after.keys()
    added = after.keys() - before.keys()
    for page, name in sorted(missing):
        print('Missing:', page, repr(name))
    for page, name in sorted(added):
        print('Added:', page, repr(name))
    recovered = regressions = 0
    for key in sorted(before.keys() & after.keys()):
        if before[key] == after[key]:
            continue
        if after[key] == 'Pass':
            recovered += 1
        else:
            regressions += 1
        print(f'{before[key]} -> {after[key]}:', key[0], repr(key[1]))
    print(f'{len(before)} baseline, {len(after)} candidate, {len(missing)} missing, '
          f'{len(added)} added, {recovered} recovered, {regressions} regressions')
    return int(bool(missing or added or regressions))


if __name__ == '__main__':
    raise SystemExit(main())
