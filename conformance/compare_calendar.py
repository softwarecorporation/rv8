"""Find shared meeting windows in 64 synthetic calendars, entirely in JavaScript."""

import json
import math
import random
import time


def fixture():
    # Half-open intervals in five-minute slots; each day spans eight working hours.
    rng = random.Random(82371)
    days, slots = 20, 96
    calendars = []
    for _ in range(64):
        events = []
        for day in range(days):
            for _ in range(4):
                length = rng.choice([3, 6, 9, 12, 15])
                start = day * slots + rng.randrange(slots - length + 1)
                events.append([start, start + length])
        calendars.append(events)
    requests = [(rng.choice([4, 6, 9, 12, 18]), rng.sample(range(64), rng.randint(3, 8)))
                for _ in range(2048)]
    return days, slots, calendars, requests


def reference(days, slots, calendars, requests):
    # Merge sorted intervals, splitting free time at day boundaries. JS scans a bitmap instead.
    boundaries = [(end, end) for end in range(slots, days * slots + 1, slots)]
    results = []
    for duration, people in requests:
        busy = boundaries.copy()
        for person in people:
            busy.extend((start, end) for start, end in calendars[person])
        cursor = 0
        windows = []
        for start, end in sorted(busy):
            if start - cursor >= duration:
                windows.append([cursor, start])
            cursor = max(cursor, end)
        results.append(windows)
    return results


DATA = fixture()
EXPECTED = reference(*DATA)
SCRIPT = '''(([days, slots, calendars, requests]) => {
    const size = days * slots;
    const start = performance.now();
    const busy = calendars.map(events => {
        const calendar = new Uint8Array(size);
        for (const [from, to] of events) calendar.fill(1, from, to);
        return calendar;
    });
    const results = requests.map(([duration, people]) => {
        const blocked = new Uint8Array(size);
        for (const person of people) {
            const calendar = busy[person];
            for (let i = 0; i < size; ++i) blocked[i] |= calendar[i];
        }
        const windows = [];
        for (let day = 0; day < size; day += slots) {
            let from = day;
            for (let i = day; i <= day + slots; ++i) {
                if (i === day + slots || blocked[i]) {
                    if (i - from >= duration) windows.push([from, i]);
                    from = i + 1;
                }
            }
        }
        return windows;
    });
    const elapsed = performance.now() - start;
    return JSON.stringify([elapsed, results]);
})(''' + json.dumps(DATA, separators=(',', ':')) + ')'


def javascript_calendar(evaluate):
    start = time.perf_counter()
    raw = evaluate(SCRIPT)
    host_ms = (time.perf_counter() - start) * 1000
    page_ms, results = json.loads(raw)
    if type(page_ms) not in (int, float) or not math.isfinite(page_ms) or page_ms <= 0:
        raise RuntimeError('invalid calendar timing')
    if type(results) is not list or len(results) != len(EXPECTED):
        raise RuntimeError('wrong number of calendar results')
    for i, (actual, expected) in enumerate(zip(results, EXPECTED)):
        if actual != expected or any(type(n) is not int for window in actual for n in window):
            raise RuntimeError(f'incorrect calendar windows at request {i}')
    return page_ms, host_ms
