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
   - It proves that Servo loads, lays out and paints a `data:` page and that V8 evaluates scripts.
   - Its `document.readyState`, `document.title` and `location.href` checks are answered by the embedder's snapshot bridge (`soliloquy_bridge.rs` in the Servo fork), not by the page's script context.
   - `data_page_renders_with_layout` does not exist, and `engine_uses_configured_viewport` compiles only without `servo-render`.
   - Servo starts once per process, so each test that starts Servo needs its own process.
   - Add a gate in which a page script creates an element and the element appears in the frame. That is the first proof of DOM bindings.
5. Keep process boundaries boring: browser owns tabs, storage, policy, and renderer lifecycle; renderer owns page execution and pixels.
6. Do not add `mono-protocol`, sync envelopes, mesh, gateway, device trust, or 2FA flows here.

## Next work

- Make DOM bindings reach page scripts. This comes before other engine work, because a page's script context has no `document` today.
  - The window's attribute list, which includes `document`, reaches `define_guarded_properties` (`third_party/servo/components/script_bindings/interface.rs`). It calls `define_properties` in the V8 shim (`third_party/servo/support/js_stub/src/lib.rs`), which returns success without defining anything.
  - Methods become plain objects instead of functions (`js_new_function` in `third_party/servo/support/js_stub/src/v8_glue.rs`), stored where page scripts cannot see them.
  - The native getter, method and setter dispatch functions in `v8_glue.rs` return false without calling the generated code.
  - The shim never calls the global object's resolve hook, and the pinned `rusty_v8` has no named-property interceptor, so interface names need another route, such as defining them eagerly.
- Run each Servo test in its own process, and fix `test_servo_host_navigate`, which passes without running its check.
- Fix the multi-process renderer spawn on macOS, and wire up or remove the `single-process` feature.
- Decide whether to move the Servo fork closer to upstream before investing in the shim. The `rv8` branch of `softwarecorporation/servo` is 3,935 commits behind upstream.
- Add one cross-platform boot benchmark once page scripts can touch the DOM.
