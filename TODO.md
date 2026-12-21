# RV8 Browser Engine - TODO List

## Overview

**RV8** (Roverate V8) is a standalone browser engine that combines Servo's rendering with V8's JavaScript execution, in a Chrome-like multi-process architecture.

This list tracks what is verified to work, what exists but is not exercised end to end, and what is missing. "Verified" means it was run on macOS in December 2026.

## Top priority: DOM bindings for page scripts

Page scripts run in V8 but cannot see the DOM. In a page's script context, `document`, `window`, `location`, `navigator`, `fetch`, `setTimeout` and every DOM interface are `undefined`. Servo's 539 WebIDL interfaces do not reach V8.

The bindings stop in the V8 shim, `third_party/servo/support/js_stub`:

- [x] Define attributes on the page's objects. They are installed as script-level accessors, because V8 does not resolve bare identifiers through accessors installed with its embedding API. The window's attribute list, which includes `document`, reaches `define_guarded_properties` in `third_party/servo/components/script_bindings/interface.rs`, which calls `define_properties` in `support/js_stub/src/lib.rs`. That function returns success without defining anything.
- [x] Define methods as functions. `js_new_function` in `support/js_stub/src/v8_glue.rs` creates a plain object and stores it in a side table that page scripts cannot see.
- [x] Dispatch native getters, methods and setters. `call_jit_getter_op`, `call_jit_method_op` and `call_jit_setter_op` in `v8_glue.rs` return false without calling the generated code.
- [ ] Expose interface names such as `HTMLElement` on the page's global object, so that `instanceof` works in page script. The shim never calls the global object's resolve hook, and the pinned `rusty_v8` (0.32.1) has no named-property interceptor, so the names need another route, such as defining them eagerly.
- [x] Add a gate in which a page script creates an element and the element appears in the rendered frame. It is `page_script_created_element_renders`.
- [x] Convert numbers, booleans and strings between script and Rust. Before this, every number, boolean or string a DOM getter returned was `undefined`, and every number or boolean argument arrived as zero or false.
- [x] Let the host read live layout from a page. `embedder_reads_live_dom` reads an element's size, changes its style from the host, and reads it again.
- [ ] Use more of the DOM from page scripts and from the host, and check each step with a test: events, timers, `fetch`, storage and style changes made through `style`.
- [ ] Read `location` from the page itself. `location.href` works only as that exact string, which the embedder answers from a snapshot. Any other way of reading it fails.
- [ ] Return element collections from the page. Reading the `length` of a `querySelectorAll` result fails.

A page script can create and attach an element today. Most scripts on real pages still cannot run, because they need the DOM features listed above.

## Servo rendering (`servo-render` feature)

- [x] Parse, lay out and paint static pages. Verified with `cargo test --features servo-render servo_v8_linking_smoke` and with local pages through `viewportd`.
- [x] Run page scripts in V8.
- [ ] DOM access from page scripts. See the section above.
- [ ] Run every test in one `cargo test --features servo-render`. Servo starts once per process, so a second test that starts Servo panics with `Already initialized`. Each such test needs its own process.
- [x] Fix `test_servo_host_navigate`. It now checks that its child ran.
- [ ] Fix `tests/viewportd_tests.rs`. It waits 500 ms for a frame, and the first frame arrives after about 4.6 s.
- [ ] Find out why loading a second page in one process crashes a Servo style thread. To reproduce, with the `servo-render` feature and the Servo fork at commit `1afd527`:
  1. Create one `ServoRenderer` and navigate it to a blank `data:` page. Capture a frame.
  2. Navigate the same renderer to a page with a `<style>` block and a `<script>`. Capture a frame again.
  3. The second load logs a panic from `StyleThread#1` at `ConcreteInheritTypes.rs:15`, `called Result::unwrap() on an Err value: ()`, inside `EventTarget::type_id`. The load does not reach `Complete` within 15 seconds and the frame is blank.

  Loading the same page as the first navigation works. The cause is not isolated.

## Host protocol (`viewportd`)

- [x] Navigate and quit, with metadata and pixel frames on stdout. Verified for local pages over `file://` and HTTP.
- [ ] Check the effect of the resize, scroll, find in page and click commands. `viewportd` accepts them, but their output was not verified.
- [ ] Return frames in RGBA, or document BGRA. Frame bytes are in BGRA order on macOS, although the README used to say RGBA.
- [ ] Send uncaught page-script errors to stderr. Today they are printed to stdout, which also carries frames.
- [ ] Shorten the fixed 3.5 second settle before the first frame.

