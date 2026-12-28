# RV8

RV8 is an independent browser engine written in Rust. It runs JavaScript in V8 against a live Servo DOM. Stylo resolves CSS, Servo lays out the page, and WebRender paints it.

You can embed RV8 in a Rust app, run it in a separate process, or drive it from a browser agent. For a desktop browser with tabs and an address bar, see [Roverite](https://github.com/softwarecorporation/roverite).

## Page benchmarks

RV8 took **33.45 ms** to build and check 5,000 DOM rows, compared with **4.60 ms** for Chromium and **5.25 ms** for Ladybird. RV8 had the lowest median for highlights and block layout, but both ranges overlapped Ladybird’s. Other builds ran on the same Mac.

| Median in ms, 10 rounds | RV8 | Chromium 151 | WebKit 26.5 | Firefox 153 | Ladybird 2026.52.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Highlight 384 phrases | 6.05 | 53.10 | 59.50 | 34.50 | 9.00 |
| Process 32,768 feed records | 14.88 | 13.20 | 16.00 | 29.50 | 25.45 |
| Create and verify 5,000 DOM rows | 33.45 | 4.60 | 7.00 | 8.00 | 5.25 |
| Replace 3,072 detached table rows | 15.48 | 2.90 | 4.50 | 8.00 | 67.80 |
| Resize 4,096 blocks 32 times | 191.28 | 201.65 | 481.00 | 298.00 | 241.65 |
| Find meeting windows for 2,048 requests | 39.56 | 38.55 | 34.00 | 47.00 | 33.60 |
| Index and search 1,792 multilingual itineraries | 12.30 | 8.55 | 10.00 | 13.00 | 13.80 |

Each engine ran the same scripts on an Apple M5 Pro. Page clocks exclude startup, navigation, automation and final paint. [Explore all 350 measurements](https://rv8.tsc.hk/#benchmarks) or [read the ranges and reproduce the run](docs/benchmarks.md#december-28-2026). The [earlier memory comparison](docs/benchmarks.md#december-27-2026) used a different build and Mac.

## Architecture

```mermaid
flowchart TD
    browser["rv8 · tabs and navigation"] <-->|IPC| child["Renderer process · ServoEmbedder"]
    app["Roverite or Rust app"] --> host["ServoHost · render thread"]
    client["External host"] <-->|stdin and stdout| daemon["viewportd · ServoViewport"]
    child --> renderer["ServoRenderer"]
    host --> renderer
    daemon --> renderer
    tests["WPT and automation renderer"] --> renderer
    renderer --> view["Servo WebView"]
    view --> dom["HTML parser and live DOM"]
    v8["V8 · page and host scripts"] <-->|WebIDL bindings| dom
    dom --> layout["Stylo and Servo layout"]
    layout --> paint["WebRender · frames and native surfaces"]
```

The [browser process](core/browser.rs) owns tab IDs and renderer lifetimes. [Roverite](https://github.com/softwarecorporation/roverite) links `ServoHost` directly. Hosts that need a process boundary can use [the viewport daemon](docs/viewportd.md) instead. These are alternative ways to reach the same [renderer](servo_embed/servo_renderer.rs).

RV8 maintains [a fork of Servo](https://github.com/softwarecorporation/servo) and pins it in `third_party/servo`. The fork connects V8 to generated DOM bindings through `js_stub`. Some bindings still use the JSAPI calling convention. See the [engine design](docs/engine-architecture-memo.md) and [how to review upstream changes](conformance/readme.md#review-upstream-servo-changes).

## What the engine supports

| Area | Behavior |
| --- | --- |
| Rendering | Load local and remote pages, inspect live layout, resize, scroll and capture frames. Static pages do not stream duplicate frames. |
| JavaScript | Run classic scripts, modules and dedicated workers. V8 calls the live DOM through WebIDL bindings. |
| Web APIs | Handle events, timers, Fetch, Web Storage, forms, ranges and selections. The `experimental-indexeddb` feature adds IndexedDB coverage. |
| Navigation | Replace a pending load, report timeouts and open another page after a failed request. Tabs in one renderer share in-memory cookies and storage. |
| Input and editing | Deliver mouse and keyboard input to page listeners. Read back focus, selection and edited text after the page handles the input. |
| Browser agents | Read up to 500 visible controls and headings with names, roles, DOM paths and bounds, including open shadow roots. Host scripts can keep their own state while using the live DOM. |
| Browser services | The [storage layer](storage/) manages profiles, cookies and session snapshots. The [WebExtensions adapter](extensions/) handles manifests, permissions, tabs, scripting, messaging and extension storage. |

The renderer uses Servo's networking and storage. RV8's separate browser profile database does not persist renderer sessions across processes. The extension adapter and standalone network manager have unit coverage, but their integration with live page loads is incomplete.

## Run a page without a desktop window

Use a recent stable Rust toolchain and the [native build prerequisites](.github/workflows/ci.yml). On macOS, select Xcode with its macOS SDK. From the repository root:

```sh
git submodule update --init --recursive
cargo build --locked --features servo-render --bin rv8-conformance-renderer
./target/debug/rv8-conformance-renderer <<'EOF'
{"Navigate":"data:text/html,<title>RV8</title><button>Ready</button>"}
{"Evaluate":"document.title + ': ' + document.querySelector('button').textContent"}
EOF
```

The last reply is `RV8:{"Ok":"RV8: Ready"}`. The default build omits Servo rendering. To run the multi-process browser, set [writable profile paths](AGENTS.md#build-and-test) and run `cargo run --locked --features servo-render --bin rv8 -- https://example.com`.

## Compatibility and tests

The [December 27 build](https://github.com/softwarecorporation/rv8/commit/732c83393d7e180fb97005f8b3c76c570fb3a3c3) passed **100,457 assertions on 2,022 selected Web Platform Test pages** on each of two Macs. This count includes fork regression cases. It measures a subset of WPT, not the percentage of the web that works. The [Rover integration checks](docs/rover-gates.md) cover browser automation separately.

```sh
cargo test --locked
cargo test --locked --features servo-render --lib servo_v8_linking_smoke
python3 conformance/wpt.py --renderer target/debug/rv8-conformance-renderer --timeout 150
```

Run tests that start Servo in separate processes. See [the conformance guide](conformance/readme.md#run-static-web-platform-tests) for focused suites and reference browsers.

The wider suites still expose differences in module error ordering, CSS animation composition and some WebIDL conversions. The input driver implements only a subset of WebDriver. Site isolation and renderer sandboxing are unfinished. A host must restart `viewportd` if a page gets stuck in JavaScript. See [open work](TODO.md).

RV8 is licensed under the [Mozilla Public License 2.0](LICENSE).
