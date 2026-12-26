# RV8 Browser Engine - TODO List

## Overview

**RV8** (Roverate V8) is a standalone browser engine that combines Servo's rendering with V8's JavaScript execution, in a Chrome-like multi-process architecture.

This list tracks what is verified to work, what exists but is not exercised end to end, and what is missing. "Verified" means it was run on macOS in December 2026.

## Native V8 bindings and web compatibility

Page scripts use the live DOM. `third_party/servo/support/js_stub/src/bindings_bridge.rs` installs V8 functions and dispatches them to generated WebIDL bindings. Those bindings still use the fork's JSAPI calling convention. Track web compatibility with [Web Platform Tests](conformance/readme.md#run-static-web-platform-tests), separately from Rover's automation checks.

- [x] Expose DOM interfaces and dispatch getters, methods and setters. A button created by page script is both an `HTMLButtonElement` and an `HTMLElement`.
- [x] Add a gate in which a page script creates an element and the element appears in the rendered frame. It is `page_script_created_element_renders`.
- [x] Convert numbers, booleans and strings between script and Rust. Before this, every number, boolean or string a DOM getter returned was `undefined`, and every number or boolean argument arrived as zero or false.
- [x] Let the host read live layout from a page. `embedder_reads_live_dom` reads an element's size, changes its style from the host, and reads it again.
- [x] Call a function that a page's script defined. A listener added with `addEventListener` is now invoked with its event. Three defects kept that from working: `IsCallable` always said that an object is not a function, `Call` only knew the functions the shim makes for native methods, and a DOM object handed to a page's function arrived as `undefined`. `real_input_reaches_the_page` checks mouse and key listeners on one page.
- [x] Read a page as data. `ServoRenderer::read_page` and the `READ` command of `viewportd` list each control and heading with its role, its name and its rectangle. `page_read_matches_the_frame` checks the rectangles against the frame. The read comes from a script that runs in the page and uses the DOM features known to work there. A getter with nothing to return now gives `null` where it gave an empty object, and a sequence comes back as an array.
- [x] Construct and dispatch `MouseEvent` from page script. `servo_v8_linking_smoke` checks mouse offsets during and after dispatch.
- [x] Exercise changes to `style`, timers, same-origin `fetch` and `localStorage` in a page loaded over HTTP.
- [x] Preserve unpaired UTF-16 code units in DOM attribute values. The smoke gate runs `dom/nodes/rv8/attribute-code-units.html` to check `Attr` values, dataset reads, observer records, cloning and equality. These checks cover DOM strings, not HTML serialization.
- [ ] Close the gaps in the broader `--scroll-timelines` and `--view-timelines` suites. The smoke selection covers only passing pages in those directories.
- [x] Give each DOM object that is a proxy its own class. All of them shared the class of the one made last, so the `length` of a `querySelectorAll` result, `style` and `classList` failed.
- [x] Tell page script why a native refused a value. The error now names the interface it expected.
- [x] Read `location` from the page. A DOM proxy now keeps its expando, which holds the members a page cannot override, so `location.href` and the rest are read from the page. No script is answered from a snapshot any more.
- [x] Return element collections from the page. Each DOM proxy is a script proxy whose traps call the binding of the page, so `nodes[0]` from `querySelectorAll`, `length`, `item` and a style by its name are read, and a style is set by its name. `page_script_reads_a_collection_by_number` checks them.
- [x] Define a property instead of assigning it. The shim gave a new interface object its `name` and `length` with an assignment, which called the setter of the same name on a prototype of the page. The first use of an interface then failed, such as the options of a select.
- [x] Give a native `undefined` for an argument the caller did not pass. A method called with fewer arguments than it has optional parameters read past its arguments, so `getComputedStyle(element)` failed once other scripts had run.

## Servo rendering (`servo-render` feature)

