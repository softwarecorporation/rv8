# RV8 engine architecture memo

## Decision

Keep RV8 as a Servo-based browser engine with a narrow RV8 embedder API. Do not restart as greenfield, do not import product sync, and do not grow gateway/mesh concerns in this repo.

## Comparison

| Engine | Useful lesson | RV8 action |
| --- | --- | --- |
| Servo upstream | Rust engine pieces, WebRender, Stylo, embeddable WebView path. | Keep submodule pinned, test in-process boot, upstream-compatible patches where possible. |
| Ladybird | Clean subsystem boundaries and independent engine implementation. | Copy boundary discipline, not C++ stack or greenfield scope. |
| luna-softworks/browser | No reliable public repo found by search. | Ignore until exact URL exists. Do not base architecture on unknown code. |
| Chromium | Browser process owns policy; renderer processes stay sandboxable and disposable. | Keep RV8 browser/process manager as policy owner. Add tests around renderer lifecycle before expanding IPC. |
| WebKit | Stable embedder layer around WebCore/JSC/WebKit2. | Expose RV8's small `BrowserEngine` facade and keep Servo details behind it. |
| Gecko | Separate style/layout/rendering and modern GPU display list pipeline. | Preserve Servo's style/layout/render split; avoid coupling RV8 storage/network/product code into layout. |

## Recommendations

1. Keep `servo-render` as the production rendering path and keep the software DOM path only as lightweight fallback/test scaffolding.
2. Treat `BrowserEngine` as the host API boundary: navigate, evaluate script, capture frame, resize, state getters. Add only methods real embedders need.
3. Keep Servo changes isolated in `support/js_stub` unless a failing test proves a higher layer needs changes.
4. Keep the smoke gates honest. One Servo smoke test exists today, `servo_v8_linking_smoke`, and CI runs only that one.
   - It proves that Servo loads, lays out and paints a `data:` page and that V8 evaluates scripts. Every script the embedder evaluates runs in the page, so its `document.readyState`, `document.title` and `location.href` come from the page's script context. The embedder's dispatcher, which answered some of them from an isolate of its own or from a snapshot, was removed.
   - `data_page_renders_with_layout` does not exist, and `engine_uses_configured_viewport` compiles only without `servo-render`.
   - Servo starts once per process, so each test that starts Servo needs its own process.
   - `navigation_reports_failure_and_frames_arrive_quickly` proves that a load which never finishes is reported as an error, that the first frame follows the load without a fixed wait, and that a page loads after a failed navigation. It starts Servo in two children, one per check.
   - `real_input_reaches_the_page` proves that a real click and real key presses reach a page: its own listeners run with the event, a click focuses an input, and keys type into it.
   - `page_read_matches_the_frame` proves that the host can read a page as data that matches the frame: a link, a button and a text field come back with their role, their name and their rectangle, and pixels inside each rectangle have the page's colours.
   - `tabs_keep_sign_in_in_each_tab` proves that tabs are open at once and keep a sign-in: a page sets a cookie in one tab, and two tabs opened afterwards receive it.
   - The eighth gate, Rover's 29 acceptance tests, is not met: 27 pass and two fail. `conformance/runner` runs them against `rv8-conformance-renderer`. Rover's page-reading script finishes on RV8 since a DOM proxy answers page script, and it runs in the world of the host, which `ServoRenderer::evaluate_in_host_world` gives a page. `docs/rover-gates.md` lists what each remaining failure stops at.
   - Three tests in `tests/viewportd_tests.rs` prove that a crashed or hung page cannot take the host down. A load that never answers is reported within its limit while the daemon keeps answering, and the next load works. A page stuck in script is reported, and the daemon still quits when asked. A crash ends only the daemon, and a new one draws a page.
   - `page_script_created_element_renders` proves that a page script can create an element and the element appears in the frame.
5. Keep process boundaries boring: browser owns tabs, storage, policy, and renderer lifecycle; renderer owns page execution and pixels.
6. Do not add `mono-protocol`, sync envelopes, mesh, gateway, device trust, or 2FA flows here.

## Next work

- Make more DOM bindings reach page scripts. Since the binding bridge (`support/js_stub/src/bindings_bridge.rs` in the Servo fork) and the primitive conversions in the shim, a page script can create an element and append it, and the host can read attributes and measured layout from the page. `embedder_reads_live_dom` checks that host reads follow the page's layout.
  - Interface names such as `HTMLElement` are still not resolved on the page's global object. The shim never calls the global object's resolve hook, and the pinned `rusty_v8` has no named-property interceptor, so the names need another route, such as defining them eagerly. Interface constructors such as `MouseEvent` are missing for the same reason.
  - Mouse and key listeners run on one page since `IsCallable`, `Call` and the conversion of a DOM object to a script value were implemented in the shim. Other events, timers, `fetch`, storage and style changes made through `style` have not been exercised from page script or from the host.
  - `location` is read from the page, and so is a style by its name. `page_script_reads_a_collection_by_number` checks them with a collection read by number.
  - Each step needs a test like `page_script_created_element_renders`.
- Run each Servo test in its own process. `test_servo_host_navigate` now checks that its child ran.
- Let page script set a member of `location`. The form test of Rover's suite stops there: `location.hash = 'sent'` throws `Maximum call stack size exceeded`.
- Make the count of keys in the test that empties a field match, or have the test accept where another engine leaves the caret. It expects the caret of WebKit and counts one key more on RV8.
- Find out why a navigation does not complete in the same process after a page is stuck in script. Until then the host replaces the `viewportd` process.
- Decide whether the Servo fork should let a new navigation replace a pending one. Today the constellation drops a top-level navigation while an earlier one for the same webview has not finished. `navigate` works around a timed-out load by building a new webview, which discards the page that was on screen.
- Fix the multi-process renderer spawn on macOS, and wire up or remove the `single-process` feature.
- Decide whether to move the Servo fork closer to upstream before investing in the shim. The `rv8` branch of `softwarecorporation/servo` is 3,935 commits behind upstream.
- Add one cross-platform boot benchmark once page scripts can touch the DOM.
