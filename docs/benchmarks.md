# RV8 renderer benchmarks

## December 29, 2026

RV8 had the lowest median for article highlights in both series. Chromium led on DOM construction, table edits, feed processing and search. Ladybird led on block layout. The calendar result changed: Ladybird had the lowest median on one HTTP origin, WebKit on separate data URLs.

DOM calls still cost the most relative to Chromium. On one origin, RV8 took 4.9 times as long to build and check 5,000 rows and 5.3 times as long to edit the detached table. Chromium finished both tasks faster in every round. Layout results were closer: on data URLs RV8 and Ladybird each finished first against the other in five rounds.

### One HTTP origin

Each task opens a fresh path on the same loopback server. The run took place from 12:44:35 to 12:48:47 UTC. One-minute load at session start ranged from 7.19 to 15.94.

| Page time in ms, median [min, max] | RV8 | Chromium 151.0.7922.34 | WebKit 26.5 | Firefox 153.0 | Ladybird 2026.52.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Highlight 384 phrases | 3.53 [2.11, 6.78] | 29.15 [25.00, 32.30] | 37.00 [33.00, 53.00] | 27.00 [14.00, 33.00] | 5.15 [2.00, 9.50] |
| Process 32,768 feed records | 12.68 [5.39, 16.41] | 6.95 [6.40, 8.20] | 14.50 [6.00, 17.00] | 19.50 [7.00, 27.00] | 13.90 [12.50, 17.90] |
| Create and verify 5,000 DOM rows | 21.57 [9.06, 29.16] | 4.40 [2.20, 6.00] | 6.00 [4.00, 9.00] | 6.00 [3.00, 10.00] | 4.75 [2.30, 6.40] |
| Replace 3,072 detached table rows | 8.25 [3.56, 9.40] | 1.55 [1.00, 2.30] | 2.00 [1.00, 3.00] | 6.50 [3.00, 8.00] | 39.95 [34.00, 46.50] |
| Resize 4,096 blocks 32 times | 106.80 [103.76, 114.58] | 98.35 [95.20, 129.10] | 183.00 [177.00, 186.00] | 103.00 [99.00, 108.00] | 86.20 [83.50, 102.50] |
| Find meeting windows for 2,048 requests | 27.54 [16.41, 32.06] | 25.05 [20.30, 26.00] | 29.50 [15.00, 34.00] | 28.50 [18.00, 32.00] | 21.65 [18.80, 22.50] |
| Index and search 1,792 multilingual itineraries | 9.78 [4.84, 10.89] | 7.85 [6.70, 8.30] | 8.00 [5.00, 12.00] | 9.00 [4.00, 12.00] | 10.35 [7.40, 11.50] |

### Separate data URLs

Each task opens the same HTML as above, but with a distinct opaque origin. Engines can reuse different JavaScript state between pages. This series ran separately from 12:49:14 to 12:53:39 UTC, with load between 5.97 and 13.60. The series ran in a fixed order, so a time difference alone cannot establish that changing the origin caused it.

| Page time in ms, median [min, max] | RV8 | Chromium 151.0.7922.34 | WebKit 26.5 | Firefox 153.0 | Ladybird 2026.52.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Highlight 384 phrases | 4.08 [1.86, 9.37] | 26.90 [23.60, 33.00] | 35.00 [23.00, 49.00] | 20.50 [9.00, 32.00] | 7.10 [1.80, 8.60] |
| Process 32,768 feed records | 13.09 [6.79, 14.78] | 6.65 [6.20, 9.50] | 14.50 [8.00, 17.00] | 16.50 [8.00, 24.00] | 13.75 [12.60, 17.30] |
| Create and verify 5,000 DOM rows | 21.53 [9.25, 25.79] | 2.45 [2.00, 5.40] | 5.50 [3.00, 8.00] | 6.50 [3.00, 8.00] | 4.65 [2.40, 6.10] |
| Replace 3,072 detached table rows | 6.70 [3.68, 8.43] | 1.40 [1.20, 2.30] | 2.00 [1.00, 3.00] | 7.50 [2.00, 10.00] | 39.35 [33.50, 42.40] |
| Resize 4,096 blocks 32 times | 88.81 [83.68, 116.51] | 97.95 [95.10, 128.80] | 180.50 [171.00, 190.00] | 104.00 [95.00, 108.00] | 87.05 [83.70, 101.90] |
| Find meeting windows for 2,048 requests | 29.15 [16.20, 34.57] | 24.15 [19.00, 25.70] | 18.50 [15.00, 36.00] | 27.50 [17.00, 36.00] | 21.85 [18.40, 22.80] |
| Index and search 1,792 multilingual itineraries | 11.00 [5.49, 13.04] | 6.65 [4.10, 8.00] | 8.50 [4.00, 12.00] | 11.50 [5.00, 14.00] | 10.65 [7.40, 12.20] |

### Reproduce both series

