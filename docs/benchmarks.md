# RV8 renderer benchmarks

RV8 still spends more time creating DOM rows and returning geometry lists than any of the three reference engines in this run. Flattened slot reads are closer, but setting up and checking the slot fixture takes much longer in RV8.

## Reproduce the comparison

Use macOS with the [RV8 build prerequisites](../AGENTS.md#build-and-test). For the numbers below, use [RV8 482338d](https://github.com/softwarecorporation/rv8/commit/482338d271fedbb78d139de4ee4a97c79a02a1b1) and its pinned [Servo fork](https://github.com/softwarecorporation/servo/commit/065016c5857076156ba6e65a39c535a8f42b7f90). Run from the RV8 root in a Python virtual environment.

```sh
git submodule update --init third_party/servo
cargo build --locked --release --features experimental-indexeddb --bin rv8-conformance-renderer
renderer=target/release/rv8-conformance-renderer
python3 -m pip install playwright==1.62.0
python3 -m playwright install chromium webkit firefox
python3 conformance/wpt.py --renderer "$renderer" --timeout 150
python3 conformance/compare.py "$renderer" --engines chromium webkit firefox
python3 conformance/compare.py "$renderer" --slot-bulk --engines chromium webkit firefox
python3 conformance/compare.py "$renderer" --rect-lists --engines chromium webkit firefox
```

The pinned [Web Platform Tests](../conformance/readme.md#run-static-web-platform-tests) smoke run passed 56,695 assertions on 916 pages. This is a selected subset of WPT. Rover's automation scenarios run separately.

## Page time and memory growth

The [runner](../conformance/compare.py) rotates engine order over five rounds. Each sample starts a fresh process, opens an 800 × 600 page and warms up before timing. Tables show medians with minimum and maximum in brackets. The machine was an Apple M5 Pro running macOS. Concurrent builds added noise, particularly during the rows run. These results exclude startup, navigation and paint.

| Page work (ms) | RV8 | Chromium 151.0.7922.34 | WebKit 26.5 | Firefox 153.0 |
| --- | ---: | ---: | ---: | ---: |
| Create and read 5,000 rows | 57.98 [42.73, 61.00] | 7.80 [7.20, 9.00] | 8.00 [6.00, 8.00] | 12.00 [8.00, 14.00] |
| Read 2,048 assigned nodes 128 times | 8.95 [8.36, 10.76] | 5.60 [4.60, 6.20] | 6.00 [5.00, 7.00] | 13.00 [8.00, 16.00] |
| Read four 4,096-line rectangle lists | 14.21 [13.32, 16.54] | 1.10 [1.00, 1.30] | 1.00 [1.00, 2.00] | 2.00 [1.00, 3.00] |

The rows test checks every attribute and text value, the count and a checksum. The slot test checks every node's identity and position. The rectangle test alternates `Element` and `Range`, checks list lengths and coordinates, then verifies that a retained snapshot survives hiding the element.

| RSS growth after warmup (MiB) | RV8 renderer | Chromium process tree | Firefox process tree |
| --- | ---: | ---: | ---: |
| Rows | 46.27 [34.27, 46.80] | 30.11 [28.02, 30.23] | 13.20 [11.77, 53.58] |
| Assigned nodes | 9.81 [9.73, 9.86] | 7.72 [7.61, 7.75] | 5.47 [4.86, 12.44] |
| Rectangle lists | 24.41 [24.20, 24.62] | 7.98 [7.88, 8.05] | 7.02 [6.97, 16.20] |

Each value is the change between two resident memory snapshots. Process trees can count shared pages more than once. WebKit's macOS XPC processes sit outside the measured tree, so the runner omits its memory. These measurements cannot establish which full browser uses less memory or what its peak is.

## What changed between RV8 builds

For a same-engine comparison, save the [older renderer](https://github.com/softwarecorporation/rv8/commit/717e94a0704cc359fb77de28348d6ca1dfe4f911) before rebuilding with the same flags. Use the newer runner for both binaries. `--baseline` alternates ten pairs and needs no Playwright installation.

```sh
python3 conformance/compare.py "$renderer" --slot-bulk --baseline /path/to/older-renderer
python3 conformance/compare.py "$renderer" --rect-lists --baseline /path/to/older-renderer
```

RV8 now releases temporary slot references in stack order and keeps new rectangle wrappers in the result list as it builds them. Both changes avoid repeated searches through temporary references.

| Workload | Older page ms | Newer page ms | Older → newer host median ms |
| --- | ---: | ---: | ---: |
| Assigned nodes | 81.28 [71.17, 136.59] | 8.30 [7.05, 11.80] | 630.11 → 513.98 |
| Rectangle lists | 41.62 [36.21, 49.86] | 13.92 [11.39, 24.36] | 93.94 → 62.90 |

Host time includes automation, setup, mutation checks and cleanup. The slot read loop now takes about 8 ms of a 514 ms median host run. Profile the rest of the fixture before attributing that gap to slot reads. RSS growth ranges overlapped for both build pairs.

Debug experiments, including nested inline layout and scroll-driven animation scheduling, are excluded from these release results.
