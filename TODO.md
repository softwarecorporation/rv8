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
- [x] Call a function that a page's script defined. A listener added with `addEventListener` is now invoked with its event. Three defects kept that from working: `IsCallable` always said that an object is not a function, `Call` only knew the functions the shim makes for native methods, and a DOM object handed to a page's function arrived as `undefined`. `real_input_reaches_the_page` checks mouse and key listeners on one page.
- [x] Read a page as data. `ServoRenderer::read_page` and the `READ` command of `viewportd` list each control and heading with its role, its name and its rectangle. `page_read_matches_the_frame` checks the rectangles against the frame. The read comes from a script that runs in the page and uses the DOM features known to work there. A getter with nothing to return now gives `null` where it gave an empty object, and a sequence comes back as an array.
- [ ] Use more of the DOM from page scripts and from the host, and check each step with a test: events other than the mouse and key listeners of one page, timers, `fetch`, storage and style changes made through `style`.
- [ ] Expose interface constructors to page scripts. `new MouseEvent('click')` fails with `MouseEvent is not a constructor`, for the same reason that interface names such as `HTMLElement` are missing.
- [x] Give each DOM object that is a proxy its own class. All of them shared the class of the one made last, so the `length` of a `querySelectorAll` result, `style` and `classList` failed.
- [x] Tell page script why a native refused a value. The error now names the interface it expected.
- [x] Read `location` from the page. A DOM proxy now keeps its expando, which holds the members a page cannot override, so `location.href` and the rest are read from the page. No script is answered from a snapshot any more.
- [x] Return element collections from the page. Each DOM proxy is a script proxy whose traps call the binding of the page, so `nodes[0]` from `querySelectorAll`, `length`, `item` and a style by its name are read, and a style is set by its name. `page_script_reads_a_collection_by_number` checks them.
- [x] Define a property instead of assigning it. The shim gave a new interface object its `name` and `length` with an assignment, which called the setter of the same name on a prototype of the page. The first use of an interface then failed, such as the options of a select.
- [x] Give a native `undefined` for an argument the caller did not pass. A method called with fewer arguments than it has optional parameters read past its arguments, so `getComputedStyle(element)` failed once other scripts had run.

A page script can create and attach an element today. Most scripts on real pages still cannot run, because they need the DOM features listed above.

## Servo rendering (`servo-render` feature)

- [x] Parse, lay out and paint static pages. Verified with `cargo test --features servo-render servo_v8_linking_smoke` and with local pages through `viewportd`.
- [x] Run page scripts in V8.
- [x] Give the host a script world of its own on a page. `ServoRenderer::evaluate_in_host_world` runs a script in the context of the page, with a `window` of the world and inside a scope that holds what it stores. The page cannot see those values. The `window` of the world hides what the page stored on its own window, and the scope finds every other name on the page, except `eval` and names that start with `__rv8_`. A second V8 context did not work: the `rusty_v8` the Servo fork pins, 0.32.1, has no call that lets two contexts trust each other, so a script of the host could not touch the window of the page. `host_script_world_is_its_own` checks the world.
- [x] Read a page that holds an iframe as itself. The thread kept one V8 context, that of the last global made, so a script sent to the top page ran in its frame. Each realm now has its context, prototypes and principals in a table, and entering a realm switches to them.
- [x] Report the reason a script failed. A script that threw left the embedder an error with no reason, and its exception stayed pending, where the next native found it. A failed script now leaves its exception pending, and reporting it takes it and gives the host its message.
- [x] Run every script the host evaluates in the page. The embedder used to answer a script that named none of `document`, `window.` and a few others in an isolate of its own, and `document.title` and `location.href` from a saved snapshot, so `typeof window` answered `undefined`. The dispatcher and the snapshot bridge are gone from the Servo fork.
- [ ] DOM access from page scripts. See the section above.
- [ ] Run every test in one `cargo test --features servo-render`. Servo starts once per process, so a second test that starts Servo panics with `Already initialized`. Each such test needs its own process.
- [x] Fix `test_servo_host_navigate`. It now checks that its child ran.
- [x] Report a load that never finishes. `navigate` returns an error after `RV8_LOAD_TIMEOUT_SECS` seconds, 60 by default, or when no frame arrives within 45 seconds. It used to wait a fixed 3.5 seconds and then return `Ok` with whatever had rendered. `navigation_reports_failure_and_frames_arrive_quickly` checks that a server which never answers produces the error within one second.
- [x] Find out why loading a second page in one process crashed a Servo style thread. A `Document` is a proxy, and the V8 shim kept each proxy's class in storage private to the script thread. The style thread reads a `Document`'s class, and got it from a fallback that held whichever proxy handler was registered last in the process. The first page loaded because that was the right class at the time. On a later load another handler was last, and `EventTarget::type_id` in the style thread panicked. The Servo fork now keeps each proxy's class in one table for all threads. `navigation_reports_failure_and_frames_arrive_quickly` loads a page after a failed navigation, which crashed before.
- [x] Keep a sign-in across tabs. `open_tab`, `navigate_tab`, `close_tab` and `evaluate_in_tab` in `servo_embed/servo_renderer.rs` manage tabs of one renderer. A page sets a cookie in the first tab, and two more tabs opened at the same time receive it. `tabs_keep_sign_in_in_each_tab` checks it.
- [ ] Save cookies and storage of a renderer to disk, so that a sign-in outlives the process. Today they live in memory only.
- [x] Let a webview load another address while an earlier navigation is pending. A new navigation takes the place of one that is still pending. The fork of Servo closes the pipeline of the pending navigation in `load_url` of `components/constellation/constellation.rs`, and when the first page of a webview has not arrived, the new address takes its place. The next navigation stays in the same webview, so the history of the view keeps the pages it showed. `a_new_navigation_replaces_a_pending_one` loads a page while a navigation to a server that never answers is pending, and the page finds what the page before it kept in the session storage of the view.

