# RV8 engine architecture memo

## Decision

RV8 owns the V8 integration, page execution and host API. It uses a pinned fork of Servo for the DOM, layout and rendering. Review upstream changes individually against the fork and the tests that exercise them. Rover owns the agent, site preferences and product policy.

## Comparison

| Engine | Useful lesson | RV8 action |
| --- | --- | --- |
| Servo upstream | WebRender, Stylo and the embeddable WebView. | [Compare the two histories](../conformance/readme.md#review-upstream-servo-changes), test each port and publish the fork commit before the RV8 pin. |
| Ladybird | Independent implementations give us another way to check how much work an operation requires. | Profile repeated layout and input work. Check pixels and delivered events before skipping it. |
| [Blood](https://github.com/context-dot-dev/blood-browser) | A browser built for agent workloads is a useful reference for DOM work and automation overhead. | [Time the same page](benchmarks.md#blood-shows-less-rss-growth-on-rows) and report the host round trip separately. A fast script call says little about rendering. |
| Chromium | Browser process owns policy; renderer processes stay sandboxable and disposable. | Keep RV8 browser/process manager as policy owner. Add tests around renderer lifecycle before expanding IPC. |
| WebKit | Stable embedder layer around WebCore/JSC/WebKit2. | Expose RV8's small `BrowserEngine` facade and keep Servo details behind it. |
| Gecko | Separate style/layout/rendering and modern GPU display list pipeline. | Preserve Servo's style/layout/render split; avoid coupling RV8 storage/network/product code into layout. |

## Recommendations

1. Keep `servo-render` as the production rendering path and keep the software DOM path only as lightweight fallback/test scaffolding.
2. Treat `BrowserEngine` as the host API boundary: navigate, evaluate script, capture frame, resize, state getters. Add only methods real embedders need.
3. Keep V8 conversions and callback dispatch in `support/js_stub`, WebIDL generation in `components/script_bindings` and browser semantics in the relevant DOM or layout module. Generated bindings still use the fork's JSAPI calling convention.
4. [CI](../.github/workflows/ci.yml) runs the default tests, selected renderer tests and the pinned [WPT smoke suite](../conformance/readme.md#run-static-web-platform-tests). Run the affected wider suite when changing a web API. The following checks cover distinct parts of the engine:
   - `servo_v8_linking_smoke` checks rendering, page execution, module linking and native event dispatch. The host reads the page's live `document`, `location` and layout. `embedder_reads_live_dom` checks that a style change alters the measured size.
   - Servo starts once per process, so each test that starts Servo needs its own process.
   - `navigation_reports_failure_and_frames_arrive_quickly` proves that a load which never finishes is reported as an error, that the first frame follows the load without a fixed wait, and that a page loads after a failed navigation. It starts Servo in two children, one per check.
   - `real_input_reaches_the_page` proves that a real click and real key presses reach a page: its own listeners run with the event, a click focuses an input, and keys type into it.
   - `page_read_matches_the_frame` proves that the host can read a page as data that matches the frame: a link, a button and a text field come back with their role, their name and their rectangle, and pixels inside each rectangle have the page's colours.
   - `tabs_keep_sign_in_in_each_tab` proves that tabs are open at once and keep a sign-in: a page sets a cookie in one tab, and two tabs opened afterwards receive it.
   - `a_new_navigation_replaces_a_pending_one` proves that a new navigation takes the place of one that is still pending, in the same webview: a page loads while a navigation to a server that never answers is pending, and it finds what the page before it kept in the session storage of the view.
   - The [Rover integration gates](rover-gates.md) use the adjacent Rover checkout. `conformance/runner` reads pages in the host world and tests that a focus change cannot redirect text into another field. This suite runs separately from WPT.
   - Three tests in `tests/viewportd_tests.rs` prove that a crashed or hung page cannot take the host down. A load that never answers is reported within its limit while the daemon keeps answering, and the next load works. A page stuck in script is reported, and the daemon still quits when asked. A crash ends only the daemon, and a new one draws a page.
   - `page_script_created_element_renders` proves that a page script can create an element and the element appears in the frame.
5. Keep process boundaries boring: browser owns tabs, storage, policy, and renderer lifecycle; renderer owns page execution and pixels.
6. Do not add `mono-protocol`, sync envelopes, mesh, gateway, device trust, or 2FA flows here.

## Next work

- Replace compatibility conversions where profiles show avoidable work. Preserve JavaScript identity, exceptions and string contents across the native boundary. The [DOM checks](rover-gates.md#2-read-live-layout-done) already cover interface names, constructors, style, timers, storage and same-origin fetch.
- Run each Servo test in its own process. `test_servo_host_navigate` now checks that its child ran.
- Find out why a navigation does not complete in the same process after a page is stuck in script. Until then the host replaces the `viewportd` process.
- Check a full multi-process navigation on Linux. Wire up or remove the unused `single-process` feature.
- Measure startup through the first painted frame across platforms. The [attribute benchmarks](benchmarks.md#creating-attribute-nodes-adds-to-the-navigation-gap) time navigation in a running renderer, but do not isolate first paint.
