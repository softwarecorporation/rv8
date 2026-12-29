"""Checked width changes on a flat list of small, float-free block siblings."""

import json
import math
import time


def wide_blocks(evaluate, iterations=32):
    count = 4096
    start = time.perf_counter()
    result = evaluate('''((count, iterations) => {
        const host = document.querySelector('main').appendChild(document.createElement('div'));
        try {
            host.style.cssText = 'position:relative;width:480px;font:12px/16px monospace';
            host.innerHTML = '<div>x</div>'.repeat(count);
            const rows = host.querySelectorAll('div');
            const probes = [0, count / 2 - 1, count / 2, count - 1];
            // The host sets the right edge, but each static row supplies its marker's top.
            for (const i of probes) {
                const marker = rows[i].appendChild(document.createElement('span'));
                marker.style.cssText = 'position:absolute;right:3px;width:2px;height:2px';
            }
            if (host.offsetHeight !== count * 16 || rows[count - 1].offsetWidth !== 480)
                throw Error('incorrect initial block layout');
            const start = performance.now();
            for (let step = 1; step <= iterations; ++step) {
                const width = 480 + step;
                host.style.width = width + 'px';
                for (const i of probes) {
                    if (rows[i].offsetWidth !== width)
                        throw Error('stale width at row ' + i + ', resize ' + step);
                }
            }
            const elapsed = performance.now() - start;
            const box = host.getBoundingClientRect();
            for (let i = 0; i < count; ++i) {
                const rect = rows[i].getBoundingClientRect();
                if (rows[i].offsetWidth !== 480 + iterations || rect.left !== box.left ||
                    rect.top !== box.top + i * 16 || rect.height !== 16 || rect.width !== 480 + iterations)
                    throw Error('incorrect block placement at row ' + i);
            }
            for (const i of probes) {
                const marker = rows[i].lastChild.getBoundingClientRect();
                if (marker.width !== 2 || marker.height !== 2 ||
                    marker.top !== box.top + i * 16 || marker.right !== box.right - 3)
                    throw Error('incorrect positioned marker at row ' + i);
            }
            return JSON.stringify([elapsed, host.childElementCount, box.width]);
        } finally { host.remove(); }
    })(''' + str(count) + ', ' + str(iterations) + ')')
    trip = (time.perf_counter() - start) * 1000
    page_ms, rows, width = json.loads(result)
    if rows != count or width != 480 + iterations or not math.isfinite(page_ms) or page_ms <= 0:
        raise RuntimeError(f'invalid wide block layout batch: {result}')
    return page_ms, trip