## Rover's acceptance tests (`conformance/`)

- [x] Run Rover's browser-automation tests on RV8. `conformance/runner` drives `rv8-conformance-renderer`, a binary of RV8, and prints one line per test. Twenty-eight of the 29 tests pass today, and the page reading runs in the world of the host. The last test counts the keys that give a field new text and expects the delete keys of the engine of WebKit.
- [x] Let page script read an item of a collection by its number, as in `nodes[0]` from `querySelectorAll`. Rover's page-reading script walks a page this way and now finishes.
- [ ] Share state between tabs of the suite's engine. The harness gives each tab its own process, while tabs of one `ServoRenderer` share cookies. Moving the harness to one process per engine is the next step once the page read works.
- [x] Trace the tests that failed. Each of four defects is fixed in the fork of Servo: a slot of the DOM that the style threads read from several threads at once failed on one load in eight, a choice had no keyboard, an event handler written in a page was never compiled, and a page read of 260 controls timed out. The renderer also answers a key or a click only after the page has handled it, where it answered before and the page was read before the key arrived.
- [x] Let page script set a member of `location`. Setting a member led the shim back to the same setter until the stack was full. The shim now calls the setter that the binding reads the member through. `page_script_sets_the_hash_of_its_location` sends a form like the one of Rover's suite and reads the hash back.
- [x] Give a field new text without depending on where a click leaves the caret. The runner of the suite selects the whole text of the field before it types. The field takes 15 keys where Rover's test expects 28 from the delete keys of WebKit, so the test passes on RV8 once the engine of WebKit does the same and the test counts 15.

## Host protocol (`viewportd`)

- [x] Navigate and quit, with metadata and pixel frames on stdout. Verified for local pages over `file://` and HTTP.
- [x] Send a real click with `CLICK`. It goes through Servo's input pipeline, where it used to run a script on the page. `real_input_reaches_the_page` checks that a page's own listeners run after a click.
- [x] Answer `READ` with a page read, as an `RV8J` record of JSON. `tests/viewportd_tests.rs` reads one after a page has loaded.
- [x] Report a failure to the host as an `RV8E` record, such as a load that did not finish or a page read that cannot run.
- [x] Keep answering commands while a load is pending. The viewport thread polls a navigation between commands, and a page read waits for a pending load or refuses at once when the last load did not finish.
- [x] Prove that a crashed or hung page cannot take the host down. `viewportd_reports_a_hung_load_and_recovers`, `viewportd_reports_a_page_stuck_in_script` and `viewportd_crash_leaves_the_host_running` in `tests/viewportd_tests.rs` check a server that never answers, a page whose script never ends, and a crash.
- [ ] Find out why a navigation does not complete in the same process after a page is stuck in script. Today the host quits that daemon and starts another.
- [x] Decide how long a load may take before it is reported. The owner set 60 seconds, because a person waiting at the bar should not wait three minutes to learn that a page will not come. `RV8_LOAD_TIMEOUT_SECS` changes it for a task that reads slow pages.
- [ ] Check the effect of the resize, scroll and find in page commands. `viewportd` accepts them, but their output was not verified.
- [ ] Return frames in RGBA, or document BGRA. Frame bytes are in BGRA order on macOS, although the README used to say RGBA.
- [ ] Send uncaught page-script errors to stderr. Today they are printed to stdout, which also carries frames.
- [x] Remove the fixed 3.5 second settle before the first frame. The first frame of a first page now arrives in under a second in a test on this Mac. `navigation_reports_failure_and_frames_arrive_quickly` checks that it takes under three.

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