## JavaScript (`js/`)

- [x] V8 wrapper, inspector and worker modules with unit tests. They pass with the default features.
- [ ] Standalone V8 with Servo rendering. `servo-render` and `rv8-v8` are mutually exclusive, and `tests/web_api_live.rs` is not run in CI.

## Multi-process architecture

- [x] Browser, tab, navigation and process-manager modules with unit tests.
- [ ] Open a tab on macOS. `spawn_renderer_process` in `core/process_manager.rs` rejects the dotted IPC server name with `Failed to open new tab: Invalid server name`.
- [ ] Wire up or remove the `single-process` feature. Nothing reads it today.
- [ ] Sandbox renderers, recover from renderer crashes, and isolate sites.
- [ ] GPU process. `compositor/` and the process-manager hooks are placeholders.
- [ ] Check the multi-process model on Linux. Its tests do not open a page.

## Networking, storage and extensions

- [x] sled-backed storage for cookies, session state and IndexedDB, with unit tests.
- [x] `NetworkManager` with a reqwest client, a priority queue and prefetch modules, with unit tests.
- [x] Disk and unified cache modules in `crates/rv8_browser_optimizations`, with unit tests.
- [x] WebExtensions adapter for manifests, matchers, permissions and storage, with unit tests.
- [ ] Exercise these against real pages and real extensions. They are not connected to page loads through `servo-render`, which builds Servo with its own defaults (`servo_embed/servo_renderer.rs`).
- [ ] HTTP/3 and certificate handling.

## Shells and tooling

- [ ] `roverite` desktop shell (`chrome` feature). CI does not build it.
- [ ] DevTools protocol and inspector panels beyond the unit-tested message handling.
- [ ] One cross-platform boot benchmark, once page scripts can touch the DOM.

## Build commands

The Servo submodule and a crepuscularity checkout must be present. See [AGENTS.md](AGENTS.md).

```bash
# Build RV8
cargo build

# Build with Servo rendering
cargo build --features servo-render

# Run tests with the default features
cargo test

# Run the Servo smoke test
cargo test --features servo-render servo_v8_linking_smoke

# Run the browser process. Point the SOLILOQUY_* data directories at a writable folder first.
cargo run -- https://example.com
```

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                   RV8 Browser Process                   │
│  ┌──────────────┐  ┌─────────────┐  ┌────────────────┐ │
│  │  Tab Manager │  │ Navigation  │  │ Process Mgr    │ │
│  └──────────────┘  └─────────────┘  └────────────────┘ │
├─────────────────────────────────────────────────────────┤
│                    IPC Channels                         │
├─────────────────────────────────────────────────────────┤
│  ┌─────────────────────────────────────────────────┐   │
│  │              Renderer Process (per tab)          │   │
│  │  ┌─────────┐  ┌────────────┐  ┌──────────────┐  │   │
│  │  │ HTML/CSS│  │  Layout    │  │    V8 JS     │  │   │
│  │  │ (Servo) │  │  (Servo)   │  │  (js_stub)   │  │   │
│  │  └─────────┘  └────────────┘  └──────────────┘  │   │
│  └─────────────────────────────────────────────────┘   │
├─────────────────────────────────────────────────────────┤
│  ┌────────────────┐  ┌────────────────────────────┐    │
│  │  GPU Process   │  │     Network Process        │    │
│  │ (placeholder)  │  │   (reqwest, not wired to   │    │
│  └────────────────┘  │    Servo page loads)       │    │
│                      └────────────────────────────┘    │
└─────────────────────────────────────────────────────────┘
```

## Dependencies on other work

1. **Servo fork**: `softwarecorporation/servo`. The `rv8` branch replaces SpiderMonkey with the V8-backed `js_stub`. RV8's `rover-gates` branch pins the fork's `rover-gates` branch, which adds the binding bridge in `support/js_stub/src/bindings_bridge.rs`. The fork is 54 commits ahead of upstream and 3,935 behind.
2. **`rusty_v8` 0.32.1**: it has no named-property interceptor, which affects how interface names can be resolved, and accessors installed with its embedding API do not serve bare identifiers in page script.

## Notes

- CI runs on Ubuntu 24.04 and covers the default build, the `servo-render` build and one Servo smoke test.
- macOS was checked in December 2026. Servo rendering and the smoke test pass there, and the multi-process browser cannot open a tab.