All 700 measured runs and 700 full warmups passed their output checks on the same 15-core Apple M5 Pro running macOS 27.0. Each round starts each engine in a fresh process. Each script times its work with `performance.now()` on an 800 × 600 page. The timers exclude automation, navigation, launch and final paint. Only the block test forces synchronous layout. Engine order and the first five workloads rotate; calendar and search alternate at the end. The [charts and JSON download](https://rv8.tsc.hk/#method) keep the sessions, loads and script hashes separate. The Mac ran other jobs. Repeat small differences on an idle machine.

The [renderer revision](https://github.com/softwarecorporation/rv8/commit/e37551e11e2b400a4bcbc9096b920c598f52c9ad) used a [candidate Servo revision](https://github.com/softwarecorporation/servo/commit/9ac6898ffa93c6d03615a514f17571128934cbc2) ahead of its recorded pin. The measured binary’s SHA-256 was `2f1eff02de7bf5389a402a749469e89ca209df3aefb49ce87247d450da982462`. Follow the [five-engine setup](https://github.com/softwarecorporation/rv8/blob/c90ec8f27f802c35da67a3f929c62f01f137757f/conformance/readme.md#run-all-five-engines-on-macos), then run these commands from the RV8 repository with two unused sibling paths:

```sh
git worktree add --detach ../rv8-renderer e37551e11e2b400a4bcbc9096b920c598f52c9ad
git worktree add --detach ../rv8-benchmarks c90ec8f27f802c35da67a3f929c62f01f137757f
cd ../rv8-renderer
git submodule update --init --recursive
git -C third_party/servo fetch origin 9ac6898ffa93c6d03615a514f17571128934cbc2
git -C third_party/servo checkout --detach 9ac6898ffa93c6d03615a514f17571128934cbc2
cargo build --locked --release --target-dir target --features experimental-indexeddb --bin rv8-conformance-renderer
renderer="$PWD/target/release/rv8-conformance-renderer"
cd ../rv8-benchmarks
python3 conformance/compare_pages.py "$renderer" --same-origin --smoke
python3 conformance/compare_pages.py "$renderer" --same-origin --output origin.json
python3 conformance/compare_pages.py "$renderer" --smoke
python3 conformance/compare_pages.py "$renderer" --output data.json
```

### Speedometer 3.1

RV8 scored 17.63 points and finished fifth in all ten rounds. The previous build, with Servo 21afafe1, scored 17.31 on the same Mac. Rounds 9 and 10 ran after a pause on a quieter Mac, and every engine was a few percent faster in them. Chromium had the lowest median time for 18 workloads, Ladybird for Editor-TipTap, and WebKit for Charts-chartjs. These are experimental headless runs on one Mac. The [interactive charts](https://rv8.tsc.hk/#applications) rank the time gaps and include every iteration.

RV8 spent 71.30% of its measured time on the two news sites and TodoMVC-jQuery (70.69% to 71.68% across rounds). Chromium spent 26.20% on the same three. Speedometer combines workloads with a geometric mean, so the time share does not predict the score change from a fix.

The jQuery list spent 98.99% of its time in Sync, the scripted action and any layout it forced. Sync accounted for 34.61% on NewsSite-Next and 41.01% on NewsSite-Nuxt. The rest was Async, which includes the wait for the next measurement callback and its layout read. Neither phase measures just JavaScript or the time until pixels appear.

**Content checks:** A separate untimed pass found 100 Lit list items in RV8 but no label in view. In both news apps, the Politics lead text was present but failed the hit test. The stock chart and dashboard probes failed on all five engines, so those checks do not establish visual parity. The table keeps all 20 workloads as the suite ran them.

Each cell gives the median [minimum, maximum] of the ten round means. Each round includes ten iterations. Higher scores are better. All other rows show milliseconds, where lower is better.

| Workload | RV8 | Chromium 151.0.7922.34 | WebKit 26.5 | Firefox 153.0 | Ladybird 2026.52.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Score | 17.63 [8.19, 18.23] | 59.36 [32.05, 60.83] | 43.17 [39.16, 44.34] | 37.81 [30.27, 38.81] | 39.69 [32.91, 40.71] |
| TodoMVC-JavaScript-ES5 | 97.25 [90.29, 225.12] | 20.11 [18.26, 35.97] | 26.85 [24.90, 29.10] | 30.35 [29.20, 36.60] | 26.32 [21.42, 35.72] |
| TodoMVC-JavaScript-ES6-Webpack-Complex-DOM | 128.37 [122.55, 298.43] | 18.05 [16.75, 33.35] | 24.45 [24.00, 33.60] | 29.10 [27.80, 34.90] | 19.30 [18.95, 23.63] |
| TodoMVC-WebComponents | 22.20 [20.49, 52.47] | 7.58 [7.22, 13.86] | 13.30 [12.60, 14.40] | 11.30 [11.00, 13.50] | 11.18 [10.85, 12.60] |
| TodoMVC-React-Complex-DOM | 31.43 [29.79, 76.28] | 15.39 [15.02, 29.10] | 21.50 [20.80, 23.50] | 22.25 [20.70, 26.50] | 24.08 [23.20, 28.71] |
| TodoMVC-React-Redux | 30.05 [29.07, 75.09] | 16.03 [15.47, 30.58] | 21.50 [20.50, 23.40] | 22.45 [21.60, 27.90] | 25.62 [25.10, 31.53] |
| TodoMVC-Backbone | 31.70 [30.05, 78.58] | 11.46 [11.32, 21.19] | 17.90 [17.20, 19.50] | 18.45 [18.00, 22.50] | 18.65 [18.04, 22.09] |
| TodoMVC-Angular-Complex-DOM | 34.50 [32.66, 84.30] | 14.35 [13.85, 26.44] | 21.40 [20.60, 25.20] | 24.40 [23.50, 31.10] | 26.92 [24.63, 33.99] |
| TodoMVC-Vue | 19.68 [18.42, 46.35] | 10.14 [9.70, 19.66] | 15.70 [15.20, 18.40] | 17.15 [16.10, 20.10] | 19.18 [18.88, 23.23] |
| TodoMVC-jQuery | 721.48 [700.85, 1672.31] | 50.10 [47.27, 94.49] | 69.90 [66.00, 75.20] | 88.40 [86.50, 112.90] | 64.26 [62.77, 79.78] |
| TodoMVC-Preact-Complex-DOM | 22.19 [21.21, 33.80] | 5.88 [5.73, 11.70] | 9.60 [9.20, 10.70] | 9.35 [8.70, 13.40] | 10.35 [9.74, 12.69] |
| TodoMVC-Svelte-Complex-DOM | 19.50 [17.32, 34.90] | 5.28 [4.97, 10.44] | 9.20 [8.00, 9.80] | 8.75 [8.30, 11.30] | 8.78 [8.51, 10.05] |
| TodoMVC-Lit-Complex-DOM | 24.19 [23.57, 47.01] | 7.61 [7.36, 14.65] | 12.00 [11.20, 12.90] | 13.30 [12.60, 16.80] | 12.06 [11.84, 13.96] |
| NewsSite-Next | 758.57 [735.36, 1619.09] | 31.68 [30.69, 64.41] | 48.50 [45.30, 51.60] | 59.80 [57.10, 74.00] | 49.15 [48.53, 59.83] |
| NewsSite-Nuxt | 453.28 [434.08, 984.23] | 26.91 [25.99, 53.27] | 40.75 [39.30, 53.70] | 51.40 [49.20, 63.20] | 41.16 [39.57, 48.09] |
| Editor-CodeMirror | 18.98 [16.60, 37.94] | 12.45 [11.97, 22.55] | 17.65 [17.10, 20.60] | 15.10 [14.10, 18.20] | 23.91 [21.69, 29.90] |
| Editor-TipTap | 109.50 [104.85, 204.84] | 33.16 [32.62, 62.45] | 41.60 [39.90, 46.20] | 35.10 [33.60, 44.20] | 32.00 [28.98, 40.07] |
| Charts-observable-plot | 36.51 [35.12, 85.80] | 23.38 [22.47, 44.18] | 31.95 [29.90, 38.90] | 34.25 [32.70, 42.60] | 39.80 [39.49, 48.82] |
| Charts-chartjs | 44.72 [42.15, 99.76] | 40.35 [39.59, 79.51] | 24.00 [23.40, 26.20] | 50.60 [48.80, 64.00] | 38.67 [33.83, 52.19] |
| React-Stockcharts-SVG | 63.25 [59.01, 153.40] | 36.91 [35.84, 74.17] | 48.50 [47.30, 54.50] | 56.20 [54.00, 71.40] | 67.96 [66.53, 88.32] |
| Perf-Dashboard | 48.06 [44.88, 138.60] | 26.22 [25.76, 52.72] | 31.40 [30.10, 35.40] | 68.45 [64.80, 84.50] | 40.68 [39.88, 53.21] |

#### Reproduce the application runs

Build [RV8 e37551e](https://github.com/softwarecorporation/rv8/commit/e37551e11e2b400a4bcbc9096b920c598f52c9ad) as in [the page tests](#reproduce-both-series), but use [Servo 8b929f23](https://github.com/softwarecorporation/servo/commit/8b929f23d3a315d6109d8eabe423f53df4f8171b) for both Servo commands. The measured renderer’s SHA-256 was `02eedc21697bd9a13e8b8fd524530823b4f8ff86975a7e820747167c0b5c84b0`.

In `../rv8-benchmarks`, keep the absolute `$renderer` path and run `git checkout --detach 79e8b6bbcb9e5e2c366bbeff18d7b96fb7416743`. This revision supports `--round`. Run the [ten-round command](https://github.com/softwarecorporation/rv8/blob/79e8b6bbcb9e5e2c366bbeff18d7b96fb7416743/conformance/readme.md#run-speedometer-31-on-all-five-engines) with `--startup 900`. The runner and order match the [earlier run](#earlier-speedometer-run).

The five engines ran one at a time on the same 15-core M5 Pro from 12:28 to 13:00 UTC on December 30, with a pause after round 8. Each engine ran twice in each position. The median one-minute load at launch was 5.85 (3.55 to 7.13). All 50 sessions completed 580 steps, loaded the 156 common resources, and agreed across both result formats. The [previous run](../website/speedometer-21afafe.json) used a different build and host load, so the comparison cannot isolate the effect of the repaint fixes.

### Earlier Speedometer run

RV8 finished behind all four other engines in every round. Chromium had the lowest median time in 19 of the 20 workloads. WebKit had the lowest in Charts-chartjs. These experimental headless scores measure the applications as each engine ran them. Completing every step does not establish that all five engines drew the same content.

The two news sites and TodoMVC-jQuery accounted for 89.17% of RV8’s summed workload time (88.68% to 89.78% across rounds). The same three accounted for 25.85% in Chromium. Speedometer uses the geometric mean of all 20 times, so those percentages describe elapsed work, not shares of the score.

The [archived iterations](../website/speedometer-9ac6898.json) include both phases. Sync accounted for a median of 94.49% of RV8’s NewsSite-Next time, 95.68% of NewsSite-Nuxt and 99.51% of TodoMVC-jQuery.

Each cell gives the median [minimum, maximum] of ten rounds. A round averages ten iterations. Higher scores are better. All other rows are milliseconds, where lower is better.

| Workload | RV8 | Chromium 151.0.7922.34 | WebKit 26.5 | Firefox 153.0 | Ladybird 2026.52.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Score | 12.78 [7.63, 14.11] | 54.35 [35.90, 57.20] | 40.80 [26.74, 41.56] | 33.14 [16.65, 35.80] | 33.74 [26.42, 39.13] |
| TodoMVC-JavaScript-ES5 | 115.41 [101.54, 190.75] | 20.51 [18.52, 32.23] | 26.60 [25.40, 42.10] | 32.75 [30.30, 66.40] | 25.22 [21.44, 33.10] |
| TodoMVC-JavaScript-ES6-Webpack-Complex-DOM | 151.26 [134.18, 251.35] | 19.02 [17.84, 28.72] | 25.95 [25.10, 40.20] | 31.75 [29.60, 60.20] | 22.87 [19.05, 29.71] |
| TodoMVC-WebComponents | 27.11 [22.48, 43.80] | 8.31 [7.86, 12.10] | 13.90 [13.60, 24.20] | 13.30 [11.80, 26.50] | 12.77 [10.74, 17.75] |
| TodoMVC-React-Complex-DOM | 37.95 [33.93, 70.02] | 16.97 [15.74, 25.92] | 22.70 [21.70, 34.90] | 25.75 [22.80, 57.10] | 28.04 [23.64, 35.62] |
| TodoMVC-React-Redux | 35.09 [30.02, 65.72] | 17.22 [16.33, 25.97] | 22.35 [21.70, 35.60] | 25.75 [23.70, 61.00] | 29.51 [24.77, 37.13] |
| TodoMVC-Backbone | 38.24 [34.67, 70.42] | 12.34 [11.69, 18.17] | 22.45 [18.10, 29.50] | 21.15 [19.80, 48.50] | 21.23 [18.26, 27.69] |
| TodoMVC-Angular-Complex-DOM | 40.67 [35.12, 75.42] | 16.28 [14.48, 23.79] | 22.75 [21.80, 35.20] | 28.10 [25.20, 63.00] | 30.68 [25.78, 40.48] |
| TodoMVC-Vue | 23.32 [20.68, 40.85] | 11.18 [10.64, 16.74] | 16.55 [16.10, 25.50] | 19.90 [17.40, 38.90] | 22.86 [19.19, 28.65] |
| TodoMVC-jQuery | 1253.23 [1136.54, 2239.63] | 52.13 [47.68, 85.39] | 68.10 [66.30, 110.20] | 96.65 [89.10, 205.50] | 77.31 [65.25, 95.58] |
| TodoMVC-Preact-Complex-DOM | 25.01 [23.18, 35.12] | 6.56 [6.22, 9.54] | 10.30 [9.70, 15.40] | 10.75 [9.40, 22.30] | 12.06 [10.19, 15.50] |
| TodoMVC-Svelte-Complex-DOM | 20.86 [19.23, 35.90] | 6.01 [5.65, 8.74] | 9.85 [9.00, 13.40] | 10.10 [9.20, 18.80] | 10.68 [9.05, 15.48] |
| TodoMVC-Lit-Complex-DOM | 28.12 [26.85, 51.85] | 8.52 [8.09, 12.38] | 13.75 [12.10, 18.60] | 15.90 [13.60, 31.10] | 14.64 [12.12, 18.84] |
| NewsSite-Next | 3171.30 [2873.32, 5790.68] | 34.57 [32.40, 53.82] | 49.85 [47.60, 76.30] | 67.95 [61.10, 155.20] | 64.17 [50.31, 84.41] |
| NewsSite-Nuxt | 2975.69 [2517.92, 5322.15] | 29.88 [27.81, 45.02] | 43.35 [42.10, 67.10] | 58.25 [52.70, 119.20] | 50.57 [42.24, 62.09] |
| Editor-CodeMirror | 23.18 [20.08, 36.85] | 14.26 [12.70, 21.28] | 19.00 [18.20, 29.40] | 17.30 [15.00, 32.60] | 28.31 [23.38, 35.98] |
| Editor-TipTap | 131.98 [114.14, 171.68] | 35.89 [33.85, 54.16] | 43.35 [42.10, 65.60] | 39.35 [36.10, 73.60] | 39.05 [31.40, 49.48] |
| Charts-observable-plot | 45.46 [38.38, 83.51] | 25.58 [23.91, 40.31] | 36.90 [31.20, 48.30] | 39.15 [36.30, 70.50] | 50.18 [41.04, 62.34] |
| Charts-chartjs | 58.74 [46.48, 98.06] | 44.77 [41.77, 68.44] | 24.90 [24.30, 37.50] | 55.70 [51.80, 101.90] | 42.22 [35.04, 53.31] |
| React-Stockcharts-SVG | 66.99 [54.74, 119.88] | 41.66 [37.90, 64.79] | 54.80 [51.40, 82.10] | 66.70 [59.40, 131.30] | 86.82 [71.69, 116.85] |
| Perf-Dashboard | 63.60 [45.15, 100.18] | 29.10 [27.27, 45.57] | 33.25 [32.40, 57.50] | 77.30 [70.70, 155.70] | 54.41 [43.98, 73.72] |

The same M5 Pro ran the same binaries in two windows on December 29 UTC. Rounds 1 through 4 ran from 15:40 to 15:59. Rounds 5 through 10 ran from 17:34 to 17:58. The one-minute load at session start had a median of 9.93 in the first window and 5.72 in the second. All five engines scored higher in the second window. The windows do not measure a code change.

| Median score | RV8 | Chromium | WebKit | Firefox | Ladybird |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rounds 1 to 4 | 7.75 | 38.24 | 27.97 | 16.91 | 26.55 |
| Rounds 5 to 10 | 13.67 | 56.69 | 41.11 | 34.99 | 38.91 |

#### Reproduce the earlier run

Use the release renderer from [the page tests](#reproduce-both-series). Each engine ran alone with a fresh profile, an 850 × 650 viewport and an 800 × 600 workload frame. The driver served [Speedometer 3.1](https://github.com/WebKit/Speedometer/tree/1386415be8fef2f6b6bbdbe1828872471c5d802a) unchanged over loopback. It sampled progress every half second. Speedometer measured each step inside the page. The driver checked all 580 steps per session and both result formats. A separate check confirmed that all 50 sessions loaded the 156 resources common to all five engines in round 1.

The measured [runner](https://github.com/softwarecorporation/rv8/blob/3361b0354ab88249a72f72dde4827e428e36611f/conformance/speedometer.py) had SHA-256 `a43c7595d45fff7c9c4c623aafbc7647dda538894c13e54ffc4aee237a4c061d`. An external loop selected the engine order. Each engine ran twice in each position and followed each other engine twice.

In `../rv8-benchmarks`, keep the absolute `$renderer` path and run `git checkout --detach 79e8b6bbcb9e5e2c366bbeff18d7b96fb7416743`. The [ten-round command](https://github.com/softwarecorporation/rv8/blob/79e8b6bbcb9e5e2c366bbeff18d7b96fb7416743/conformance/readme.md#run-speedometer-31-on-all-five-engines) now selects the same order with `--round`. Add `--startup 900` to match the startup allowance.

Three attempts exported no scores. WebKit reported no focus after steps 290 and 406 in rounds 5 and 8, and Chromium after step 464 in round 10. All three reports came after the next iteration loaded its first frame. All five engines repeated each affected round in the same order. The table includes every completed round and every iteration in it.

## December 28, 2026

DOM construction showed the largest gap. RV8’s fastest run took 23.20 ms, longer than the slowest of the 40 reference runs (11.00 ms). RV8 had the lowest median for article highlights and block layout, but Ladybird’s ranges overlapped both. Chromium had the lowest median for the feed and multilingual search. Ladybird had the lowest median for shared calendars. These tests do not measure total browsing speed.

| Page time in ms, median [min, max] | RV8 | Chromium 151.0.7922.34 | WebKit 26.5 | Firefox 153.0 | Ladybird 2026.52.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Highlight 384 phrases | 6.05 [4.31, 14.04] | 53.10 [31.40, 65.00] | 59.50 [45.00, 85.00] | 34.50 [30.00, 61.00] | 9.00 [2.10, 11.10] |
| Process 32,768 feed records | 14.88 [10.36, 29.11] | 13.20 [10.00, 15.00] | 16.00 [13.00, 31.00] | 29.50 [20.00, 48.00] | 25.45 [19.20, 29.60] |
| Create and verify 5,000 DOM rows | 33.45 [23.20, 63.03] | 4.60 [3.40, 8.50] | 7.00 [4.00, 9.00] | 8.00 [7.00, 11.00] | 5.25 [4.20, 5.50] |
| Replace 3,072 detached table rows | 15.48 [8.71, 19.48] | 2.90 [1.80, 3.70] | 4.50 [3.00, 6.00] | 8.00 [6.00, 10.00] | 67.80 [43.30, 89.40] |
| Resize 4,096 blocks 32 times | 191.28 [165.55, 282.11] | 201.65 [149.60, 361.50] | 481.00 [319.00, 531.00] | 298.00 [182.00, 1659.00] | 241.65 [131.50, 420.20] |
| Find meeting windows for 2,048 requests | 39.56 [20.17, 42.78] | 38.55 [24.20, 48.10] | 34.00 [28.00, 39.00] | 47.00 [28.00, 233.00] | 33.60 [21.10, 41.00] |
| Index and search 1,792 multilingual itineraries | 12.30 [6.10, 20.30] | 8.55 [6.60, 10.70] | 10.00 [7.00, 22.00] | 13.00 [10.00, 63.00] | 13.80 [9.40, 16.60] |

All 350 measured runs and 350 full warmups passed the same output checks. The [runner](https://github.com/softwarecorporation/rv8/blob/c51d4a2be7296a6766ed10b97231cbce5a1c48c7/conformance/compare_pages.py) checked script hashes, the initial state of each new 800 × 600 page and the identity of each result. Across ten rounds, each engine ran twice in each position. The first five workloads rotated the same way. Calendar and search alternated in the last two positions.

Only the interval measured by `performance.now()` inside each page counts. The layout workload forces synchronous reflow. No timer includes launch, automation, navigation or final paint. In a separate [Speedometer 3.1 compatibility run](../conformance/readme.md#run-speedometer-31-on-all-five-engines), each engine completed all 580 steps at 850 × 650. That run exported no scores.

The Mac ran other builds during this test. One-minute load ranged from 9.41 to 112.77 at session start on a 15-core Apple M5 Pro with macOS 27.0. The [archived charts and embedded JSON](https://github.com/softwarecorporation/rv8/blob/72af04f45cb234684ec8be7ea052d44044912d89/website/index.html) include every sample, even the slowest ones. Repeat on an idle machine before interpreting small differences.

To reproduce, build [RV8 6d13d7a](https://github.com/softwarecorporation/rv8/commit/6d13d7a03a7e001d7f9c5939a8cd2ad01379e6fe) at its [Servo pin](https://github.com/softwarecorporation/servo/commit/6ee1436db99bb53174016e31c7d5430c2e2c1273) with `cargo build --locked --release --features experimental-indexeddb --bin rv8-conformance-renderer`. Pass the absolute path of that binary to the [five-engine instructions](https://github.com/softwarecorporation/rv8/blob/c51d4a2be7296a6766ed10b97231cbce5a1c48c7/conformance/readme.md#run-all-five-engines-on-macos) in a separate checkout of the comparison script. The measured executable’s SHA-256 was `b84e80059493bcfc5360ffe198c2ce6e9a6b6198cc2be82e8b225b570e4df736`.

## JavaScript feed comparison

Run `python3 conformance/compare.py "$renderer" --javascript-feed --engines chromium webkit firefox` with the setup below. The page timer covers JSON parsing, filtering, stable sorting and Unicode string formatting. Input generation, result transfer and the independent Python check of every visible record are outside that timer. This measures one JavaScript workload, not layout, painting or overall browser speed.

On a shared 15-core M5 Pro, the optimized [RV8 build](https://github.com/softwarecorporation/rv8/commit/6d13d7a03a7e001d7f9c5939a8cd2ad01379e6fe) with [Servo](https://github.com/softwarecorporation/servo/commit/6ee1436db99bb53174016e31c7d5430c2e2c1273) returned the same feed as all three references. Each process warmed up on 2,048 records. All five rotating rounds passed. One-minute load rose from 50 to 211 during this run, so repeat on an idle machine before drawing conclusions about small differences.

| 32,768 records, ms | Median | Range |
| --- | ---: | ---: |
| RV8 | 18.68 | 14.30–20.60 |
| Chromium 151.0.7922.34 | 9.90 | 9.50–12.40 |
| WebKit 26.5 | 14.00 | 13.00–16.00 |
| Firefox 153.0 | 27.00 | 24.00–32.00 |

### Repeated JavaScript feed phases

Run `python3 conformance/compare.py "$renderer" --javascript-feed-phases --engines chromium webkit firefox` to see which part of the feed takes time. Each fresh page installs one function, calls it once to warm up, then calls the same function five more times. Each call generates 32,768 records before the page timer starts. Python checks the complete formatted output and stable order after every call, including warmup.

Each process reports the median of its five measured calls for JSON parse, filter, stable sort, format (map and join), total page time and host round trip. The summary gives the median and range of those process medians. Phase medians need not add up to the median total. A zero phase can mean the clock did not resolve it. The host timer includes input generation and result transfer but excludes Python validation. This diagnostic uses a different warmup and more clock reads than `--javascript-feed`; compare results within each workload.

## December 27, 2026

[RV8 732c833](https://github.com/softwarecorporation/rv8/commit/732c83393d7e180fb97005f8b3c76c570fb3a3c3) with [Servo e885014](https://github.com/softwarecorporation/servo/commit/e88501461a0cd1bc1ff76f72a68045fb499de110) led on article highlights and trailed all three reference engines on DOM construction and table edits. The same optimized binary passed 100,457 assertions on 2,022 selected WPT pages on each of two Macs, including fork regression cases.

The [comparison script](../conformance/compare.py) rotates engine order across five rounds. Each sample starts a fresh process, opens an 800 × 600 page and warms up on a smaller input. All 80 measured batches passed their checks. Each cell gives the median [minimum, maximum] on an eight-core Apple M1 Pro with 16 GiB of memory running macOS 26.5.1 on AC power.

| Time in ms | RV8 | Chromium 151.0.7922.34 | WebKit 26.5 | Firefox 153.0 |
| --- | ---: | ---: | ---: | ---: |
| Highlight 384 phrases | 3.71 [3.59, 3.92] | 31.00 [30.50, 31.70] | 43.00 [42.00, 61.00] | 16.00 [16.00, 19.00] |
| Replace 3,072 table rows | 9.86 [9.07, 11.88] | 2.10 [2.10, 2.20] | 3.00 [3.00, 4.00] | 6.00 [5.00, 6.00] |
| Create and verify 5,000 DOM rows | 20.48 [19.24, 22.69] | 5.00 [4.70, 6.80] | 5.00 [5.00, 15.00] | 6.00 [6.00, 10.00] |

These rows time synchronous work inside the page. They exclude startup, navigation and paint. The article test applies four highlights per editable paragraph, then verifies the complete HTML and final selection. The detached table keeps 4,096 rows as it moves forward 2,048 entries and back 1,024. The script checks both orders outside the timer. The DOM test includes checking the attributes, text, count and checksum.

The remaining 20 batches measured a different operation: 200 sequential host calls. Both clocks included the round trips through RV8’s pipe or Playwright. Use `--evaluations --baseline` to compare host latency between two RV8 builds. Those samples do not enter engine comparisons.

The timer matters for table edits. Chromium spent 2.10 ms on the edits alone, but the host waited 55.81 ms for setup, edits and both order checks. RV8 spent 9.86 ms on edits and 30.64 ms on the full request. For DOM rows, the host waited 20.86 ms for RV8 and 6.55 ms for Chromium. Most of RV8's row time went into page work.

| RSS growth after warmup in MiB | RV8 renderer | Chromium process tree | Firefox process tree |
| --- | ---: | ---: | ---: |
| Article highlights | 3.47 [3.45, 3.55] | 12.69 [12.61, 12.75] | 1.92 [1.75, 2.00] |
| Table edits | 22.42 [22.39, 22.52] | 13.34 [13.33, 13.52] | 9.94 [9.86, 10.00] |
| DOM rows | 43.77 [43.58, 43.98] | 33.67 [33.23, 33.75] | 10.28 [10.16, 10.55] |

RSS growth is the difference between two snapshots of resident memory, after warmup and after the workload. It includes setup and validation. Summing a process tree can count shared pages more than once. WebKit uses macOS XPC processes outside the sampled tree, so its memory is unavailable. These measurements do not capture peaks or total browser memory.

On both the M1 Pro and the M5 Pro, RV8 led on highlights and trailed all three engines on table edits and DOM rows. Other builds ran on the M5 Pro during the comparison. Its one-minute load average ranged from 14.05 to 48.12 on 15 cores, versus 2.85 to 5.17 on the M1 Pro. Compare engines within a run, not hardware or releases across runs.

### Creating elements and setting text account for the largest gaps

A separate run grouped the 5,000 rows by operation to time each step. All 20 batches checked node identity, attributes, text, row count and checksum. The grouped test changes the order of work, so its total differs from the row-by-row test above.

| Median time in ms | RV8 | Chromium | WebKit | Firefox |
| --- | ---: | ---: | ---: | ---: |
| Create elements | 5.49 | 0.60 | 1.00 | 2.00 |
| Set attributes | 2.57 | 1.00 | 2.00 | 1.00 |
| Set text | 4.48 | 0.50 | 1.00 | 1.00 |
| Append rows | 2.42 | 0.50 | 1.00 | 1.00 |
| Query rows | 0.18 | 0.10 | 0.00 | 0.00 |
| Read and check rows | 4.27 | 2.60 | 1.00 | 2.00 |
| Total in the page | 20.45 | 5.30 | 5.00 | 6.00 |

Each row has its own median. A zero means the clock did not resolve the interval. Two separate five-second profiles showed both element creation and text insertion building V8 wrappers for DOM nodes. The samples include other work under those calls, so they cannot tell us how much time a wrapper change would save.

### Reproduce the December 27 comparison

To reproduce the run, use a fresh checkout of the linked RV8 revision on macOS. Run these commands from the repository root with a Python virtual environment active:

```sh
git submodule update --init --recursive
cargo build --locked --release --features experimental-indexeddb --bin rv8-conformance-renderer
renderer=target/release/rv8-conformance-renderer
python3 -m pip install playwright==1.62.0
python3 -m playwright install chromium firefox webkit
python3 conformance/wpt.py --renderer "$renderer" --timeout 150
python3 conformance/compare.py "$renderer" --engines chromium firefox webkit
for workload in article-edits table-edits evaluations row-phases; do
    python3 conformance/compare.py "$renderer" --"$workload" --engines chromium firefox webkit
done
```

The [five-engine run with Blood](#blood-shows-less-rss-growth-on-rows) used an earlier RV8 revision. Compare results within a run.

## Reproduce the earlier comparison on RV8 482338d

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

## Where the row time goes

Run the current harness against the same release binary with `python3 conformance/compare.py "$renderer" --row-phases --engines chromium webkit firefox`. The diagnostic groups operations into separate loops and checks node identity. It changes the order of work, so compare columns within this table. Each cell is the median of five fresh runs in milliseconds. The phases have independent medians and need not sum to the median total.

| Operation on 5,000 rows | RV8 [min, max] | Chromium | WebKit | Firefox |
| --- | ---: | ---: | ---: | ---: |
| Create elements | 15.29 [10.86, 17.40] | 0.70 | 1.00 | 3.00 |
| Set attributes | 6.22 [5.62, 7.86] | 1.50 | 2.00 | 2.00 |
| Set text | 9.88 [8.54, 11.20] | 0.70 | 1.00 | 2.00 |
| Append elements | 5.59 [4.09, 7.07] | 0.60 | 2.00 | 1.00 |
| Query elements | 0.46 [0.45, 1.13] | 0.20 | <1 | <1 |
| Read and check | 10.90 [9.66, 22.81] | 3.20 | 2.00 | 2.00 |
| Whole grouped run | 51.81 [41.28, 60.21] | 7.10 | 9.00 | 9.00 |

The largest gap is element creation. A separate macOS sample of the RV8 script thread found 142 of 700 non-cleanup samples in V8 wrapper creation, split evenly between elements and text nodes. WebKit and Firefox reported zero for the median query at their clock resolution.

On a second Mac (M1 Pro), the same RV8 binary took 22.93 ms [22.49, 33.60] inside the page and 23.44 ms [23.01, 34.09] from the host across five runs. Creation took 6.50 ms, attribute writes 3.23 ms, text writes 4.91 ms, insertion 3.15 ms, selection 0.25 ms and checked reads 5.50 ms. Renderer RSS grew by 42.88 MiB [42.61, 43.12]. Both Macs spent more time creating elements than selecting them. Compare engines on the same machine; the second run only checks where RV8 spends time.

## Late slot assignment improved, but reading every rectangle is still expensive

Build [RV8 cdacb1d](https://github.com/softwarecorporation/rv8/commit/cdacb1d9285cad1c631f2be5a2f5a8a6812325b9) with the flags above, save its renderer and run these commands with the current harness. That release passed 56,707 smoke assertions on 918 pages. The table uses the same Mac, reference versions and five-round method as above.

```sh
for workload in slot-late rect-lists rect-all; do
    python3 conformance/compare.py "$renderer" --"$workload" --engines chromium webkit firefox
done
```

| Page work (ms) | RV8 | Chromium | WebKit | Firefox |
| --- | ---: | ---: | ---: | ---: |
| Append 512 children, then name and check each slot | 1.13 [1.11, 1.68] | 5.00 [4.40, 5.70] | <1 [0, 1] | 1 [0, 2] |
| Read the first and last rectangles in each list | 14.22 [12.60, 16.02] | 1.30 [1.10, 1.30] | 1 [1, 2] | 2 [2, 12] |
| Read all 4,096 rectangles in each list | 30.74 [25.77, 36.86] | 3.30 [3.20, 5.30] | 3 [3, 5] | 5 [4, 6] |

Both geometry runs alternate four `Element` and `Range` lists. `--rect-all` also checks every line's width and vertical position inside the timer. Run both: deferring object creation can shift work from list construction to the first read. Median RSS growth for endpoint reads versus full reads was 24.36 versus 27.45 MiB for RV8, 7.58 versus 9.44 MiB for Chromium and 7.20 versus 7.64 MiB for Firefox. Firefox's full-read samples ranged from −36.88 to 10.91 MiB, so its small median difference is inconclusive.

In ten alternating `--slot-late` pairs against [RV8 8ee2252](https://github.com/softwarecorporation/rv8/commit/8ee2252bb762a5b5144cc206638480f7abfbe413), median page time fell from 12.79 to 1.19 ms and host time from 16.25 to 4.80 ms. RSS growth overlapped. An unassigned last child that gains a name can extend the matching slot's list without rescanning its siblings. WebKit's zero median on the page clock was below timer resolution. Its median host time was 3.95 ms versus RV8's 4.00 ms in the cross-engine run.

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

Host time includes automation, setup, mutation checks and cleanup. RSS growth ranges overlapped for both build pairs.

The slot fixture appends each child before assigning its slot name. In a separate five-run trace on an M1 Pro, creating and assigning 512, 1,024 and 2,048 selected children took 16.13, 56.05 and 220.26 ms. At 2,048 children the checked reads took 5.42 ms, mutation checks took 2.46 ms and cleanup took 0.26 ms. Use `--slot-late` to isolate assignment after insertion. `--slot-bulk` times only the reads in its page timer.

## Inline layout got faster, but setup and checks still dominate

Use the current harness with release binaries from the linked revisions. Each row compares ten alternating pairs on the M5 Pro with concurrent builds. Save the earlier binary as `$before` and the later one as `$after`, then run `python3 conformance/compare.py "$after" --baseline "$before" --inline-wrap` or substitute `--string-churn`. For the five-round comparison, replace `--baseline "$before"` with `--engines chromium webkit firefox`.

| Workload and RV8 releases | Earlier page ms | Later page ms | Host median ms | RSS growth median MiB |
| --- | ---: | ---: | ---: | ---: |
| `--string-churn` [cdacb1d](https://github.com/softwarecorporation/rv8/commit/cdacb1d9285cad1c631f2be5a2f5a8a6812325b9) → [194cc65](https://github.com/softwarecorporation/rv8/commit/194cc65852030fad2053984d23bbaa1fbdf8e221) | 78.50 [64.53, 159.83] | 37.94 [33.99, 50.68] | 79.78 → 38.66 | 26.66 → 9.41 |
| `--inline-wrap` [194cc65](https://github.com/softwarecorporation/rv8/commit/194cc65852030fad2053984d23bbaa1fbdf8e221) → [213f0a0](https://github.com/softwarecorporation/rv8/commit/213f0a0c10dfe8cd46c56ea5f765bdd8d71504cd) | 242.26 [219.53, 951.37] | 16.10 [14.01, 21.71] | 378.17 → 107.18 | 27.85 → 27.71 |

The string test writes and reads back 16,384 distinct 1,024-unit Latin-1 attribute values. V8 now passes the string directly to the generated binding instead of retaining every value in the engine's string table. The layout test wraps 4,096 sibling spans four times, alternating one and eight words per line. RV8 now follows inline parents instead of scanning closed siblings. The layout release also changed buffer reuse, attribute allocation and input frame requests. Its RSS ranges overlap.

| Later release, page / host median ms | RV8 | Chromium | WebKit | Firefox |
| --- | ---: | ---: | ---: | ---: |
| Attribute values | 34.53 / 35.12 | 22.30 / 24.68 | 10.00 / 12.99 | 26.00 / 50.41 |
| Inline wrapping | 17.19 / 115.56 | 11.60 / 26.56 | 30.00 / 55.03 | 186.00 / 239.49 |

The inline page timer covers width changes and forced height reads. Host time also includes parsing, initial layout, checking word positions, cleanup and automation. RV8 beat WebKit inside the layout timer but took more than twice as long for the whole operation.

## Blood shows less RSS growth on rows

Build [RV8 1b8ccdd](https://github.com/softwarecorporation/rv8/commit/1b8ccdd7fe2c741e3825eefdec25884ba8903e1b) with its [Servo pin](https://github.com/softwarecorporation/servo/commit/f913dfa8e35387a22442e28e1ac0790836414f38) and the release flags above. Save that binary as `$renderer` and run the current harness. Put the verified macOS arm64 executable from [Blood 0.1.1](https://github.com/context-dot-dev/blood-browser/releases/tag/v0.1.1) on `PATH`.

```sh
blood-browser --version
python3 conformance/compare.py "$renderer" --engines blood chromium webkit firefox
python3 conformance/compare.py "$renderer" --row-phases --engines blood chromium webkit firefox
```

All 50 row and phase samples passed their output checks. Each engine reported an 800 × 600 viewport. These are medians [min, max] from five rotating rounds per workload on the M5 Pro during concurrent builds. The row test measures interleaved DOM operations.

| Engine | Rows, page ms | Rows, RSS growth MiB |
| --- | ---: | ---: |
| RV8 | 30.34 [26.43, 36.15] | 45.06 [41.27, 45.30] |
| Blood 0.1.1 | 9.20 [6.70, 10.00] | 8.19 [7.17, 9.34] |
| Chromium 151.0.7922.34 | 5.20 [3.80, 5.50] | 33.69 [30.33, 33.88] |
| WebKit 26.5 | 5.00 [4.00, 6.00] | unavailable |
| Firefox 153.0 | 6.00 [6.00, 8.00] | 10.22 [9.92, 10.28] |

RSS growth compares RV8's renderer with headless process trees. It excludes startup and differs from proportional memory in a multi-page crawl.

With `--row-phases`, element creation took 8.00 ms [6.00, 10.61] in RV8 and 1.60 ms [1.00, 1.90] in Blood. Setting text took 7.32 ms [5.62, 9.38] and 1.40 ms [0.90, 1.80], respectively. Selector time overlapped at 0.29 ms [0.23, 0.76] and 0.30 ms [0.10, 0.50]. Blood stores [nodes in an arena](https://github.com/context-dot-dev/blood-browser/blob/38f6a2459b53ebb882a5b4be82f89be4b1bbf2cf/pkg/dom/dom.blood#L1-L2) and [checks for existing wrappers](https://github.com/context-dot-dev/blood-browser/blob/38f6a2459b53ebb882a5b4be82f89be4b1bbf2cf/pkg/engine/web/node_reads.blood#L3-L28) on common reads. The comparison does not isolate the effect of either design.

In a separate ten-pair run, `--replace-arguments` compared [RV8 22163cc](https://github.com/softwarecorporation/rv8/commit/22163cc8b54b1457ff13d99abc0848fbb6ccff86) with the RV8 build above. Passing strings directly from V8 reduced the time for 16,384 complete `replaceData` calls from 69.62 ms [59.45, 90.62] to 38.98 ms [34.32, 60.82]. Host medians fell from 70.41 to 39.34 ms and RSS growth from 27.95 to 5.21 MiB. The `--text-arguments` setter control showed no clear timing change.

## Disconnecting an observer no longer scans its target list repeatedly

Use the [1b8ccdd renderer](https://github.com/softwarecorporation/rv8/commit/1b8ccdd7fe2c741e3825eefdec25884ba8903e1b) as `$before` and [a86383d](https://github.com/softwarecorporation/rv8/commit/a86383d9615e7f46eb21a7d2165ef2b6afd8a8c4) as `$after`. Build each with its own Servo pin. Run these commands with the later harness for ten alternating pairs per workload.

```sh
python3 conformance/compare.py "$after" --baseline "$before" --observer-disconnect
python3 conformance/compare.py "$after" --baseline "$before" --replace-arguments
python3 conformance/compare.py "$after" --baseline "$before" --text-arguments
```

| Page work | Before ms [min, max] | After ms [min, max] | Host median ms | RSS growth median MiB |
| --- | ---: | ---: | ---: | ---: |
| Disconnect from 8,192 nodes | 10.69 [7.31, 11.27] | 0.18 [0.11, 0.27] | 53.50 → 38.67 | 17.73 → 17.48 |
| Replace all text 16,384 times | 49.14 [43.10, 67.39] | 31.98 [23.98, 42.78] | 50.38 → 32.51 | 5.19 → 5.21 |
| Set `Text.data` directly | 32.60 [30.80, 46.38] | 32.00 [25.42, 39.51] | 33.20 → 32.59 | 5.19 → 5.21 |

The first timer covers `disconnect()` alone. The host also creates and observes the nodes, checks queued records and a second observer, and reconnects the first observer. Full `replaceData` calls now use the same assignment path as the direct setter. The setter control showed no clear change. These figures come from concurrent builds on the M5 Pro.

## Unchanged text can keep its layout

Use [a86383d](https://github.com/softwarecorporation/rv8/commit/a86383d9615e7f46eb21a7d2165ef2b6afd8a8c4) as `$before` and [f779683](https://github.com/softwarecorporation/rv8/commit/f7796830df9af74c7782999700219488b2376740) as `$after`. Run the later harness on both release binaries with their own Servo pins. The paired rows below use ten alternating runs per side on the M5 Pro during concurrent builds.

```sh
for workload in text-repeat text-reflow connect-replace connect-subtree; do
    python3 conformance/compare.py "$after" --baseline "$before" --"$workload"
done
python3 conformance/compare.py "$after" --text-reflow --engines chromium webkit firefox
```

| Page work | Before ms [min, max] | After ms [min, max] | Host median ms | RSS growth median MiB |
| --- | ---: | ---: | ---: | ---: |
| Repeat the same text | 51.71 [48.67, 62.00] | 0.07 [0.06, 0.13] | 56.99 → 4.83 | 2.34 → 1.26 |
| Change the last line | 56.29 [50.17, 65.85] | 39.10 [35.96, 50.02] | 63.86 → 44.27 | 2.37 → 2.36 |
| Replace children with a prepared subtree | 85.50 [76.46, 286.13] | 2.64 [2.11, 3.45] | 86.05 → 3.20 | 37.93 → 37.93 |
| Append the same subtree | 3.24 [1.87, 6.61] | 2.74 [2.17, 5.52] | 5.37 → 4.16 | 37.99 → 37.90 |

The text workloads each write 1,024 lines 15 times, checking the height and the last line's width after every write. Equal text still notifies observers and the parent. A live range keeps the normal update path. Changing the last line alternates equal-length strings of different widths, so stale layout fails the check. The changed-text path still does layout, with fewer Unicode table lookups for ASCII. The host timer includes setup and cleanup.

The subtree workloads connect 16,384 leaves and check the count and both ends. Replacement now keeps the documents rooted until the delayed connection callbacks finish. This prevents repeated searches when releasing temporary roots. Append timings overlapped. The page timer excludes preparing the detached subtree; RSS growth includes it.

In five rotating rounds of the changed-text workload, RV8 still trailed all three references. The memory columns compare the standalone RV8 renderer with summed process trees. WebKit's XPC processes are outside that tree.

| Engine | Page ms [min, max] | Host ms [min, max] | RSS growth MiB [min, max] |
| --- | ---: | ---: | ---: |
| RV8 | 38.83 [35.09, 40.19] | 42.55 [38.72, 44.34] | 2.34 [2.34, 2.39] |
| Chromium 151.0.7922.34 | 24.40 [20.70, 25.20] | 30.08 [25.52, 32.27] | 14.06 [13.98, 14.08] |
| WebKit 26.5 | 24.00 [22.00, 25.00] | 31.58 [30.68, 35.60] | Unavailable |
| Firefox 153.0 | 34.00 [31.00, 36.00] | 53.38 [41.87, 61.30] | 4.23 [1.84, 11.89] |

## Nullable text writes no longer intern every value

Assigning 16,384 distinct strings to `Text.textContent` took **32.18 ms instead of 75.63 ms**. Median renderer RSS growth fell from **27.80 to 5.16 MiB**. The V8 bridge now passes the original string to the setter without keeping every value in the string table. Null and undefined still clear the text.

Build [e3f9bc7](https://github.com/softwarecorporation/rv8/commit/e3f9bc7ee93cf2eb08ec7d95fa464dad3d99e66f) as `$before` and [0b8445e](https://github.com/softwarecorporation/rv8/commit/0b8445e3ad1e14648c8de6b13369ed8615f558b0) as `$after`, each with its recorded Servo pin. Use the current harness for both binaries. These are ten alternating runs per side on an M5 Pro during concurrent builds.

```sh
for workload in nullable-arguments row-reflow; do
    python3 conformance/compare.py "$after" --"$workload" --baseline "$before"
    python3 conformance/compare.py "$after" --"$workload" --engines chromium webkit firefox
done
```

| Workload | Before ms [min, max] | After ms [min, max] | Host median ms | RSS growth median MiB |
| --- | ---: | ---: | ---: | ---: |
| Write `textContent` | 75.63 [66.92, 101.64] | 32.18 [29.06, 36.45] | 76.14 → 33.05 | 27.80 → 5.16 |
| Edit first and last rows | 78.71 [44.06, 149.78] | 70.41 [38.89, 274.47] | 209.63 → 205.80 | 22.01 → 21.61 |

The setter test preallocates 1,024-unit ASCII, Latin-1 and wide strings before timing. It checks every length and the final value on a detached text node. The warmup uses different inputs and checks nulls, nested conversion and isolated UTF-16 surrogates. This measures conversion and storage, not layout.

The row test edits an existing text node in the first and last of 4,096 blocks, alternating one and two lines 15 times at each end. It forces a height read on every change and checks sibling placement. The host timer also includes building and removing the tree. **The paired timings show no clear reflow improvement.**

Five rotating rounds on the same machine gave these medians. The ranges for RV8 and WebKit row edits overlap. RSS is for the standalone RV8 renderer versus summed browser process trees, and excludes WebKit because its XPC processes escape that tree. RSS growth is neither peak memory nor total allocation.

| Engine | Text writes ms [min, max] | Host ms | RSS growth MiB | Row edits ms [min, max] | Host ms | RSS growth MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| RV8 | 34.44 [32.90, 39.41] | 35.28 | 5.16 | 65.98 [56.94, 133.56] | 162.95 | 21.62 |
| Chromium 151.0.7922.34 | 10.70 [8.00, 14.50] | 14.99 | 33.70 | 24.70 [23.00, 28.20] | 49.62 | 20.62 |
| WebKit 26.5 | 2.00 [2.00, 3.00] | 7.20 | Unavailable | 68.00 [65.00, 70.00] | 113.59 | Unavailable |
| Firefox 153.0 | 18.00 [15.00, 23.00] | 28.84 | 0.08 | 10.00 [9.00, 13.00] | 64.59 | 14.98 |

## Reading across many DOM wrappers is slow

RV8 took **161.97 ms** to read and check `firstChild` 262,144 times across 8,192 distinct parents. Blood took 21.90 ms. Alternating between just two nodes can hide this cost because the V8 bridge remembers recent receivers.

Build [RV8 aa1a3fd](https://github.com/softwarecorporation/rv8/commit/aa1a3fd5ea49584189d6c303704aca115787f137) with its [Servo pin](https://github.com/softwarecorporation/servo/commit/369057542ec31d821708f59bb313bfbad84f928e) as `$renderer`. Use the current harness with [Blood on `PATH`](#blood-shows-less-rss-growth-on-rows):

```sh
python3 conformance/compare.py "$renderer" --receiver-pool --engines chromium webkit firefox blood
```

| Engine | Checked reads ms [min, max] | Host median ms | RSS growth median MiB |
| --- | ---: | ---: | ---: |
| RV8 | 161.97 [156.60, 220.89] | 208.83 | 21.22 |
| Chromium 151.0.7922.34 | 4.40 [4.20, 4.90] | 11.38 | 7.88 |
| WebKit 26.5 | 3.00 [3.00, 4.00] | 9.96 | Unavailable |
| Firefox 153.0 | 5.00 [4.00, 6.00] | 36.28 | 11.20 |
| Blood 0.1.1 | 21.90 [18.90, 23.70] | 35.78 | 6.52 |

Each sample warms up on 256 different parents. The page timer covers 32 passes comparing each child with the original text node by identity. The host timer also covers setup and moving the last child to the first parent, then checking both parents. The page keeps the nodes alive for the second RSS reading. These are five rotating rounds on an M5 Pro during concurrent builds. RSS growth covers the standalone RV8 renderer or the other engines' process trees, with the same [measurement limits](#page-time-and-memory-growth) as above.

## A native identity index saves memory on retained nodes

Blood [reuses existing node wrappers](https://github.com/context-dot-dev/blood-browser/blob/38f6a2459b53ebb882a5b4be82f89be4b1bbf2cf/pkg/engine/web/node_reads.blood#L3-L28). RV8 already preserves wrapper identity, but its reverse lookup also kept a JavaScript `Map` of the same objects. The prototype indexes V8 identity hashes in Rust and checks the actual object on each match, since two objects can share a hash. It leaves the existing roots and their lifetimes unchanged.

These are ten alternating release pairs per workload on an M1 Pro. Both binaries used the `aa1a3fd` baseline above. The candidate changed only the identity index in `v8_glue.rs`. These measurements isolate that experiment, not the combined release. Run the current harness against two saved binaries:

```sh
for workload in named-spans receiver-pool receiver-pairs row-phases; do
    python3 conformance/compare.py "$after" --"$workload" --baseline "$before"
done
```

| Work in the page | Before ms [min, max] | After ms [min, max] | Loaded RSS median MiB | RSS growth median MiB |
| --- | ---: | ---: | ---: | ---: |
| Retain 32,768 named spans | 81.69 [76.12, 93.32] | 67.64 [65.75, 71.33] | 108.90 → 102.55 | 39.91 → 33.67 |
| Read children across 8,192 parents | 60.13 [49.71, 67.81] | 51.77 [40.66, 59.31] | 90.77 → 89.08 | 21.10 → 19.74 |
| Alternate `nodeType` on two nodes | 23.85 [22.59, 33.78] | 23.45 [22.73, 33.50] | 76.23 → 76.16 | 0.03 → 0.05 |
| Build and check 5,000 rows | 21.59 [20.42, 31.37] | 19.96 [18.37, 27.62] | 111.63 → 110.72 | 40.38 → 39.87 |

The retained spans finished faster in every pair and used **6.35 MiB less loaded RSS** at the median. The other timing ranges overlap. On the M5 Pro the span test also used less loaded memory (109.21 → 102.43 MiB), but concurrent builds made the timing inconclusive. Neither test measures how much memory a page releases after dropping its nodes.

### A class pointer per object cost more memory

We kept the identity index and rejected a follow-up that cached the wrapper class on every rooted object. On the M1 Pro, the extra field raised loaded RSS in 39 of 40 alternating release pairs. The four workloads were `--receiver-pool`, `--receiver-pairs`, `--named-spans` and `--rect-all`, with ten pairs each.

Retaining 32,768 named spans used 102.55 → 103.40 MiB at the median and ran slower in nine pairs. Page time went from 67.57 ms [65.75, 70.18] to 70.53 ms [65.71, 81.67]. The receiver pool had a lower median with the field, 51.25 → 47.89 ms, but the ranges overlapped [41.49, 57.77] and [38.55, 56.26]. That result did not justify charging every retained object for the cache.

### Two entries per thread help alternating DOM reads

The previous cache remembered one receiver. Switching between two nodes forced a lookup in the shared class registry on every read. A separate instrumented V8 test counted 2,000 registry lookups for 2,000 alternating reads before the change and two after. The extra entry costs eight bytes per thread on arm64 and leaves the size of each wrapper unchanged.

These are medians [min, max] for ten alternating release pairs per workload on an M1 Pro. Each sample used a fresh renderer. The host clock includes setup, checks and the return trip. RSS covers the loaded renderer.

| Work in the page | Page ms before → after [min, max] | Host ms before → after | Loaded RSS MiB before → after |
| --- | --- | --- | --- |
| Alternate 250,000 `nodeType` reads between Text and Comment | 23.59 [22.55, 26.36] → 21.44 [20.67, 25.12] | 24.01 → 21.88 | 76.41 → 76.49 |
| Retain 32,768 named spans | 69.84 [65.94, 81.05] → 65.65 [63.24, 68.36] | 72.31 → 68.10 | 102.74 → 102.77 |
| Check `firstChild` across 8,192 parents | 51.18 [43.42, 57.90] → 50.85 [40.28, 55.48] | 79.38 → 75.58 | 89.43 → 89.48 |

The alternating reads finished sooner in nine pairs and the spans in all ten. The larger pool split five to five and the result reversed with run order. Neither that workload nor loaded memory showed a clear improvement.

For `$before`, build [RV8 cabe2df](https://github.com/softwarecorporation/rv8/commit/cabe2dfd308787205e82edc89f08ab4007dbeee8) with its recorded pin. For `$after`, apply only the [two-entry cache](https://github.com/softwarecorporation/servo/commit/51f20bc1dd19d1d5cd358e93f41f151c93fe5b26) to that pin and rebuild. Use the same harness for both:

```sh
for workload in receiver-pairs named-spans receiver-pool; do
    python3 conformance/compare.py "$after" --"$workload" --baseline "$before"
done
```

### Single-class `closest()` calls take less time

For a single class selector, RV8 walks the ancestors and checks the class directly. Across ten alternating release pairs on an M1 Pro, **32,768 checked calls took 23.34 ms before and 12.69 ms after**. Every pair finished sooner. Mixed selectors and loaded renderer memory showed no clear improvement.

| Work in the page | Page ms before → after [min, max] | Host ms before → after | Loaded RSS MiB before → after |
| --- | --- | --- | --- |
| Single-class `closest()` | 23.34 [22.73, 33.92] → 12.69 [12.47, 20.01] | 23.57 → 12.88 | 77.74 → 77.77 |
| 16,000 mixed `querySelector()`, `matches()` and `closest()` calls | 5.50 [5.28, 9.70] → 5.47 [5.38, 9.06] | 5.73 → 5.71 | 77.65 → 77.70 |

Each sample warms a fresh renderer. The single-class test checks every result on shallow and deep nodes, then swaps which ancestor matches halfway through. Both clocks exclude construction of the detached tree. The host time includes changing the classes and returning the result. Neither test measures page load or paint.

Build [RV8 cabe2df](https://github.com/softwarecorporation/rv8/commit/cabe2dfd308787205e82edc89f08ab4007dbeee8) with its recorded Servo pin for `$before`. For `$after`, apply only the [single-class matcher](https://github.com/softwarecorporation/servo/commit/fae01664ff2bcdd7e867fd31612046a3ea430978) to that pin and rebuild. Run both with the same harness:

```sh
python3 conformance/compare.py "$after" --closest-class --baseline "$before"
python3 conformance/compare.py "$after" --selectors --baseline "$before"
```

### A single ID lookup skips the general ancestor matcher

For `closest('#hit')`, RV8 now [checks each ancestor's ID directly](https://github.com/softwarecorporation/servo/commit/adf152d607df9441eebe0f79e1be41d551e4b06b), respecting the document's case rules. **The ID batch finished sooner in all 20 release pairs** on both the page and host clocks. The class control split evenly on the page clock. Neither Mac showed a clear memory saving.

| Machine and selector | Page ms before → after [min, max] | Host ms before → after | Loaded renderer RSS MiB |
| --- | --- | --- | --- |
| M1 Pro, ID | 24.18 [20.01, 56.92] → 10.33 [8.37, 14.77] | 25.37 → 11.00 | 77.41 → 78.35 |
| M5 Pro, ID | 26.36 [23.03, 28.23] → 10.54 [9.64, 13.48] | 27.42 → 11.22 | 78.11 → 78.14 |
| M1 Pro, class | 14.33 [12.71, 23.29] → 14.19 [12.58, 28.78] | 16.00 → 15.35 | 78.16 → 78.40 |
| M5 Pro, class | 15.64 [14.18, 17.56] → 15.93 [13.35, 17.95] | 16.08 → 16.61 | 78.87 → 78.93 |

Each row summarizes ten alternating pairs on a busy Mac. A fresh renderer warms up on a separate tree, then checks 32,768 hits and misses on shallow and deep nodes. The host clock includes swapping the matching ancestor halfway through. Both clocks exclude tree construction, navigation and paint.

In five separate M5 Pro runs, the same ID batch took a median 11.17 ms in RV8, 35.20 ms in Chromium 151, 54.00 ms in WebKit 26.5 and 33.00 ms in Firefox 153. RSS grew by 8.56 MiB for RV8's renderer, 5.59 MiB for Chromium's process tree and 3.22 MiB for Firefox's. These scopes differ, and the harness cannot attribute WebKit RSS on macOS. This comparison covers one selector workload only.

Build [RV8 c5d96a5](https://github.com/softwarecorporation/rv8/commit/c5d96a535724ecd7f948df53eb43cff659929c06) and [RV8 3d74536](https://github.com/softwarecorporation/rv8/commit/3d7453633cd029855b652da3e0adec429f446263) with their recorded pins. These builds include other changes. Use the [same harness](https://github.com/softwarecorporation/rv8/commit/55e9c05b82502088f7839ca7aa356c113394c31c) for both:

```sh
python3 conformance/compare.py "$after" --closest-id --baseline "$before"
python3 conformance/compare.py "$after" --closest-class --baseline "$before"
python3 conformance/compare.py "$after" --closest-id --engines chromium webkit firefox
```

### Editing one row no longer rebuilds all 4,096 blocks

On an M1 Pro the checked row edits took **6.51 ms instead of 22.13 ms**. The host waited 50.44 ms instead of 65.41 ms, including building and removing the rows. Both clocks improved in all ten pairs. A separate CPU profile of repeated first-row edits found 820 samples under full box-tree construction before the change and none after it. The engine still places the siblings, but rebuilds only the edited block when it has a single text run and no other box damage.

| Machine | Page ms before → after [min, max] | Host ms before → after [min, max] | Loaded renderer RSS MiB |
| --- | --- | --- | --- |
| M1 Pro, quiet | 22.13 [17.02, 24.95] → 6.51 [6.19, 7.44] | 65.41 [63.05, 75.46] → 50.44 [40.05, 51.87] | 95.58 → 94.66 |
| M5 Pro, concurrent builds | 48.38 [33.58, 66.40] → 16.28 [10.06, 30.48] | 156.61 [108.14, 188.02] → 118.48 [85.51, 156.77] | 95.26 → 94.01 |

These are medians from ten alternating release pairs per machine. Each sample warms a fresh renderer on 64 rows, then edits the first and last rows 15 times each. Every edit forces a height read. The harness also checks node identity and the following sibling's position. Neither clock includes startup, navigation or painting. The separate `--text-reflow` control on the M1 Pro showed no clear improvement: 22.31 [21.39, 32.70] → 22.63 [21.46, 32.63] ms. The row result does not predict general text editing speed.

To isolate this change, build [RV8 5f2020d](https://github.com/softwarecorporation/rv8/commit/5f2020d4cc9df49436ab03266f053679617e0c18) with its recorded Servo pin for `$before`. For `$after`, build the same sources with only the [single-text block change](https://github.com/softwarecorporation/servo/commit/bf1ebe0870def3fbc7d8cdfd0bedb6d0d5c91ef5) applied to that pin. Use the same harness for both:

```sh
python3 conformance/compare.py "$after" --row-reflow --baseline "$before"
python3 conformance/compare.py "$after" --text-reflow --baseline "$before"
```

### Creating the rows costs more than editing them

On the M1 Pro, [RV8 46aa5ef](https://github.com/softwarecorporation/rv8/commit/46aa5ef2687ac14e61300232325f5243bcf2fe44) with [Servo ae4e154](https://github.com/softwarecorporation/servo/commit/ae4e154989b7e653cabe44e19fe91485010ca424) finished 30 edits sooner than Chromium in all five rounds. Chromium finished the full request sooner every time. Each round rotated identical JavaScript through four fresh, warmed engines. These are medians [min, max]. The host clock includes constructing 4,096 rows, initial layout, the edits, validation, removal and the return trip. It excludes process startup, navigation and paint.

| Engine | Edit loop ms | Host ms | Loaded RSS MiB | RSS increase MiB |
| --- | ---: | ---: | ---: | ---: |
| RV8 | 6.56 [6.35, 7.95] | 50.44 [48.40, 58.89] | 94.38 [94.02, 94.59] | 19.88 [19.73, 20.09] |
| Chromium 151.0.7922.34 | 18.50 [17.70, 18.80] | 36.39 [35.01, 39.52] | 268.23 [267.75, 268.39] | 20.58 [20.55, 20.61] |
| Firefox 153.0 | 5 [3, 6] | 27.21 [26.53, 28.47] | 980.08 [979.45, 985.77] | 8.77 [8.25, 10.77] |
| WebKit 26.5 | 50 [49, 54] | 81.39 [80.95, 96.45] | unavailable | unavailable |

Firefox and WebKit reported whole milliseconds in the page. The memory columns cannot rank browser footprints: RV8 counts one renderer, Chromium four processes and Firefox six. Summing RSS can count shared pages twice. WebKit's XPC processes fall outside the tree. Each increase is the difference from that run's warm snapshot, not a peak or private allocation count.

In five separate diagnostic rounds we split the request at the first layout read and the first edit. Building the connected rows took 12.25 ms [11.75, 12.32] in RV8 and 1.50 ms [1.50, 1.60] in Chromium. First layout took 28.45 ms [26.43, 30.11] and 11.90 ms [11.70, 14.70], respectively. Together those steps took 40.70 ms in RV8, 13.40 ms in Chromium, 18 ms in Firefox and 23 ms in WebKit.

### Direct-child queries still spend time on deep trees

On the same builds, each round ran 256 pairs of `:scope > .hit` and `:scope > button` queries. Each tree has 4,098 descendants, but only 34 are direct children in the deep tree. Both timers exclude construction and the final reparenting and snapshot checks. The page clock includes checking the two matches by identity. Loaded RSS follows the checks and tree release, without forced garbage collection.

| Engine | Deep page / host ms | Wide page / host ms | Deep / wide loaded RSS MiB |
| --- | ---: | ---: | ---: |
| RV8 | 18.76 / 18.92 | 16.10 / 16.28 | 78.77 / 78.67 |
| Chromium | 4.30 / 5.17 | 6.00 / 7.29 | 246.70 / 246.72 |
| Firefox | 7 / 8.09 | 5 / 5.91 | 970.92 / 971.59 |
| WebKit | 32 / 32.65 | 29 / 29.99 | unavailable |

These are five-run medians. RV8 took longer than Chromium and Firefox on both shapes, and less time than WebKit. The deep WebKit host samples ranged from 32.48 to 53.03 ms. Run the current [comparison harness](../conformance/compare.py) with the saved release renderer from the revision above and Python Playwright 1.62.0:

```sh
for workload in row-reflow direct-deep direct-wide; do
    python3 conformance/compare.py "$renderer" --"$workload" --engines chromium firefox webkit
done
```

### Cheaper font lookup helps the first layout

On the M1 Pro, the [font lookup change](https://github.com/softwarecorporation/servo/commit/73f3f88e5d255891b63efaadf71b10c922c68a89) cut the time for the first layout of 4,096 monospace rows in **all ten alternating release pairs**. Servo now borrows font templates during selection, normalizes small caps before the glyph cache lookup and uses integer hashing for glyphs. The shaped-text cache still uses its original string hasher.

| `--row-reflow` phase | Before ms [min, max] | After ms [min, max] |
| --- | ---: | ---: |
| Construct the rows | 11.87 [11.20, 19.88] | 11.74 [11.32, 17.48] |
| First layout | 29.03 [25.68, 31.64] | 25.54 [20.47, 26.96] |
| 30 edits and height checks | 6.51 [6.32, 7.62] | 6.95 [6.44, 7.68] |
| Host round trip | 50.43 [47.24, 61.04] | 47.37 [42.19, 53.55] |

The host finished sooner in eight pairs, but edits alone took longer in eight. Median RSS growth was 19.83 MiB on both builds. A separate mixed-script test showed no clear layout gain. These results apply to this workload, not browsing speed in general.

Five rotating rounds with the same candidate show where the gap remains. RV8 finished the edits sooner than Chromium, but took longer to construct and lay out the rows. The host clock includes validation, removal and the return trip. It excludes launch, navigation and paint. The [process-count caveat](#creating-the-rows-costs-more-than-editing-them) applies to these medians too.

| Engine | Construction ms | First layout ms | Edits ms | Host ms [min, max] | RSS increase MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| RV8 with font change | 12.00 | 24.49 | 6.78 | 45.97 [41.98, 55.78] | 19.84 |
| Chromium 151 | 1.50 | 12.30 | 18.20 | 35.44 [34.98, 41.86] | 20.56 |
| Firefox 153 | 3 | 15 | 6 | 27.30 [26.71, 28.92] | 8.70 |
| WebKit 26.5 | 2 | 21 | 50 | 81.36 [80.71, 123.40] | unavailable |

For `$before`, use the [single-text block build](#editing-one-row-no-longer-rebuilds-all-4096-blocks) described above. For `$after`, apply only the linked font change to that build. Run the same current harness on both:

```sh
python3 conformance/compare.py "$after" --row-reflow --baseline "$before"
python3 conformance/compare.py "$after" --row-reflow --engines chromium firefox webkit
```

## Discarded documents release CSS image buffers sooner

[Clearing the layout image cache at pipeline exit](https://github.com/softwarecorporation/servo/commit/30ac17e40a55597507b7d3878d6af10d42f20c74) released 32 MiB of decoded pixels by the first 100 ms sample. The previous implementation still held all 32 MiB after 1.5 seconds. This measures the lifetime of those buffers, not process RSS or a time bound on reclamation.

Two instrumented debug builds loaded eight distinct 1,024 × 1,024, four-byte-per-pixel backgrounds from a local server with `Cache-Control: no-store`. We checked the painted tiles before discarding the document, then counted live buffers through weak references at 100, 500 and 1,500 ms. Both run orders gave the same result for iframe removal, iframe removal with a retained document reference, `location.replace()` and closing a second tab. The surviving tab still painted its delayed image.

Removing elements alone and navigating with a retained history entry did not trigger pipeline exit in this test. Both rendered correctly, but neither contributes to the memory result.

## Ordinary DOM elements use 16 fewer inline bytes

Storing the customized built-in `is` name in optional element data shrank `Element` from 336 to 320 bytes on arm64. The optional allocation grew from 216 to 224 bytes. An instrumented parse of 2,000 table rows created 18,010 elements and no optional allocations.

On an M1 Pro, ten alternating release pairs per workload used 80 fresh renderer processes. Each sample checked the document before measuring single-process RSS after 500 ms. The differences are small and the ranges cross zero. The small table and customized buttons changed direction with run order.

| Workload | Median RSS before → after (MiB) | Median paired change [min, max] (MiB) | Lower in |
|---|---:|---:|---:|
| 20 rows, 180 table descendants | 85.609 → 85.563 | −0.031 [−0.375, +0.297] | 5/10 |
| 2,000 rows, 18,000 table descendants | 162.719 → 162.516 | −0.125 [−0.609, +0.266] | 8/10 |
| Four buttons, three custom upgrades | 83.055 → 83.008 | −0.016 [−0.406, +0.313] | 5/10 |
| 32,768 retained named spans | 102.922 → 102.703 | −0.219 [−0.469, +0.313] | 7/10 |

For the repeatable span case, build [RV8 f37ddb1](https://github.com/softwarecorporation/rv8/commit/f37ddb14003c9535596b5f60170fb8b511086147) with its recorded pin, then apply only the [optional `is` change](https://github.com/softwarecorporation/servo/commit/65aafd02bd5ca99e440b73bbe5851c045834be58) to that pin and rebuild. Run `python3 conformance/compare.py "$after" --named-spans --baseline "$before"`. The paired change in RSS growth after 128 warmup spans was −0.195 MiB. Page time changed direction with run order. These snapshots do not measure peak or private memory.

### Creating attribute nodes adds to the navigation gap

[RV8 f71fc60](https://github.com/softwarecorporation/rv8/commit/f71fc602288801059a148274bf03c740ec972d5a) took longer than all three reference engines to navigate to each local page. Each page builds 3,000 spans with the same 10,000 attributes and checks the names, order and values. The first page uses markup. The second calls `setAttribute`. The third creates an `Attr`, sets its value and calls `setAttributeNode` for each write.

| Engine | Markup ms | `setAttribute` ms | `Attr` ms | RSS growth in the same order, MiB |
| --- | ---: | ---: | ---: | --- |
| RV8 | 42.98 | 40.77 | 54.74 | 33.32 / 32.10 / 38.91 |
| Chromium 151 | 17.18 | 19.70 | 20.82 | 23.96 / 24.20 / 24.81 |
| Firefox 153 | 28.34 | 24.89 | 29.31 | 33.47 / 32.15 / 35.74 |
| WebKit 26.5 | 38.95 | 19.59 | 21.76 | Unavailable |

These are medians from eight rounds on an eight-core M1 Pro with 16 GiB of RAM and macOS 26.5.1. Each session starts on a blank page. The host clock stops when the navigation command returns. RV8 waits for a frame; Playwright waits for `load`. Reading the title adds a separate round trip, with medians of 0.14–0.15 ms for RV8 and 18.84–22.52 ms for WebKit. Neither measurement isolates paint. RSS growth compares snapshots after 500 ms on each page. RV8 counts one renderer, Chromium and Firefox include their child processes, and WebKit's XPC processes are outside the tree.

In ten separate rounds, grouping the calls by operation put the largest gap in `createAttribute`: **10.97 ms [10.04, 14.48] in RV8 versus 2.95 ms [1.90, 4.80] in Chromium**. Assigning the values took 2.17 versus 1.25 ms and attaching the nodes took 4.25 versus 1.50 ms. The full grouped run took 34.17 versus 10.15 ms. This clock runs inside the page and excludes navigation. It cannot explain the whole navigation gap.

To repeat, build the linked release with [its Servo pin](https://github.com/softwarecorporation/servo/commit/0465d3dbd10e183942d079c459e880384dec071f) and `experimental-indexeddb`. Run the [current attribute harness](../conformance/readme.md#compare-synchronous-page-work) against that binary with Playwright 1.62.0.

### Overwriting parsed attributes defers work until the page requests nodes

The first 10,000 `setAttribute` calls took **9.95 ms before and 5.27 ms after** RV8 stopped constructing `Attr` nodes just to change a value. Every pair finished sooner. After two writes, renderer RSS growth was 5.62 MiB lower at the median of the paired differences. A page that then requested all the nodes paid much of that cost at lookup.

| After parsing 3,000 rows | RV8 before | RV8 after | Chromium 151 |
| --- | ---: | ---: | ---: |
| First overwrite, ms | 9.95 | 5.27 | 3.45 |
| Second overwrite, ms | 5.07 | 4.92 | 3.05 |
| RSS growth after two writes, MiB | 9.41 | 3.81 | 8.55 |
| Get and keep all `Attr` nodes, ms | 3.50 | 6.90 | 1.65 |
| Third overwrite, ms | 5.13 | 5.12 | 2.85 |
| RSS growth after the third write, MiB | 10.41 | 10.00 | 15.65 |

These are medians from 12 rounds on the M1 Pro. The final paired RSS change ranged from −0.77 to +0.03 MiB. In a separate control that obtained all nodes before any writes, the first overwrite took 5.71 vs 5.33 ms and the paired differences crossed zero. These measurements cover synchronous loops and checked single-renderer snapshots, excluding navigation and paint from the timers. They do not establish a peak memory or whole-page speed improvement.

To reproduce the isolated change, build [RV8 4257789](https://github.com/softwarecorporation/rv8/commit/4257789d2d2be5f0490217383a4b60f91e2715ea) with its recorded Servo pin and `experimental-indexeddb`. Apply only [the attribute overwrite patch](https://github.com/softwarecorporation/servo/commit/b426ec06a15ca707f0b9e03f87126b7cbe9b36cc) to that pin, rebuild and run the [overwrite comparison](../conformance/readme.md#compare-synchronous-page-work) with Playwright 1.62.0.

### Splitting the last text node skips a sibling walk

With a live Range after the last child, [256 splits](../conformance/readme.md#compare-synchronous-page-work) took **9.305 ms before and 0.200 ms after** on the M1 Pro. All six alternating release pairs improved (8.97–9.64 vs 0.20–0.25 ms). RV8 uses the parent's child count only if the original node is still its next-to-last child after insertion. A script can move it during insertion.

One trailing comment forces the original path. That control took 18.275 vs 18.010 ms, with three of six pairs faster. Without a local Range, both tail runs took about 0.19 ms. Median paired renderer RSS after the checked tail workload changed by −8 KiB (−304 to +272 KiB), so there is no evidence of a memory saving.

| Page loop on the M5 Pro, median ms [min, max] | Last child | Before a comment |
| --- | ---: | ---: |
| RV8 candidate | 0.64 [0.34, 1.33] | 76.62 [39.98, 162.67] |
| Chromium 151 | 35.70 [28.00, 36.80] | 30.10 [29.30, 33.20] |
| WebKit 26.5 | 56.00 [52.00, 68.00] | 54.00 [45.00, 69.00] |
| Firefox 153 | 0 [0, 1] | 0 [0, 1] |

These five rotating rounds ran alongside builds. Firefox's timer could not resolve most samples. The loop excludes setup, layout and navigation. In a separate ten-pair M5 Pro run, the median host request including setup and checks fell from 95.87 to 61.84 ms for the last child. The interior results overlapped widely. To isolate the change, build [RV8 b79e707](https://github.com/softwarecorporation/rv8/commit/b79e70742819a267b6d340223b72731b1d96cb68) with `experimental-indexeddb`, then apply only [the split offset change](https://github.com/softwarecorporation/servo/commit/7483fb062efcc3867c0a1ff70112f07afe208e9d) to its Servo pin and rebuild.

### Editing a prefix no longer decodes an untouched tail

On the M5 Pro, 16,384 checked `replaceData` calls fell from **485.55 ms to 5.34 ms** at the median of ten alternating pairs. All ten pairs improved. The text node contained 4,096 lone high surrogates after the edit. RV8 used to rebuild both the original UTF-16 units and the display string on every edit. It now updates just the edited span when no surrogate can be split or joined. Renderer RSS growth was similar (7.84 vs 7.88 MiB).

In a separate five-round comparison, all four engines ran the same loop and preserved the full text and Range offsets. These are medians [minimum, maximum] with other builds running. The page timer excludes setup, navigation and paint.

| Engine | Page time (ms) | RSS growth (MiB) |
| --- | ---: | ---: |
| RV8 renderer | 5.73 [5.19, 6.25] | 7.92 [7.83, 7.92] |
| Chromium 151 | 9.50 [8.20, 13.70] | 4.56 [4.53, 4.66] |
| WebKit 26.5 | 11.00 [10.00, 13.00] | unavailable |
| Firefox 153 | 35.00 [28.00, 48.00] | 1.28 [1.19, 1.33] |

This is an unusual input. On a second Mac (M1 Pro), 2,999 edits at the front, middle or end improved in all 72 paired runs with isolated high or low surrogates. The ASCII and well-formed mixed controls improved in only 35 of 72 pairs. The RSS figures compare a renderer with browser process trees, not peak memory or whole-browser efficiency.

To reproduce the first two runs, build the same release baseline as the attribute test above. Apply only [the scalar edit patch](https://github.com/softwarecorporation/servo/commit/7c5c0781786f0137d0b4ff434ca01e9eecddb9cc) to that Servo pin, rebuild and use the [current text comparison commands](../conformance/readme.md#compare-synchronous-page-work).

### Attribute reads saved the most time on small lists

On an M1 Pro running macOS 26.5.1, all 18 paired rounds improved. RV8 skips empty lists, compares strings for up to four attributes and keeps atom comparisons on larger lists. At 32 attributes, `hasAttribute` alone improved in only five rounds. Chromium still completed the combined workload in about a seventh of RV8's time.

| Median per session | Before | After | Chromium 151 | Paired saving, median [min, max] |
| --- | ---: | ---: | ---: | ---: |
| Sum of 42 read loops (ms) | 224.965 | 204.635 | 30.250 | 19.250 [10.480, 33.320] |
| Navigation including warmup and loops (ms) | 239.454 | 218.652 | 40.407 | 19.633 [7.703, 34.429] |
| Renderer RSS growth (MiB) | 13.805 | 13.758 | 7.328 | 0.055 [−0.266, 0.391] |

The read loops exclude setup, navigation and paint. The RSS range crosses zero, so this run does not show a clear memory saving. To reproduce it, build [RV8 f8aeadd](https://github.com/softwarecorporation/rv8/commit/f8aeaddf8848d6117a690cff6346cdc2addc6cb0) with its recorded Servo pin and `experimental-indexeddb` in release mode. Apply only [the qualified attribute read patch](https://github.com/softwarecorporation/servo/commit/aca58acb5050724f2aca05b78a3efc016a7aca38) to that pin, rebuild and run the [attribute read comparison](../conformance/readme.md#compare-synchronous-page-work) with Playwright 1.62.0.

### Native DOM callbacks still trail other engines

Keeping the return slot and string arguments in [one V8 callback frame](https://github.com/softwarecorporation/servo/commit/adfffa735c6dd88907f5cbe79435b0e9b75d9aba) reduced the total time for nine DOM read loops in all 18 M1 Pro pairs. The median paired reduction was **5.22%** (11.960 ms, range 0.680 to 19.990 ms). Session medians went from 229.555 to 217.770 ms. Renderer RSS growth went from 12.125 to 12.227 MiB. The paired change ranged from −0.078 to +0.281 MiB, so this run shows no clear memory saving.

A separate six-round run compared that candidate with three Playwright browsers. The nested case converts a JavaScript object to an attribute name, checking object identity, a lone surrogate and a second attribute getter inside the conversion. It accounts for 81.640 ms of RV8's median case timings.

| Median per session | RV8 candidate | Chromium 151 | WebKit 26.5 | Firefox 153 |
| --- | ---: | ---: | ---: | ---: |
| Sum of nine read loops (ms) | 218.865 | 41.400 | 27.500 | 53.500 |
| Nested conversion alone (ms) | 81.640 | 14.950 | 11.000 | 20.000 |
| Initial renderer RSS (MiB) | 68.312 | 72.094 | 102.625 | 178.711 |
| Renderer RSS growth after one second (MiB) | 12.305 | 9.609 | 14.117 | 3.492 |

Use the **after** build from the attribute read comparison above as the baseline. Apply only the callback frame change to that Servo checkout, rebuild and run [both callback commands](../conformance/readme.md#compare-synchronous-page-work). These isolated release builds predate later changes to DOM string handling. In this run both RV8 builds replaced a lone surrogate in an attribute with U+FFFD in a separate probe. The timed checks use well-formed attribute values and preserve the lone surrogate in a text node.

The machine ran macOS 26.5.1 with Playwright 1.62.0. Page timers exclude navigation, setup and paint. Browser clocks can round individual short cases to zero. RSS includes shared pages and different process responsibilities, so these figures cannot rank whole-browser or peak memory.

The same paired run on an M5 Pro compiling several engine builds showed no consistent difference. The candidate won 9 of 18 pairs, with timing differences from −538 to +499 ms. Keep build jobs off the benchmark host when checking a small change like this one.

### Skipping ignored listener results saves object handles

When a Web IDL callback declares an `undefined` return, RV8 can [discard the result inside V8](https://github.com/softwarecorporation/servo/commit/6d03458adc3a54309e38b0463bedf655e848ac84). This avoids retaining native handles for objects that script returns and the browser ignores. Callbacks that use their results, including `onclick` cancellation and promises, still receive them.

The [listener comparison](../conformance/readme.md#compare-synchronous-page-work) ran 12 paired release rounds on an M1 Pro with macOS 26.5.1. In the four cases below, each dispatch called eight functions on a detached element. A fresh object per callback took **31.44% less time** at the paired median (range 24.57–35.32%). Renderer CPU time fell 32.35%. Chromium still took less than half as long as RV8 in this case.

| Return value, median µs per dispatch | Before | After | Chromium 151 | Pairs faster |
| --- | ---: | ---: | ---: | ---: |
| Fresh object | 4.810 | 3.309 | 1.552 | 12/12 |
| Shared object | 3.515 | 3.285 | 1.524 | 12/12 |
| Number | 3.300 | 3.280 | 1.529 | 5/12 |
| `undefined` | 3.271 | 3.268 | 1.531 | 7/12 |

For 65,536 fresh returns, median renderer RSS growth fell from 13,240 KiB [12,176, 14,576] to 24 KiB [16, 32]. This measures resident memory during a fixed burst, not a live heap after collection. Neither numeric nor `undefined` returns show a consistent timing gain. The test excludes navigation, layout and paint.

To isolate the change, build the same release renderer twice, applying only the linked callback code generation change to the second build. The measured binaries had SHA-256 prefixes `88f95dc29649` and `3e3544ae9f6c`. They were experimental builds, not a comparison between two RV8 releases.

### Signed integer getters avoid a conversion

[Returning the tagged integer directly to V8](https://github.com/softwarecorporation/servo/commit/20f13dcdfc0af1217eee4360253818b20cddc612) saved about four nanoseconds per read. All three integer cases improved in 12 of 12 pairs. Neither boolean control showed a consistent difference.

| Median ns per read | Before | After | Paired time change, median [min, max] |
| --- | ---: | ---: | ---: |
| `nodeType` | 78.37 | 73.94 | −5.57% [−7.66, −4.43] |
| `childElementCount`, 128 children | 77.31 | 72.85 | −5.98% [−7.08, −1.93] |
| `Text.length` | 76.60 | 72.49 | −5.42% [−7.47, −4.15] |
| `isConnected`, attached | 74.09 | 73.76 | −0.44% [−2.38, +1.20] |
| `isConnected`, detached | 72.71 | 72.19 | −0.77% [−2.65, +1.25] |

The [getter comparison](../conformance/readme.md#compare-synchronous-page-work) used the same M1 Pro and baseline as the listener test. Only the signed return patch differed (candidate SHA-256 prefix `7200a7537378`). Each sample takes the median of three batches of 524,288 checked reads. The timers exclude navigation and the checks for other numeric types, invalid receivers and isolated script worlds. This run did not measure memory or full-page latency.

### Two cached receivers help when getters switch between nodes

V8 getters used to look up the native receiver again whenever the node changed. Keeping [two receivers](https://github.com/softwarecorporation/servo/commit/6f5f63fc411d5c529fe72847ed8a6ed7883f05ac) cut the page time for random `firstChild` reads across two parents in all 12 M1 Pro pairs. The median paired saving was **5.72%** (range 2.77–8.22%). Renderer CPU time fell in all 12 pairs too, by 5.14% at the median.

| 393,216 checked reads, median ns per read | Before | After | Chromium 151 | Pairs faster |
| --- | ---: | ---: | ---: | ---: |
| `firstChild`, two random parents | 97.80 | 92.00 | 8.77 | 12/12 |
| `firstChild`, two alternating parents | 96.44 | 92.93 | 8.39 | 11/12 |
| `id`, two alternating parents | 156.52 | 145.00 | 19.58 | 11/12 |
| `firstChild`, one parent | 86.47 | 87.70 | 8.65 | 4/12 |
| `firstChild`, 8,192 parents in sequence | 173.84 | 170.16 | 9.66 | 6/12 |

The random case ranged from 94.58 to 101.88 ns before and 90.51 to 95.29 ns after. Neither the single-parent nor the large walk showed a clear gain. The benchmark excludes navigation and paint and does not sample memory.

To [repeat the comparison](../conformance/readme.md#compare-synchronous-page-work), build [RV8 0c8c6bb](https://github.com/softwarecorporation/rv8/commit/0c8c6bbaefa37e01337217b324dbe2b37b9d5aea) twice. Apply only the linked receiver change to its Servo pin for the second release build. The test ran on macOS 26.5.1 with Chromium 151.0.7922.34.

### Short mixed strings return faster on the M1 Pro

The [single-pass return path](https://github.com/softwarecorporation/servo/commit/aa222c50323694c2aa986fef5079ffc8da93e709) reduced the sum of 16 getter loops in all eight M1 Pro pairs. Session medians fell from 421.425 to 382.840 ms. The median paired saving was **9.18%** (38.185 ms, range 29.630 to 47.750 ms). In eight separate pairs the candidate took 378.770 ms versus 57.100 ms for Chromium 151.

| Mixed text, 131,072 reads | Before (ms) | After (ms) | Median paired saving |
| --- | ---: | ---: | ---: |
| `div.textContent`, 56 UTF-8 bytes | 33.135 | 26.610 | 19.86% |
| `Text.data`, same string | 30.320 | 23.645 | 22.32% |

The first version handled 16 through 64 UTF-8 bytes on little-endian builds. It passed ASCII directly and decoded other UTF-8 once into stack storage. The 16-pair sweep found consistent `textContent` savings for mixed text at 16 and 64 bytes, but not at 15 or 65, or for ASCII. Compare the same input across builds: byte lengths and UTF-16 lengths differ.

The wider sweep reduced the total for 32 loops in all 16 pairs (median 7.02%). The archived run also sampled renderer RSS. The paired difference in RSS growth ranged from −1.250 to +0.094 MiB, showing no clear memory saving.

Start with the **after** build from the [detached text comparison](#reading-textcontent-from-detached-elements). Apply only the single-pass return change to its Servo checkout and rebuild. Run the [short-return commands](../conformance/readme.md#compare-synchronous-page-work) with Playwright 1.62.0. The M1 Pro ran macOS 26.5.1. The runner measures page time only, excluding process startup, navigation and validation.

### Longer strings benefit most when the last character is wide

The [extended return path](https://github.com/softwarecorporation/servo/commit/abe2c412338a0649b620e8d9666d039813594cf8) skips a speculative Latin-1 conversion through 4,096 UTF-8 bytes. If the last character is an emoji, a failed Latin-1 attempt would otherwise read almost the entire string before starting again. Above 64 bytes, the new path uses at most 8 KiB of temporary storage for non-ASCII strings.

| `Text.data`, 32,768 reads of 4,096 bytes | Before (ms) | After (ms) | Median paired saving |
| --- | ---: | ---: | ---: |
| Emoji first, then `é` | 37.845 | 26.630 | 29.36% |
| Emoji last, after `é` | 101.085 | 33.475 | 66.53% |
| Only `é` | 65.155 | 30.830 | 52.52% |

The table shows the first of two M1 Pro runs. Summing the 40 timed loops per side, the median paired saving was 41.58% and then 41.72%. Across both runs, RV8 improved in all 384 non-ASCII comparisons above 64 bytes. At 64 bytes, seven of eight cases took slightly longer in both runs. The geometric mean of their eight median time ratios rose 0.86% and 0.32%, with overlapping ranges.

Chromium 151 won all 320 comparisons in a separate run against the new build. With the emoji last at 4,096 bytes, `Text.data` took 33.430 ms in RV8 and 0.700 ms in Chromium. `div.textContent` took 33.945 and 1.150 ms respectively. These timings measure detached DOM reads, not page load or peak memory.

Use the short-string candidate above as the baseline. Apply only the extended return change to Servo, rebuild and run the [`--long` commands](../conformance/readme.md#compare-synchronous-page-work). The eight pairs split evenly between running the baseline first and second.

### Tail edits can preserve earlier child nodes

Removing the last child used to discard the cached path to an earlier `childNodes` index. RV8 now keeps that prefix if the removed node was outside it. In a primed list of 2,048 children, 1,500 midpoint reads during append/remove cycles took less time in all 12 pairs. Editing an unrelated parent showed no consistent change.

| Page work (median ms) | Before | After | Chromium | Paired change (ms) |
| --- | ---: | ---: | ---: | ---: |
| Read midpoint, edit same parent | 12.510 | 1.565 | 3.200 | −10.970 |
| Read midpoint, edit other parent | 1.580 | 1.560 | 0.200 | −0.030 |
| Read first child, edit same parent | 1.565 | 1.560 | 0.200 | −0.015 |
| Iterate to midpoint 40 times, edit same parent | 10.410 | 10.030 | 3.200 | −0.385 |

Renderer RSS growth across the full suite was 152.07 MiB before, 152.34 MiB after and 32.25 MiB in Chromium. Paired changes ranged from −0.91 to +1.05 MiB, so this change showed no clear memory saving. The suite creates many detached trees. These snapshots do not isolate list storage or measure peak memory.

The M1 Pro ran macOS 26.5.1 and Playwright 1.62.0. To reproduce, build [RV8 7587510](https://github.com/softwarecorporation/rv8/commit/7587510d6fb82c249f57dc21d20107258ba01d30) with its Servo pin, then apply only the [tail-removal change](https://github.com/softwarecorporation/servo/commit/e31004a112b149bbf75c32bc135ba2bc9753bcf2) to Servo and rebuild. Use the [current child list runner](../conformance/readme.md#compare-synchronous-page-work). Paired changes are medians of differences within a round.

### Reading a short suffix with `substringData`

On a shared M1 Pro, the candidate reduced the sum of five tail loops in all 12 pairs. With a known UTF-16 length, it can walk mixed text backward to the requested unit instead of decoding the entire prefix. A read starting on a low surrogate skips just the high half of that pair. An empty read still checks the offset.

These are archived medians in milliseconds for 4,096 reads after 256 warmups per loop. Each session used a fresh process. A and B were `renderer1429` and `renderer1586`; C was Chromium 151.0.7922.34. The last two columns take the median of each round's difference and percentage change separately, **not** the difference or ratio of column medians.

| Case | A | B | C | Paired B − A (ms) | Paired change |
| --- | ---: | ---: | ---: | ---: | ---: |
| `headLow` | 0.880 | 0.900 | 0.400 | +0.010 | +1.130% |
| `midLow` | 8.995 | 7.875 | 0.400 | −1.140 | −12.567% |
| `tailLow` | 17.000 | 0.920 | 0.400 | −16.055 | −94.574% |
| `fiveTail` (five loops) | 85.520 | 4.600 | 2.050 | −80.870 | −94.593% |

The source repeats `A🚀中` 1,024 times. `midLow` reads UTF-16 offset **2,050 of 4,096**, two units past halfway, so it takes the suffix path. At offset 2, `headLow` improved in only 5/12 pairs (−0.050 to +0.070 ms). The head effect is inconclusive. `fiveTail` sums low, high, pair, cross-boundary and zero-count reads within each session before pairing. Its paired changes ranged from −94.716% to −94.226%. This synthetic mix does not estimate page speed.

Run the [benchmark](../conformance/compare_substrings.py) from the RV8 root with Playwright 1.62.0 and Chromium. Use matched release renderers differing only in Servo's `CharacterData::SubstringData` implementation. The archived binary SHA-256 prefixes are `92c404cf8f48` and `5430407b6991`; they identify the binaries, not their source provenance.

```sh
python3 conformance/compare_substrings.py ./renderer1429 ./renderer1586 > substrings.jsonl
```

The archive used `ABC BCA CAB` four times (A before B in 8/12 pairs). It sliced the ten cases at the round index without wrapping, then reversed odd rounds. The new runner uses all six engine permutations twice and rotates cases modulo ten without reversal. All engines see the same order within a round. The first two rotations repeat in rounds 11 and 12.

Each session checks 819 UTF-16 results or exceptions before timing. JSON lines record raw samples; stderr reports medians and ranges. The timer includes consuming the returned string but excludes startup, navigation and the correctness preflight.

A validation run with the same binaries and the new schedule on a busy M5 Pro also reduced `fiveTail` in 12/12 pairs (median paired change −94.516%). But `midLow` improved in only 3/12 pairs (+12.939% median, range −12.217% to +120.794%). The machines, load and schedule differed. Only the tail result held consistently across both runs.

### Midpoint edits reuse the nearer text boundary

On the M1 Pro, the median time for 2,999 one-letter edits fell from **16.985 to 9.080 ms**. The text on each side repeated `é中🚀` 512 times. RV8 finds the nearer boundary first, then searches the remaining slice for the other boundary. The mixed text and both lone-surrogate cases improved in all 18 paired rounds. Splitting and rejoining a surrogate pair still took about 36 ms.

These are median page times in milliseconds. The last column counts rounds where the candidate took less time. Each total sums seven timers before taking the median.

| Case | Before | After | Chromium 151 | Faster pairs |
| --- | ---: | ---: | ---: | ---: |
| Mixed midpoint | 16.985 | 9.080 | 1.050 | 18/18 |
| 1,365 CJK units between ASCII runs | 8.315 | 8.370 | 1.000 | 8/18 |
| Same edit with ASCII run lengths reversed | 8.315 | 8.300 | 1.000 | 7/18 |
| ASCII | 0.640 | 0.650 | 0.850 | 4/18 |
| Split and rejoin | 35.960 | 36.005 | 1.000 | 9/18 |
| Lone high surrogates | 11.600 | 6.110 | 1.100 | 18/18 |
| Lone low surrogates | 11.585 | 6.160 | 1.100 | 18/18 |
| Total | 93.605 | 75.055 | 6.900 | 18/18 |

The paired total fell by a median 18.440 ms (range 6.220 to 26.620 ms). Renderer RSS growth after one second was 4.992 vs 5.039 MiB. The paired change ranged from −0.031 to +0.234 MiB, so this run shows no clear memory saving.

To isolate the change, use the release build with `experimental-indexeddb` and the scalar edit patch above as the baseline. Apply only [the offset patch](https://github.com/softwarecorporation/servo/commit/5b5d9a2e162c6452b2902070a2ee33dd7b52feba) to that Servo checkout. Rebuild and run the [text offset comparison](../conformance/readme.md#compare-synchronous-page-work) with Playwright 1.62.0. The timers exclude navigation, setup, validation and paint.

### Splitting and rejoining a surrogate pair

In a separate M1 Pro run, keeping the layout string across a split and repair reduced that case from **35.975 to 7.875 ms**. Chromium 151 took 1.000 ms. All 18 pairs improved, with a median saving of 28.075 ms (range 22.750 to 39.590 ms). The other six cases together took 38.715 vs 38.670 ms, within run-to-run variation. Renderer RSS growth after one second was 5.047 vs 5.016 MiB, with no clear difference.

Use the midpoint candidate above as the new baseline. Apply only [the split and repair patch](https://github.com/softwarecorporation/servo/commit/4a1141bb1d088107dce47566c1187c576be024db), rebuild, and repeat the same `--text-offsets` comparison. The runner checks the complete text and both live Ranges after each case.

### Reading `textContent` from detached elements

On an M1 Pro running macOS 26.5.1, RV8 read nine trees faster in all 18 paired rounds after [delaying the join until the second nonempty child](https://github.com/softwarecorporation/servo/commit/f3e6050294b49a81429e16fa34611b85985072da). The median paired reduction was 8.98%. The candidate still took 1.87 times as long as Chromium. Renderer RSS growth increased in 17 of 18 pairs.

| Median per session | Before | After | Chromium 151 | Paired change, median [min, max] |
| --- | ---: | ---: | ---: | ---: |
| Sum of nine read loops (ms) | 196.655 | 179.535 | 95.600 | −17.740 [−26.900, −10.440] |
| Renderer RSS growth (MiB) | 15.234 | 15.664 | 13.961 | +0.422 [−0.188, +0.812] |

Use the `experimental-indexeddb` release build at [RV8 681fdfc](https://github.com/softwarecorporation/rv8/commit/681fdfcc0ca1e6c58376f967588bc6acb3847a96) as the baseline. Apply only the text join change to its Servo checkout and rebuild. Run the [text read comparison](../conformance/readme.md#compare-synchronous-page-work) with `--text-reads` and Playwright 1.62.0.

The detached `div` has one child, two ASCII children, two mixed-width children, a lone surrogate in either child, two deep branches, no children, three empty nodes or 32 text nodes. Each timed read consumes the length and a rotating code unit from the first 32 positions. The total excludes setup, validation and navigation. RSS growth includes warmup and validation. These results measure getter loops, not page loads or peak memory.

### Escaping only the suffix helps long HTML text runs

Reading `innerHTML` took **76 µs instead of 614 µs** when each child had 512 plain ASCII characters before the first escape. RV8 now writes that prefix directly. The HTML serializer handles the rest, including raw text in `script` and `style`. The improvement shrinks as the first escape moves toward the start.

| Text in each child | Before (µs/read) | After (µs/read) | Chromium 151 (µs/read) | Faster pairs |
|---|---:|---:|---:|---:|
| Escape at start | 548.34 | 548.38 | 115.63 | 5/10 |
| Escape in middle | 582.84 | 313.19 | 116.88 | 10/10 |
| Escape at end | 614.06 | 76.38 | 116.88 | 10/10 |
| No escapes | 82.25 | 73.75 | 111.88 | 10/10 |
| Frequent escapes | 234.31 | 234.69 | 570.00 | 5/10 |
| Mixed Unicode | 650.88 | 253.38 | 96.25 | 10/10 |

Each sample reads a detached `div` with 128 children 160 times. The table shows medians from ten alternating RV8 release pairs and five Chromium runs on an M1 Pro, macOS 26.5.1. Setup, final output checks and a mutation check run outside the timer. Final renderer RSS showed no clear change: the paired difference was +0.14 MiB at the median, ranging from −1.86 to +0.58 MiB.

For the [innerHTML comparison](../conformance/readme.md#compare-synchronous-page-work), build [RV8 3d1f25d](https://github.com/softwarecorporation/rv8/commit/3d1f25d1a0b92e84b380e5962ce5bb079a32b9cf) with `experimental-indexeddb`, then apply only [the prefix change](https://github.com/softwarecorporation/servo/commit/08b248a8db37eef31e0fc7fbd837b07b553ef7c6) to its Servo pin and rebuild. The runner also checks raw text, unpaired surrogates and attribute escaping.

### Reading rendered text no longer allocates a list per subtree

On a 400-row page, [collecting rendered text in tree order](https://github.com/softwarecorporation/servo/commit/04979c6609c4d686e0f616d37e844c9ba06508d3) reduced `innerText` time in every pair. The saving grew from **15% to 31%** when each row had eight nested spans instead of one. The `textContent` control did not show the same pattern.

| Median µs per iteration | Before | After | Paired time change, median [min, max] |
| --- | ---: | ---: | ---: |
| Read, one span | 121.48 | 103.15 | −15.04% [−18.79, −13.46] |
| Read, eight spans | 214.65 | 148.28 | −30.58% [−33.68, −29.59] |
| Change one letter and read, one span | 222.50 | 205.13 | −8.56% [−12.16, −4.98] |
| `textContent`, one span | 11.83 | 11.83 | −0.28% [−3.62, +2.31] |

The [rendered text comparison](../conformance/readme.md#compare-synchronous-page-work) used eight release pairs on the M1 Pro, macOS 26.5.1. Start with [RV8 0c8c6bb](https://github.com/softwarecorporation/rv8/commit/0c8c6bbaefa37e01337217b324dbe2b37b9d5aea) and apply only the linked change to its Servo pin. The edit case includes layout. A separate `offsetWidth` control after edits also improved, so the entire edit saving cannot be attributed to text collection.

All 192 timed batches matched the expected strings or widths. Both experimental builds incorrectly included a newline for two hidden `<br>` controls outside the timed workload. The separate line-break fix is covered by `rv8-rendered-br.window.html`. These timings exclude that fix and do not measure RSS or navigation.

### Large class list writes preserve token order

In a separate threshold sweep on an M1 Pro running macOS 26.5.1, the candidate beat the baseline in all 272 paired samples at or above 256 existing tokens and 128 arguments (34 cases, eight pairs each). For 12 add/remove cycles on one detached element with 4,096 initial classes and 2,048 arguments per call, median page time fell from 65.30 to 4.24 ms. The candidate uses a temporary set for membership and keeps the vector in DOM order.

The [cross-engine workload](../conformance/readme.md#compare-synchronous-page-work) uses `--token-writes` to mix new, existing, repeated and missing names in the same batch. Its page timer includes exact attribute checks after each write. Compare results within this workload, separately from the sweep. Neither measures layout or paint.

### Small class lists avoid interning long queries

On lists of six or eight classes, `classList.contains()` took **15–23% less time** for long names. All 48 paired comparisons improved across first hits, last hits and misses. The engine compares strings directly when the query exceeds seven bytes and the list has at most eight tokens. Short names already fit inline, and larger lists still compare interned names.

| Eight tokens, 100,000 calls | Before (ms) | After (ms) | Paired time change, median [min, max] |
| --- | ---: | ---: | ---: |
| First token | 16.835 | 12.850 | −23.33% [−25.13, −22.45] |
| Last token | 16.825 | 14.135 | −15.30% [−17.61, −14.67] |
| Missing token | 17.505 | 13.940 | −20.79% [−21.89, −18.29] |
| Short token (`flex`) | 13.280 | 13.180 | −0.38% [−1.73, +1.70] |
| `item()` | 17.665 | 17.705 | +0.10% [−1.65, +5.69] |

The [token comparison](../conformance/readme.md#compare-synchronous-page-work) used eight release pairs on an M1 Pro running macOS 26.5.1. Build [RV8 0c8c6bb](https://github.com/softwarecorporation/rv8/commit/0c8c6bbaefa37e01337217b324dbe2b37b9d5aea) with `experimental-indexeddb`, then apply only [the token lookup change](https://github.com/softwarecorporation/servo/commit/426e55fe92d4ad327103e305ef9835875eb559ad) to its Servo pin and rebuild. The table shows separate medians for each binary and the distribution of paired changes. Short names and `item()` showed no consistent gain. The timer excludes setup, layout and navigation. This run did not measure memory.

### Repeated query sorts skip work until key order changes

The [query sort workloads](../conformance/readme.md#compare-synchronous-page-work) time 500 calls to `URLSearchParams.sort()` on 256 pairs. RV8 remembers when a sort has already put the keys in order. Appending a pair or replacing the entire query clears that state. Deleting a key or changing only its value preserves order.

| Debug renderer, median of ten pairs | Before (ms) | After (ms) | Pairs faster |
| --- | ---: | ---: | ---: |
| `--query-sorts`, unchanged query | 435.19 | 1.79 | 10/10 |
| `--query-resorts`, 400 delete/append cycles | 446.38 | 376.71 | 10/10 |

These are **debug results**, not release or navigation timings. Each sample used a fresh renderer on an M1 Pro running macOS 26.5.1. Launch order alternated. Both builds passed all 97 `--search-params` assertions. The candidate also changed select reset behavior, which these URL-only pages never exercise. Each batch checked the full serialized URL and duplicate-key order outside the timer. Median paired change in renderer RSS growth was zero in both workloads. The snapshots do not measure peak memory.

### Ordinary hyperlink origins reuse the serialized URL

Reading `a.origin` took **41% less time** on ordinary links. The engine still resolves the link against the current base, then copies the canonical prefix up to the path. Links with user information and URLs with special origin rules such as `blob:` still use the URL library’s origin serializer.

| Median ns per checked read | Before | After | Chromium 151 | Median paired change | Pairs faster |
| --- | ---: | ---: | ---: | ---: | ---: |
| Repeated, ordinary | 348 | 202 | 381 | −41.5% | 12/12 |
| Mixed schemes, hosts and ports | 391 | 222 | 408 | −42.8% | 12/12 |
| First read per anchor | 1,712 | 1,555 | 2,193 | −6.8% | 12/12 |
| With user information | 344 | 350 | 386 | +2.1% | 2/12 |
| Blob URL | 532 | 517 | 1,034 | −0.9% | 9/12 |

The [origin comparison](../conformance/readme.md#compare-synchronous-page-work) ran 36 fresh renderer sessions on an M1 Pro with macOS 26.5.1. Build [RV8 0c8c6bb](https://github.com/softwarecorporation/rv8/commit/0c8c6bbaefa37e01337217b324dbe2b37b9d5aea) with `experimental-indexeddb`, then apply only [the origin change](https://github.com/softwarecorporation/servo/commit/267b935f36b52e4ac9073ce17f9b398ad93e9ae2) to its Servo pin and rebuild. Chromium was 151.0.7922.34. The ordinary case improved by 38–44% across pairs. The slower median for user information also appeared in both launch orders.

**Memory did not improve.** One second after the work, median renderer RSS growth from the warm baseline was 59,656 KiB before, 59,728 KiB after and 34,920 KiB in Chromium. These samples include the retained anchors. They do not measure peak memory, the whole browser or navigation speed.

### Moving all children updates live ranges once

Moving a fragment with a live range in each child took **5.78 ms instead of 28.64 ms**. Each child leaves the fragment at index zero. RV8 now resets existing range offsets on the parent once, then moves each child's endpoints to zero as it detaches. Previously each removal scanned the growing list of ranges from all earlier children.

| Page work in ms, median | Before | Candidate | Chromium 151 | Candidate faster than baseline |
| --- | ---: | ---: | ---: | ---: |
| Append, range per incoming child | 28.64 | 5.78 | 16.40 | 12/12 |
| Replace, range per incoming child | 34.62 | 11.79 | 32.50 | 12/12 |
| Replace, range per outgoing child | 34.74 | 11.87 | 33.95 | 12/12 |
| Append, ranges spanning each fragment | 55.75 | 5.61 | 11.50 | 12/12 |
| Append, no ranges, twice as many moves | 10.93 | 10.99 | 2.60 | 5/12 |
| Replace, no ranges, twice as many moves | 22.93 | 22.95 | 7.30 | 6/12 |

The [fragment comparison](../conformance/readme.md#compare-synchronous-page-work) used 216 fresh processes on an M1 Pro with macOS 26.5.1 and Chromium 151.0.7922.34. The release builds were [RV8 0c8c6bb](https://github.com/softwarecorporation/rv8/commit/0c8c6bbaefa37e01337217b324dbe2b37b9d5aea) with `experimental-indexeddb` and the same build with only the range optimization (SHA-256 prefixes `952d9b831913` and `009c83ec2b36`). The [integrated version](https://github.com/softwarecorporation/servo/commit/5f008b0dc203a1e90fb3028794e48e7216021a13) reuses an existing offset reset helper. The table reports the isolated candidate. Both launch orders favored it in every range case.

**Chromium still finished the whole workload faster.** In the first case, setup, transport, moves and checks together took 131.93 ms before, 112.16 ms after and 30.11 ms in Chromium. The candidate's median paired renderer RSS change stayed within 0.3 MiB of baseline in all six cases. These are retained snapshots, not peak memory. Chromium's process tree includes its browser and helpers.

### Idle NodeIterators can skip removal notifications

Removing and appending a sibling 8,192 times took **about 89% less time** with 1,024 idle iterators or iterators reset to the root. Removing a descendant cannot move a cursor at the root. The candidate starts tracking when traversal reaches a descendant and keeps tracking during filter callbacks. Active cursors still need removal notifications.

| Retained cursors | Before (ms) | Candidate (ms) | Median paired B/A | Candidate faster |
|---|---:|---:|---:|---:|
| None | 4.610 | 4.665 | 1.008 | 3/6 |
| Idle, before the root | 42.955 | 4.585 | 0.107 | 6/6 |
| Active, after the first child | 45.650 | 45.585 | 0.998 | 4/6 |
| Reset, after the root | 42.835 | 4.640 | 0.108 | 6/6 |

These are medians of six alternating AB/BA release pairs on an M1 Pro running macOS 26.5.1 (SHA-256 prefixes `952d9b831913` and `dcaa1468adb7`). The [comparison runner](../conformance/readme.md#compare-synchronous-page-work) uses the same page workload and adds Chromium as a reference. The table covers RV8 only. It measures steady-state edits on a detached fragment, excluding cursor creation, traversal, the reset itself and validation. It says nothing about wrapper reclamation or page load time.

### Indexed NodeList checks reuse the binding

When `index in list` succeeds, RV8 now reuses the native binding it already found to read the property's flags. Successful lookups took **12.2% less time** across matched pairs. Misses took **2.3% longer**. Chromium still led in every case below.

| Median page time in ms | Before | After | Chromium 151 | After faster than before |
| --- | ---: | ---: | ---: | ---: |
| Present index | 43.02 | 37.90 | 17.60 | 12/12 |
| Missing index | 57.25 | 58.56 | 38.85 | 2/12 |
| Check then read | 94.49 | 88.94 | 35.80 | 12/12 |
| `Array.prototype.indexOf.call` | 103.77 | 94.95 | 39.60 | 12/12 |
| Manual search | 48.99 | 48.85 | 18.20 | 5/12 |

The [NodeList comparison](../conformance/readme.md#compare-synchronous-page-work) used [RV8 0c8c6bb](https://github.com/softwarecorporation/rv8/commit/0c8c6bbaefa37e01337217b324dbe2b37b9d5aea) with `experimental-indexeddb`, the same release build with only [the indexed binding change](https://github.com/softwarecorporation/servo/commit/e474a4ee048dc156b9f5809f2bfe6d5c40edc66b), and Chromium 151.0.7922.34 on an M1 Pro running macOS 26.5.1. Each batch ran 1,048,576 queries or 32,768 searches ending at index 31. The two search loops did the same number of element visits. The manual loop skipped presence checks and showed no consistent change. This run did not measure memory.

### Textarea parsing skips repeated length checks

As the parser decoded each character reference, validation counted UTF-16 units in the growing editor buffer. Only user edits can fail the length constraints. Checking whether the buffer is empty suffices for a required field during parsing.

| Median page time in ms | Before | After | Chromium 151 | After faster than before |
| --- | ---: | ---: | ---: | ---: |
| 16 fragments, one textarea each | 1,692.49 | 113.11 | 3.05 | 12/12 |
| Same input split across 16 textareas per fragment | 149.14 | 43.10 | 3.30 | 12/12 |
| 128 fragments, one div each | 137.10 | 136.11 | 22.70 | 7/12 |

The [entity parsing workloads](../conformance/readme.md#compare-synchronous-page-work) decode 2,048 character references per fragment. Splitting the text shortens the prefixes the old validator scanned. The div control has no editor and showed no consistent gain. **Chromium still parsed one long textarea about 37 times faster** than the candidate. The paired change in retained renderer RSS crossed zero in each case. We did not measure peak memory.

These are isolated release builds of [RV8 0c8c6bb](https://github.com/softwarecorporation/rv8/commit/0c8c6bbaefa37e01337217b324dbe2b37b9d5aea) with `experimental-indexeddb`, before and after [the validation change](https://github.com/softwarecorporation/servo/commit/13d60fe433960a8d8cdf80fa4cceae110016f092). The binary SHA-256 prefixes were `952d9b831913` and `b0bb44162a42`. An M1 Pro on macOS 26.5.1 ran 12 fresh pairs in balanced order and Chromium 151.0.7922.34 headless shell. Page time covers only `innerHTML` assignments. Including setup, transport and checks, the single-textarea batch took 1,695.02 ms before, 115.54 ms after and 5.14 ms in Chromium.

### Synchronous transfers reuse V8's resizable backing store

Transferring the same 1 MiB resizable buffer 32 times in one request took **0.56 ms instead of 5.85 ms**. The renderer's physical footprint grew about **2 MiB less** during the request. All six pairs improved on both measures. V8 keeps the resize limit with the storage and the view flags with the object graph. Worker transfers and stored copies still use their existing formats.

| 32 operations | Before (ms) | After (ms) | Paired time change, median [min, max] (ms) | Paired change in footprint growth (MiB) |
|---|---:|---:|---:|---:|
| Transfer a resizable buffer | 5.853 | 0.562 | −5.231 [−26.695, −3.635] | −2.031 |
| Transfer a fixed buffer | 0.481 | 0.538 | −0.023 [−0.560, +0.133] | 0.000 |
| Copy a resizable buffer | 4.598 | 4.685 | +0.097 [−0.122, +11.440] | 0.000 |

The copy control took longer in five pairs. Its median difference was +4.49 ms with the baseline first and +0.07 ms with the candidate first. The transfer improvement held in both orders. Memory covers the entire renderer process, measured before and after each request. Its lifetime peak, which includes startup, fell by 2.01 MiB at the median for resizable transfers.

The [transfer comparison](../conformance/readme.md#compare-synchronous-page-work) times a single host request, including checks for detachment and aliasing. It checks every byte afterward. The table uses six alternating release pairs per case on an M1 Pro running macOS 26.5.1. Build [RV8 b79e707](https://github.com/softwarecorporation/rv8/commit/b79e70742819a267b6d340223b72731b1d96cb68) with `experimental-indexeddb` and rebuild with only [the native transfer change](https://github.com/softwarecorporation/servo/commit/164bc050cf9ceb2cee77174078326a1ab5f45906) applied to its Servo pin. The runner also checks Chromium, Firefox and WebKit. Their host requests include different automation overhead, so these numbers compare RV8 builds only.

### Deep event dispatch skips repeated walks to the root

At a depth of 1,024 elements, a bubbling event with one window listener took **257 µs instead of 1,676 µs** in light DOM. RV8 can advance to an ordinary parent without looking up the root again. Reading the full path repeatedly still costs more than dispatch itself. A closed shadow root exposes only five path entries to the window listener.

| Median µs per dispatch | Before | After | Chromium 151 | WebKit 26.5 | Firefox 153 |
|---|---:|---:|---:|---:|---:|
| 64 elements, light DOM, no path reads | 9.78 | 3.95 | 1.01 | 2.08 | 3.17 |
| 1,024 elements, light DOM, no path reads | 1,676.43 | 257.48 | 11.13 | 31.25 | 35.16 |
| 1,024 elements, light DOM, 16 reads | 6,877.97 | 5,378.91 | 107.03 | 246.09 | 642.58 |
| 1,024 elements, open shadow root, 16 reads | 6,882.62 | 5,432.31 | 111.91 | 238.28 | 650.39 |
| 1,024 elements, closed shadow root, 16 reads | 1,695.98 | 305.80 | 16.99 | 46.88 | 56.64 |

The [event comparison](../conformance/readme.md#compare-synchronous-page-work) ran six rounds on an M1 Pro with macOS 26.5.1. Each engine dispatched 92,160 timed events and read `composedPath()` 221,184 times. Both launch orders favored the change in all twelve cases, across all 72 RV8 pairs. All three reference engines had lower medians in every case. The change in final renderer RSS ranged from −0.31 to +0.27 MiB, with a median of +0.11 MiB. This run shows no consistent memory saving.

Build [RV8 3d1f25d](https://github.com/softwarecorporation/rv8/commit/3d1f25d1a0b92e84b380e5962ce5bb079a32b9cf) with `experimental-indexeddb`, then rebuild with only [the event path change](https://github.com/softwarecorporation/servo/commit/1537577a38411eb40baeb1c01b8111feabac29df) applied to its Servo pin. Renderer SHA-256 prefixes were `6b6a45960254` and `b662402f8d8e`. These timings exclude setup and transport. Both builds passed 721 assertions and failed the same five across 91 event and shadow DOM WPT pages.

### Repeated path reads benefit when the listener sees the whole tree

In a separate run against the **same baseline**, building the visible prefix of `composedPath()` in reverse and reversing it once reduced the paired median time by 12–27% across the four light DOM and open shadow cases with 16 reads. Those cases improved in all 24 pairs. The window listener sees only five entries through a closed shadow root, so it has little prefix work to save.

| Median µs per dispatch, 16 reads | Before | Prefix change only | Chromium 151 | WebKit 26.5 | Firefox 153 |
|---|---:|---:|---:|---:|---:|
| 64 elements, light DOM | 60.37 | 54.59 | 9.38 | 15.63 | 40.04 |
| 64 elements, open shadow root | 61.19 | 52.99 | 8.69 | 16.60 | 41.02 |
| 1,024 elements, light DOM | 6,825.94 | 5,082.13 | 106.64 | 246.09 | 646.48 |
| 1,024 elements, open shadow root | 6,874.10 | 5,029.22 | 107.23 | 238.28 | 638.67 |
| 1,024 elements, closed shadow root | 1,706.56 | 1,704.32 | 17.58 | 42.97 | 56.64 |

Repeat the six-round comparison above with only [the prefix change](https://github.com/softwarecorporation/servo/commit/30432bf961d47da9f0d1f331a9811b105239ae2e) on the original Servo pin. The candidate hash starts with `ff0680ab1389`. Final renderer RSS differed by −0.16 to +0.34 MiB, with a median difference of zero. The 1,024-element open shadow control with **no reads** took 1.8% longer at the paired median, slower in five of six pairs. The two experiments isolate different work. Their savings cannot be added.

### Large collections spend less time checking duplicate names

`Reflect.ownKeys` on 3,000 children with unique IDs fell from **34.84 to 5.77 ms per call**. RV8 previously searched every string already collected for each new name. It now compares interned names, using an ordered set after the first eight distinct names. An unnamed collection still pays the cost of returning all its numeric indices.

| Median µs per call on M1 Pro | Before | After |
|---|---:|---:|
| 8 unique IDs | 3.61 | 3.38 |
| 8 unnamed children | 1.30 | 1.34 |
| 3,000 unique IDs | 34,840 | 5,770 |
| 3,000 mixed HTML and SVG children | 68,035 | 10,120 |
| 3,000 unnamed children | 690 | 697 |

The two named workloads improved in all 80 alternating pairs at 200, 750, 1,500 and 3,000 children. The eight-child unnamed control was 2.5% slower at the paired median. The macOS 26.5.1 run used ten pairs per case, with equal repetitions per side selected after warmup. It did not measure memory. Build [RV8 b79e707](https://github.com/softwarecorporation/rv8/commit/b79e70742819a267b6d340223b72731b1d96cb68) with `experimental-indexeddb` and rebuild with only [the ordered name change](https://github.com/softwarecorporation/servo/commit/1ab2bd2ec470fb83ff21ed0e0dec6d436f612332) applied to its Servo pin. Both isolated builds predate the separate correction for prototype-hidden names.

Use the [collection workloads](../conformance/readme.md#compare-synchronous-page-work) for fixed-size batches. Each run checks total counts and the final key order. `--baseline` alternates two RV8 binaries; `--engines` rotates the reference browsers and RV8.

```sh
for case in small unique mixed plain; do
    python3 conformance/compare.py "$renderer" "--collection-keys-$case" --baseline "$before"
    python3 conformance/compare.py "$renderer" "--collection-keys-$case" --engines chromium firefox webkit
done
```

In a separate five-round run on a busy M5 Pro, the 16-call unique-ID batch took 164.67 ms in the candidate, 7.60 ms in Chromium 151, 41 ms in Firefox 153 and 7 ms in WebKit 26.5. Median RSS growth was 7.47, 2.64 and 4.02 MiB respectively for RV8, Chromium and Firefox. The harness cannot attribute WebKit RSS on macOS. These measurements include different process trees and concurrent build load. They show a remaining timing gap, not a memory ranking or an estimate of the patch's saving.

### Media queries without listeners

When 10,000 media queries changed together, skipping unused events cut the final renderer footprint by **46.2 MiB** at the paired median. The host saw a faster resize in only one of six pairs. This is a memory and callback-delivery improvement, not a measured page speedup.

| Workload | Metric | Before | After | Paired change, median [min, max] |
|---|---|---:|---:|---:|
| Crossing | Dispatch gap (ms) | 12.775 | 0.030 | −12.745 [−13.385, −12.445] |
| Crossing | Host (ms) | 19.754 | 23.705 | +2.914 [−12.638, +10.311] |
| Crossing | Footprint (MiB) | 123.526 | 86.518 | −37.126 [−37.360, −36.712] |
| Crossing | Final footprint (MiB) | 132.761 | 86.604 | −46.235 [−46.595, −45.735] |
| Unchanged | Dispatch gap (ms) | 0.020 | 0.020 | −0.005 [−0.025, 0.000] |
| Unchanged | Host (ms) | 24.334 | 22.991 | −0.309 [−6.204, +1.058] |
| Unchanged | Footprint (MiB) | 86.686 | 86.397 | −0.305 [−0.430, +0.148] |

The [listener comparison](../conformance/readme.md#compare-media-query-listener-delivery) used [RV8 b79e707](https://github.com/softwarecorporation/rv8/commit/b79e70742819a267b6d340223b72731b1d96cb68) and the same release build with only [the per-list listener check](https://github.com/softwarecorporation/servo/commit/25d80c147fed7c15a7fd0163cb646facb5b2f840) on an Apple M1 Pro running macOS 26.5.1. Each process contributed the median of six measured resizes after two warmups, or its last sample for final footprint. Before and after are medians across six processes per mode.

The dispatch gap runs from the end of the first change handler to entry into the last. It excludes earlier query evaluation. Host time includes scheduling and 2 ms polling sleeps. Neither timer measures paint. A separate run sampled macOS `ri_phys_footprint` after each verification. These are absolute snapshots, not peak memory or RSS growth.

### Reading text across 4,096 spans

On an M1 Pro running macOS 26.5.1, a direct text walk with a shortcut for collapsed ranges took less time than [the baseline](https://github.com/softwarecorporation/rv8/commit/3d1f25d1a0b92e84b380e5962ce5bb079a32b9cf) in 64 of 66 paired samples. Each round started three fresh processes. The six rounds covered all six orders. These medians describe the isolated change, not the integrated renderer.

| Checked `Range.toString()` call (µs) | RV8 baseline | Direct walk | WebKit 26.5 |
| --- | ---: | ---: | ---: |
| `all`: whole container | 188.385 | 99.319 | 104.911 |
| `cross`: split both endpoint surrogate pairs | 179.974 | 75.179 | 75.893 |
| `middle`: two spans at child 2,048 | 27.217 | 12.049 | 23.763 |
| `empty`: collapsed at child 2,048 | 27.021 | 0.098 | 23.763 |
| `same`: one emoji in one text node | 0.155 | 0.145 | 0.075 |

The fixture checks 22 boundaries and times 11 cases. Compare µs/call: each batch doubles until at least 30 ms have elapsed. The timer includes exact string comparisons and UTF-16 length counts. A separate five-round check on a busy M5 Pro measured 204 µs for the whole container in the candidate, 103 in Chromium 151, 154 in WebKit 26.5 and 188 in Firefox 153. Median RSS growth was 11.03, 5.73 and 31.62 MiB in RV8, Chromium and Firefox respectively. WebKit RSS was unavailable. Variable call counts, process boundaries and build load preclude a memory ranking.

Set `renderer` and `before` to matching release builds. The standard runner uses ten alternating pairs, then five rounds for the reference browsers in a separate run. It reports timings without enforcing the original acceptance rule (at least 15% lower `empty` median with no sample overlap, no other median over 10% slower).

```sh
python3 conformance/compare.py "$renderer" --range-strings --baseline "$before"
python3 conformance/compare.py "$renderer" --range-strings --engines webkit chromium firefox
```

### Node comparisons that can stop early

On an M1 Pro running macOS 26.5.1, two isolated release changes saved time in all 12 alternating pairs on the cases they target. Neither showed a consistent memory saving. These are synchronous DOM operations, not navigation times.

| Checked operation | Before | After | What the engine skips |
| --- | ---: | ---: | --- |
| `contains`, 10,000 misses on a leaf | 7.05 ms | 1.23 ms | Walking 512 ancestors when the receiver has no children |
| `contains`, 10,000 disconnected-tree misses | 6.99 ms | 1.25 ms | Walking from a detached descendant to a connected receiver |
| `isEqualNode`, 50,000 self comparisons on a tree | 210.27 ms | 6.48 ms | Reading the same 16 cards twice |
| `isEqualNode`, 500,000 self comparisons on a leaf | 128.52 ms | 61.65 ms | Matching eight attributes to themselves |

Containment rows use median page time. All six cases together, including four controls and the host round trips, took 32.26 → 20.34 ms (paired savings 10.53–15.52 ms). Distant hits and misses in the same tree still require a walk. Equality rows use median host time. The tree self comparison took 4.109–4.215 → 0.124–0.129 µs per call on the page. Comparing distinct equal trees still took about 3.5 µs per call.

The four-engine check below used the same call counts and results in five rounds on a busy M5 Pro. The RV8 candidates were separate builds. The page timer excludes tree construction. RSS covers the process tree between warmup and completion; WebKit process accounting was unavailable. Build contention, different process models and timer resolution rule out a browser ranking.

| Median page time / RSS change | RV8 | Chromium 151 | WebKit 26.5 | Firefox 153 |
| --- | ---: | ---: | ---: | ---: |
| Six containment cases | 56.53 ms / 0.00 MiB | 25.10 ms / 0.98 MiB | 19 ms / n/a | 48 ms / 0.56 MiB |
| Five equality cases | 259.02 ms / 8.06 MiB | 299.90 ms / 4.91 MiB | 65 ms / n/a | 130 ms / 1.78 MiB |

For a fresh comparison, set `before` and `renderer` to matching release builds. Use the same revisions for both modes to measure their combined effect. The standard runner runs ten pairs by default, separately from the reference browsers.

```sh
for workload in node-contains node-equality; do
    python3 conformance/compare.py "$renderer" --"$workload" --baseline "$before"
    python3 conformance/compare.py "$renderer" --"$workload" --engines chromium webkit firefox
done
```

### Slot-free inserts in manual shadow trees

On an M1 Pro running macOS 26.5.1, median time for 8,192 nested card inserts fell from **12.14 to 4.06 ms** across 12 alternating release pairs. The candidate took less time in every pair (median candidate/baseline 0.336, range 0.321–0.341). Named inserts, removals, direct host changes, reassignment and unrelated attribute edits each went both ways across pairs.

Inserting a subtree without slots leaves the outer host’s children and slot order unchanged, so manual roots can skip redistribution. The fixture checks nested slots, assignment identity, fallback and `slotchange` separately. The page timer sums 256 batches of 32 reused cards per mode after warmup. It excludes setup, event delivery and paint. These results apply to synchronous DOM work on these builds.

```sh
python3 conformance/compare_shadow_distribution.py "$before" "$renderer" --check
python3 conformance/compare_shadow_distribution.py "$before" "$renderer" > shadow.jsonl
```

### Tiny encoding buffers no longer copy the unused suffix

When a fixed destination holds five bytes, `TextEncoder.encodeInto` can consume at most five UTF-16 units. The native V8 path now bounds the input copy by the byte capacity. Objects that can run code during conversion and resizable buffers still take the general path.

On an M1 Pro running macOS 26.5.1, 140 calls with a 262,144-unit unused suffix took **94.43 → 0.325 ms** on the page (ranges 91.27–105.19 and 0.27–0.50 ms). Host time including construction and checks fell from 105.73 to 0.66 ms. The optimized renderer used 5.25 MiB less physical memory immediately after the batch (median paired difference, 4.84–5.73 MiB less). All ten alternating release pairs agreed on direction. Short strings, full writes and near-fit views showed no consistent speedup.

The comparison used isolated release binaries, SHA-256 prefixes `d90a131d1b8c` and `94b6061f9b9e`. Each call checked the exact read count, output bytes and untouched parts of the array. Each batch wrote 310 bytes. These timings measure conversion and validation, not page load.

The same workload ran for five rounds on a busy M5 Pro. Times are medians with ranges. RSS is the change from warmup to the end of the batch, not peak or private memory. The runner counts a standalone RV8 renderer and whole headless reference browsers, which can double-count shared pages. It could not attribute WebKit RSS. Firefox's page timer could not resolve most batches, and host automation costs differ.

| Engine | Page, ms | Host, ms | RSS change, MiB |
| --- | ---: | ---: | ---: |
| RV8 candidate | 0.48 [0.45, 1.49] | 2.68 [2.05, 4.09] | 0.20 [0.17, 0.30] |
| Chromium 151 | 22.70 [20.20, 25.10] | 29.95 [27.07, 34.30] | 2.19 [2.16, 2.25] |
| WebKit 26.5 | 79 [78, 81] | 93.51 [91.68, 97.37] | n/a |
| Firefox 153 | Below resolution [0, 1] | 10.76 [3.66, 77.34] | 0.36 [0.06, 2.77] |

Run the prefix test and the near-fit control with two release builds. The standard runner reports RSS rather than the separate macOS physical footprint measurement above.

```sh
python3 conformance/compare.py "$renderer" --encoding-prefix --baseline "$before"
python3 conformance/compare.py "$renderer" --encoding-prefix --engines chromium webkit firefox
python3 conformance/compare.py "$renderer" --encoding --baseline "$before"
```

### Reading only the ends of a rectangle list saves work

[RV8 4cdac9b](https://github.com/softwarecorporation/rv8/commit/4cdac9b873e2517a0aa97d608367ec4603774faa) snapshots every coordinate, but creates a JavaScript `DOMRect` only when the page asks for that index. Compared with [49d93dc](https://github.com/softwarecorporation/rv8/commit/49d93dc458884678f81d0be1029d844bcfda631a), reading only the first and last entries took less time in all ten release pairs on an M1 Pro. Median paired RSS growth fell by 5.17 MiB (4.86–5.30 MiB less). Reading **every** entry took longer on the page in eight pairs. Full-read host times went both ways.

Each pair alternated which release ran first. Each sample used a fresh, warmed renderer. Values are medians [min, max] in milliseconds. The eight-core Mac had a one-minute load average of 8.0–10.9. These are release comparisons, so they include other engine changes between the two pins.

| Workload | Earlier page | Later page | Earlier host | Later host |
| --- | ---: | ---: | ---: | ---: |
| Rectangle endpoints | 6.01 [5.64, 7.37] | 0.48 [0.41, 0.70] | 29.35 [27.74, 39.54] | 22.98 [22.82, 29.52] |
| All rectangles | 12.97 [11.81, 14.97] | 13.91 [12.75, 17.05] | 36.59 [35.28, 41.22] | 36.12 [35.16, 43.44] |
| Form validation | 10.51 [10.03, 10.84] | 8.22 [7.93, 8.98] | 13.66 [13.15, 14.11] | 11.51 [11.07, 12.58] |

Both rectangle modes alternate four `Element` and `Range` lists of 4,096 lines. Host time includes setup and checking a saved list after hiding the source. The form runs 256 valid and 256 invalid checks on 128 required inputs, verifies all 512 invalid events in order, then repairs the form. Neither full reads nor validation showed a consistent change in RSS growth.

On a busy M5 Pro, five rotating rounds gave these median page times and RSS changes. RV8 measures one renderer. Chromium and Firefox include their process trees, which may count shared pages twice. WebKit's XPC processes prevent equivalent RSS accounting. Sub-millisecond timers and different host paths limit comparisons. For example, the endpoint workload took 31.99 ms from the RV8 host versus 15.15 ms from Chromium's despite RV8's shorter page time.

| Page ms / RSS growth MiB | RV8 4cdac9b | Chromium 151 | WebKit 26.5 | Firefox 153 |
| --- | ---: | ---: | ---: | ---: |
| Rectangle endpoints | 0.63 / 13.33 | 1.20 / 7.66 | 1 / n/a | 2 / 7.12 |
| All rectangles | 21.32 / 22.28 | 3.50 / 9.45 | 2 / n/a | 5 / 7.84 |
| Form validation | 11.92 / 4.77 | 1.20 / 2.75 | 2 / n/a | 3 / 0.52 |

Build both pins with the release flags above and set `before` and `renderer` to their respective binaries. Run the later harness for both.

```sh
for workload in rect-lists rect-all form-checks; do
    python3 conformance/compare.py "$renderer" "--$workload" --baseline "$before"
    python3 conformance/compare.py "$renderer" "--$workload" --engines chromium webkit firefox
done
```

### Repeated selection reads improved more than form validation

[RV8 22848f6](https://github.com/softwarecorporation/rv8/commit/22848f68bc3dd8139cc80e865884f591b6923227) reuses the first selected index until the selection or tree changes. In a detached list of 1,024 options, 4,096 reads of the last selection fell from 30.36 to 0.33 ms. Reading an empty selection fell from 30.00 to 0.34 ms. Reading the first option already stopped at the first match and stayed at 0.33 ms. Alternating selection changes with reads still cost 5.40 ms, down from 33.73 ms.

Both workloads finished faster on the page and from the host in all ten alternating pairs against [4cdac9b](https://github.com/softwarecorporation/rv8/commit/4cdac9b873e2517a0aa97d608367ec4603774faa). Each sample used a fresh, warmed release renderer on an eight-core M1 Pro (one-minute load 3.94–4.94). Times are median [min, max] in milliseconds. These builds differ in several places, including how validation walks ancestors and reads unconstrained text.

| Workload | Earlier page | Later page | Earlier host | Later host |
| --- | ---: | ---: | ---: | ---: |
| Selection changes and reads | 94.20 [91.98, 98.78] | 6.43 [6.20, 10.07] | 97.38 [94.93, 102.09] | 9.63 [9.26, 14.99] |
| Form validation | 8.28 [8.21, 10.35] | 4.10 [3.90, 4.45] | 11.66 [11.33, 14.89] | 6.89 [6.50, 7.64] |

The selection test checks 16,384 timed reads plus live list identity and ordering after moves. The form test checks 512 calls on 128 nested inputs and verifies all 512 invalid events. Host time includes setup and final checks. Memory barely changed: median paired RSS growth fell by 0.086 MiB for selection and **rose by 0.055 MiB** for validation.

In five rotating rounds on a busy M5 Pro, RV8 led on this selection workload and trailed all three other engines on form validation. The page times exclude startup, navigation and paint. RSS is growth after warmup for the renderer or reference browser process tree. Shared pages can count twice, and WebKit's XPC processes are outside that tree.

| Median page ms / RSS growth MiB | RV8 22848f6 | Chromium 151 | WebKit 26.5 | Firefox 153 |
| --- | ---: | ---: | ---: | ---: |
| Selection changes and reads | 9.53 / 4.33 | 70.10 / 3.55 | 79 / n/a | 41 / 2.88 |
| Form validation | 6.88 / 4.75 | 1.30 / 2.73 | 2 / n/a | 3 / 1.97 |

Use the later checkout's runner with both release binaries:

```sh
for workload in selected-index form-checks; do
    python3 conformance/compare.py "$renderer" "--$workload" --baseline "$before"
    python3 conformance/compare.py "$renderer" "--$workload" --engines chromium webkit firefox
done
```

### Walking adjacent table cells takes less time on both Macs

Reading `cellIndex` in order used to recount preceding cells. The [Servo change](https://github.com/softwarecorporation/servo/commit/e3839a07603ad411b07fd92f5d6a1b79d1cfbc35) reuses the last position in the row’s live collection. In ten alternating release pairs on each Mac, [RV8 03b7fef](https://github.com/softwarecorporation/rv8/commit/03b7fefc4cf5880f849c9579ec47d88ed91e083d) finished every timed walk faster than [13ce5f6](https://github.com/softwarecorporation/rv8/commit/13ce5f617ed1064a69a5759917a6d7575488e85c). The releases also differ in other bindings. RSS growth overlapped on both machines.

| Mac | Earlier page ms [min, max] | Later page ms [min, max] | Host median ms | Median RSS growth MiB |
| --- | ---: | ---: | ---: | ---: |
| M1 Pro | 29.96 [29.35, 30.42] | 3.07 [2.95, 3.23] | 32.20 → 5.24 | 9.48 → 9.44 |
| M5 Pro, concurrent builds | 46.89 [42.21, 110.64] | 2.70 [1.99, 4.31] | 49.46 → 5.60 | 9.52 → 4.54 |

Each page checks 16,384 positions in a detached row of 1,024 alternating `th` and `td` cells. Host time also includes setup and checks after reordering, changing `colSpan`, inserting a non-cell, moving between rows and removing a cell. This measures indexed reads, not table layout or paint.

In five rotating M5 Pro rounds, median page times were 2.88 ms [2.58, 3.00] for RV8, 24.50 [22.70, 27.00] for Chromium 151, 17 [14, 19] for WebKit 26.5 and 15 [15, 21] for Firefox 153. Median RSS growth was 4.53 MiB for the RV8 renderer, 5.41 MiB for Chromium’s process tree and 1.66 MiB for Firefox’s. Process trees can count shared pages twice. WebKit’s XPC processes were outside the measured tree.

Use the [runner with the cell workload](https://github.com/softwarecorporation/rv8/commit/141b51735f0f46054451e0438001522dbdb1bce6) or newer with the two binaries above:

```sh
python3 conformance/compare.py "$renderer" --cell-index --baseline "$before"
python3 conformance/compare.py "$renderer" --cell-index --engines chromium webkit firefox
```

### Reading adjacent option indexes takes less time on both Macs

The [Servo change](https://github.com/softwarecorporation/servo/commit/85f107b93162bc35e3da09d25ff1ceff0ee58b2c) reuses the last position in an unchanged select instead of counting from the start for each `option.index` read. [RV8 6e99b75](https://github.com/softwarecorporation/rv8/commit/6e99b7551940539f9ee9cfe89d87aee39ee68399) beat [303f079](https://github.com/softwarecorporation/rv8/commit/303f07938935c408231b046e052d0c77cfe8ac99) in all ten alternating release pairs on each Mac. The releases also include other changes. RSS growth was similar, and the later renderer had slightly higher median loaded RSS on both machines.

| Mac | Earlier page ms [min, max] | Later page ms [min, max] | Host median ms | Median RSS growth MiB |
| --- | ---: | ---: | ---: | ---: |
| M1 Pro | 21.91 [21.54, 22.94] | 2.82 [2.64, 3.08] | 29.54 → 10.66 | 4.26 → 4.22 |
| M5 Pro, concurrent builds | 35.78 [26.77, 122.81] | 4.07 [2.92, 8.74] | 44.91 → 13.61 | 4.23 → 4.19 |

Each page checks 16,384 positions in eight forward and reverse walks over 1,024 options. The detached select alternates groups of 16 direct children and 16 options inside an `optgroup`. Host time includes setup and 12 checks covering repeated reads, reordering, moves between selects and removal. The test does not open or paint a menu.

In five rotating M5 Pro rounds, median page times were 3.29 ms [2.80, 4.77] for RV8, 25.90 [25.40, 33.80] for Chromium 151, 15 [12, 18] for WebKit 26.5 and 3 [2, 4] for Firefox 153. RV8 and Firefox overlapped. Median RSS growth was 4.20 MiB for the RV8 renderer, 5.92 MiB for Chromium’s process tree and 1.58 MiB for Firefox’s. The process trees can count shared pages twice. WebKit’s XPC processes were outside the measured tree.

Use the [runner with the option workload](https://github.com/softwarecorporation/rv8/commit/5eb779924bec6ddb978c31a56bb1c862ea3673b3) or newer with the two release binaries above:

```sh
python3 conformance/compare.py "$renderer" --option-index --baseline "$before"
python3 conformance/compare.py "$renderer" --option-index --engines chromium webkit firefox
```

### Sibling order and live Range updates take less time on both Macs

[RV8 dcc4e78](https://github.com/softwarecorporation/rv8/commit/dcc4e786b6c6c3e49f174e95096a1487d4e64137) beat [e413d69](https://github.com/softwarecorporation/rv8/commit/e413d6911c63539cb01462843fd8f982f2f1bbf0) in all ten alternating release pairs per workload on each Mac. The [order check](https://github.com/softwarecorporation/servo/commit/2a4a6ad72a7f4bb1072f979883808ecf448516ac) walks nearby links and assigns groups only after a long walk. Later comparisons across groups can skip the walk. On removal, the [Range update](https://github.com/softwarecorporation/servo/commit/055cb56eb5a23c3c3e0be1b0b1ca5e90626bdb32) finds the child index from the nearer end. The revisions also differ in other code.

| Mac and workload | Earlier page ms [min, max] | Later page ms [min, max] | Host median ms | Loaded renderer RSS MiB |
| --- | ---: | ---: | ---: | ---: |
| M1 Pro, nearby | 347.19 [341.18, 360.12] | 16.30 [15.65, 23.88] | 354.00 → 23.30 | 83.52 → 83.48 |
| M1 Pro, distant | 348.63 [342.31, 370.89] | 15.50 [14.60, 21.25] | 355.72 → 22.38 | 83.43 → 83.53 |
| M1 Pro, removals | 235.54 [229.88, 239.00] | 8.31 [7.55, 9.10] | 271.31 → 44.08 | 90.80 → 90.66 |
| M5 Pro, nearby | 268.03 [235.55, 375.50] | 10.77 [8.47, 18.42] | 273.99 → 16.60 | 84.22 → 84.17 |
| M5 Pro, distant | 403.26 [312.88, 521.61] | 20.36 [10.99, 29.40] | 411.68 → 28.14 | 84.41 → 84.22 |
| M5 Pro, removals | 332.78 [280.56, 374.20] | 9.58 [6.05, 12.38] | 367.57 → 43.53 | 91.02 → 90.77 |

The two comparison workloads check 65,536 results on a detached tree. The third checks a live Range after each of 16,384 removals. Loaded RSS ranges overlap on both Macs. The M5 Pro ran concurrent builds.

In five rotating M5 Pro rounds, Firefox finished both comparison workloads faster than RV8. WebKit also finished the nearby comparisons faster. RV8 finished the removal workload fastest. These page times exclude launch, navigation and paint.

| Page ms, median [min, max] | RV8 | Chromium 151 | Firefox 153 | WebKit 26.5 |
| --- | ---: | ---: | ---: | ---: |
| Nearby | 9.26 [8.57, 9.89] | 98.60 [91.70, 115.30] | 4 [3, 5] | 2 [1, 2] |
| Distant | 11.19 [10.28, 18.53] | 248.90 [189.70, 256.60] | 4 [4, 5] | 213 [175, 247] |
| Removals | 8.08 [6.56, 10.80] | 489.90 [441.80, 512.80] | 6,791 [6,178, 8,084] | 694 [551, 804] |

Median RSS growth for nearby comparisons, distant comparisons and removals was 11.23, 11.20 and 18.08 MiB for the RV8 renderer. Chromium’s process tree grew by 5.81, 5.81 and 10.02 MiB. Firefox’s grew by 1.34, 1.50 and 17.64 MiB. Summed process trees can count shared pages twice. WebKit’s XPC processes were outside the measured tree. These snapshots cannot establish a whole-browser memory advantage.

In a separate M5 Pro inbox task, the renderer built 2,000 rows, replaced 80 and sorted 600 selected rows. The host checked the preview after two animation frames, clicked the third entry and verified that the page chose `Alert #9`. Across ten alternating pairs, the time from setup through click verification fell from 147.09 ms [128.72, 199.43] to 79.46 ms [76.39, 86.30]. The sort alone fell from 72.50 to 2.22 ms for the same 4,766 comparisons. Sorting by stored index instead left the total time nearly unchanged at 76.76 and 78.93 ms. Loaded renderer RSS was 105.58 and 105.16 MiB. This synthetic task excludes launch and navigation.

Use the [sibling workloads](../conformance/readme.md) in [07fa020](https://github.com/softwarecorporation/rv8/commit/07fa020e94c3fac06a0fbd20d015340169c70b5a) or newer with the two release binaries above:

```sh
for workload in order-cluster order-distant order-edges; do
    python3 conformance/compare.py "$renderer" "--$workload" --baseline "$before"
    python3 conformance/compare.py "$renderer" "--$workload" --engines chromium firefox webkit
done
```

Run the [inbox task](../conformance/compare_order_flow.py) with the same binaries:

```sh
python3 conformance/compare_order_flow.py "$renderer" --baseline "$before" --runs 10
```

### Table edits and small Range copies improved, but retaining copies still costs more

On an M5 Pro, [RV8 e2e9fa4](https://github.com/softwarecorporation/rv8/commit/e2e9fa4af18b36feacb88ba0c4bba35d02aabf82) edited a detached table faster than [e1069f2](https://github.com/softwarecorporation/rv8/commit/e1069f2829aa2731e03ae0d02d571ea487fdb055) in all ten alternating release pairs. The [row lookup](https://github.com/softwarecorporation/servo/commit/f4b7a1282bc2fa54ba691153652a1082292fd14c) avoids counting the entire table for each write. The [Range change](https://github.com/softwarecorporation/servo/commit/928d924b4c5dc59d8bcc6cefee5fd1d15a143efe) limits the snapshot to the selected siblings. The builds differ in other code too. Other jobs ran on the Mac during these measurements.

| Workload, median [min, max] | Before | After |
| --- | ---: | ---: |
| Table edits, page ms | 263.18 [253.43, 354.19] | 5.76 [5.30, 6.21] |
| Table edits including setup and both order checks, host ms | 277.46 [267.66, 371.99] | 18.06 [17.12, 30.42] |
| Copy two middle children among 2,048, µs per call | 12,528.13 [11,831.25, 18,523.75] | 6.41 [5.90, 8.95] |
| Highlight 384 phrases in 96 paragraphs, page ms | 2.17 [1.88, 2.65] | 2.23 [1.93, 2.72] |

The article task showed no clear change. It combines selection, cloning, text splits and replacement. Table edits moved a 4,096-row window forward 2,048 entries and back 1,024. Median renderer RSS growth for those edits stayed close at 22.72 and 22.75 MiB. The adaptive copy test ran only eight calls before the change and 4,088 to 8,184 after it. Its RSS samples cover different amounts of work.

In five separate rotating rounds, all four engines ran the same page scripts. These times exclude launch, navigation and paint. The fixed copy test holds all 8,192 fragments through the memory sample, then checks the source, order and identity of every copy.

| Median [min, max] | RV8 | Chromium 151 | Firefox 153 | WebKit 26.5 |
| --- | ---: | ---: | ---: | ---: |
| Table edits, ms | 5.35 [4.85, 12.77] | 1.20 [1.20, 1.30] | 4 [3, 5] | 2 [1, 3] |
| Article highlights, ms | 2.39 [2.24, 3.09] | 17.30 [16.90, 18.00] | 11 [10, 15] | 25 [24, 27] |
| Adaptive copy, µs per call | 6.47 [5.93, 6.82] | 5.14 [5.12, 5.52] | 0.79 [0.72, 0.98] | 2.32 [2.26, 2.44] |
| Copy and retain 8,192 fragments, ms | 84.32 [70.44, 93.52] | 54.00 [45.70, 57.80] | 10 [9, 11] | 30 [26, 33] |
| RSS growth for 8,192 retained fragments, MiB | 31.06 [30.77, 31.38] | 7.97 [7.91, 8.02] | 7.14 [6.92, 7.27] | Unavailable |

RSS covers one RV8 renderer and the process trees for Chromium and Firefox. Summing processes can count shared pages twice. WebKit's XPC processes fall outside the measured tree. RSS includes allocator and garbage collector effects, so the last row cannot tell how many bytes each DOM node owns.

Use the [comparison runner](../conformance/readme.md#compare-synchronous-page-work) with both release binaries:

```sh
for workload in table-edits range-clone article-edits; do
    python3 conformance/compare.py "$renderer" "--$workload" --baseline "$before"
    python3 conformance/compare.py "$renderer" "--$workload" --engines chromium firefox webkit
done
python3 conformance/compare.py "$renderer" --range-clone-rss --engines chromium firefox webkit
```