- [x] Parse, lay out and paint static pages. Verified with `cargo test --features servo-render servo_v8_linking_smoke` and with local pages through `viewportd`.
- [x] Run page scripts in V8.
- [x] Give the host a script world of its own on a page. `ServoRenderer::evaluate_in_host_world` uses the page's DOM and keeps the host's window properties separate from page properties. `host_script_world_is_its_own` checks both directions.
- [x] Read a page that holds an iframe as itself. The thread kept one V8 context, that of the last global made, so a script sent to the top page ran in its frame. Each realm now has its context, prototypes and principals in a table, and entering a realm switches to them.
- [x] Report the reason a script failed. A script that threw left the embedder an error with no reason, and its exception stayed pending, where the next native found it. A failed script now leaves its exception pending, and reporting it takes it and gives the host its message.
- [x] Run every script the host evaluates in the page. The embedder used to answer a script that named none of `document`, `window.` and a few others in an isolate of its own, and `document.title` and `location.href` from a saved snapshot, so `typeof window` answered `undefined`. The dispatcher and the snapshot bridge are gone from the Servo fork.
- [ ] Run every test in one `cargo test --features servo-render`. Servo starts once per process, so a second test that starts Servo panics with `Already initialized`. Each such test needs its own process.
- [x] Fix `test_servo_host_navigate`. It now checks that its child ran.
- [x] Report a load that never finishes. `navigate` returns an error after `RV8_LOAD_TIMEOUT_SECS` seconds, 60 by default, or when no frame arrives within 45 seconds. It used to wait a fixed 3.5 seconds and then return `Ok` with whatever had rendered. `navigation_reports_failure_and_frames_arrive_quickly` checks that a server which never answers produces the error within one second.
- [x] Find out why loading a second page in one process crashed a Servo style thread. A `Document` is a proxy, and the V8 shim kept each proxy's class in storage private to the script thread. The style thread reads a `Document`'s class, and got it from a fallback that held whichever proxy handler was registered last in the process. The first page loaded because that was the right class at the time. On a later load another handler was last, and `EventTarget::type_id` in the style thread panicked. The Servo fork now keeps each proxy's class in one table for all threads. `navigation_reports_failure_and_frames_arrive_quickly` loads a page after a failed navigation, which crashed before.
- [x] Keep a sign-in across tabs. `open_tab`, `navigate_tab`, `close_tab` and `evaluate_in_tab` in `servo_embed/servo_renderer.rs` manage tabs of one renderer. A page sets a cookie in the first tab, and two more tabs opened at the same time receive it. `tabs_keep_sign_in_in_each_tab` checks it.
- [ ] Save cookies and storage of a renderer to disk, so that a sign-in outlives the process. Today they live in memory only.
- [x] Let a webview load another address while an earlier navigation is pending. A new navigation takes the place of one that is still pending. The fork of Servo closes the pipeline of the pending navigation in `load_url` of `components/constellation/constellation.rs`, and when the first page of a webview has not arrived, the new address takes its place. The next navigation stays in the same webview, so the history of the view keeps the pages it showed. `a_new_navigation_replaces_a_pending_one` loads a page while a navigation to a server that never answers is pending, and the page finds what the page before it kept in the session storage of the view.

## Rover's acceptance tests (`conformance/`)

- [x] Run Rover's browser-automation tests on RV8. `conformance/runner` drives `rv8-conformance-renderer` and prints one line per test. The [gate results](docs/rover-gates.md) identify the Rover checkout used.
- [x] Let page script read an item of a collection by its number, as in `nodes[0]` from `querySelectorAll`. Rover's page-reading script walks a page this way and now finishes.
- [ ] Share state between tabs of the suite's engine. The harness gives each tab its own process, while tabs of one `ServoRenderer` share cookies. Moving the harness to one process per engine is the next step once the page read works.
- [x] Trace the tests that failed. Each of four defects is fixed in the fork of Servo: a slot of the DOM that the style threads read from several threads at once failed on one load in eight, a choice had no keyboard, an event handler written in a page was never compiled, and a page read of 260 controls timed out. The renderer also answers a key or a click only after the page has handled it, where it answered before and the page was read before the key arrived.
- [x] Let page script set a member of `location`. Setting a member led the shim back to the same setter until the stack was full. The shim now calls the setter that the binding reads the member through. `page_script_sets_the_hash_of_its_location` sends a form like the one of Rover's suite and reads the hash back.
- [x] Give a field new text without depending on where a click leaves the caret. A script of the host watches the click and selects the whole text of the field when the click reached it and the field kept the focus. An empty text clears a field with one delete key, and a field whose click moves the focus to another is given nothing. The field takes 15 keys, as Rover's test expects. `rv8_replacement_stays_in_the_clicked_field` checks the three.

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
- [x] Document the macOS BGRA frame order in the [host protocol](readme.md#viewportd-host-embed-protocol).
- [x] Keep page dialogs off the frame channel. `test_viewportd_command_parsing` opens an alert, checks the page after it returns and rejects unexpected bytes between records.
- [x] Remove the fixed 3.5 second settle before the first frame. The first frame of a first page now arrives in under a second in a test on this Mac. `navigation_reports_failure_and_frames_arrive_quickly` checks that it takes under three.

## JavaScript (`js/`)

- [x] V8 wrapper, inspector and worker modules with unit tests. They pass with the default features.
- [ ] Standalone V8 with Servo rendering. `servo-render` and `rv8-v8` are mutually exclusive, and `tests/web_api_live.rs` is not run in CI.

## Multi-process architecture

- [x] Browser, tab, navigation and process-manager modules with unit tests.
- [x] Open a tab on macOS. `renderer_replies_to_the_assigned_tab_and_exits_on_disconnect` checks the tab ID and renderer lifetime over IPC.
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
- [ ] Measure startup through the first frame across platforms. The [renderer benchmarks](docs/benchmarks.md) exclude startup and paint.

## Build commands

Initialize the pinned Servo submodule as described in [AGENTS.md](AGENTS.md).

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
cargo run --bin rv8 -- https://example.com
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

1. RV8 pins a commit on `softwarecorporation/servo` main. [Review upstream changes](conformance/readme.md#review-upstream-servo-changes) before porting them to the fork.
2. Both workspaces pin the `v8` crate as `rusty_v8`. Check `Cargo.toml` in each workspace before changing the version.

## Notes

- [CI](.github/workflows/ci.yml) runs on Ubuntu 24.04. It builds both configurations and runs default tests, selected renderer tests and the WPT smoke suite.
- On macOS in December 2026, the multi-process browser opened a local HTTP page. Servo rendering and the smoke test also passed.
