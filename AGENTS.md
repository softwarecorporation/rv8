# RV8 contributor guide

RV8 is a multi-process browser **engine** (Servo rendering + V8 JS through `js_stub`; no SpiderMonkey/mozjs). Like an AOSP base platform crate: storage, IPC, renderer, networking, extensions.

## Build and test

Two sibling checkouts are needed. CI (`.github/workflows/ci.yml`) sets up both.

- The Servo submodule `third_party/servo`, pinned to a commit of the `rover-gates` branch of `softwarecorporation/servo`. That branch adds the V8 binding bridge to the `rv8` branch: `git submodule update --init third_party/servo`.
- A crepuscularity checkout at `../crepuscularity`, at commit `9f211477389c2bff4ad56639eb5646ba313015d7`. RV8 depends on `crepuscularity-gpui` by path. The crate is optional and is only compiled with the `chrome` feature, but cargo still loads its manifest, so `Cargo.lock` resolves only with that commit beside the checkout.

```bash
cargo build
cargo test
cargo build --features servo-render
cargo test --features servo-render servo_v8_linking_smoke
```

On a developer machine, point the data directories at a writable folder first. The defaults are appliance paths (`/var/lib/soliloquy/...`), and the browser process otherwise logs `Failed to init storage: Permission denied` and keeps running:

```bash
export SOLILOQUY_PROFILE_DIR=/tmp/rv8/profiles/default SOLILOQUY_CACHE_DIR=/tmp/rv8/cache
export SOLILOQUY_DOWNLOADS_DIR=/tmp/rv8/downloads SOLILOQUY_STATE_DIR=/tmp/rv8/state
export SOLILOQUY_LOG_DIR=/tmp/rv8/logs SOLILOQUY_TERMINAL_STATE_DIR=/tmp/rv8/terminal
cargo run -- https://example.com
```

Limits to know when testing:

- Servo initialises its options once per process. `cargo test --features servo-render` fails when run as one process, with `Already initialized` in `third_party/servo/components/config/opts.rs`. Run each test that starts Servo in its own process. CI runs only `servo_v8_linking_smoke`.
- `navigate` in `servo_embed/servo_renderer.rs` waits for the load to finish, for `RV8_LOAD_TIMEOUT_SECS` seconds (60 by default, 15 in tests), then for a frame. A new navigation takes the place of one that is still pending, in the same webview. After a load that times out, a script on the page is refused at once until the next navigation, with `the last load did not finish`.
- A key or a click is answered after the page has handled it. `wait_for_input` in `servo_embed/servo_renderer.rs` asks for a frame and then waits for the report of Servo, so a page read right after a key shows what the key did. A page that does not handle the event within 3 seconds is left be.
- `ServoRenderer::evaluate_in_host_world` runs a script in the world of the host of a page: it uses the page and has a `window` where the page cannot see what it stores. Names that start with `__rv8_` and `eval` are not found in that scope, because the engine uses them around the script.
- Rover's acceptance tests run from a crate of RV8's own: `cargo build --manifest-path conformance/runner/Cargo.toml` and then `target/debug/rv8-conformance`. It needs a checkout of Rover beside RV8 as `../rover`, from Rover's private main at `cfcbf35` on, and the binary `rv8-conformance-renderer`, which is built with `servo-render`. The two are built apart because Rover's browser automation and Servo need different versions of one crate.
- A page read (`read_page` in `servo_embed/servo_renderer.rs`, the script in `servo_embed/page_read.rs`) runs in the page's own script context. Use only DOM features that a test has shown to work there, and add a check to the nearest test when one more is needed.
- `viewportd` polls a navigation between commands: `start_navigation` and `poll_navigation` in `servo_embed/servo_renderer.rs`. Report a failure to the host with an `RV8E` record, never only to stderr. A script cannot run on a page whose load is pending or did not finish: `read_page` and the script calls say so at once instead of waiting.
- Tabs of one `ServoRenderer` share the engine's cookies and storage, which live in memory only. `open_tab` returns a tab number, 0 is the first tab, and `navigate_tab`, `evaluate_in_tab` and `close_tab` take one.
- Input reaches a page through other threads. After `handle_mouse_click_at`, `handle_mouse_move` or `handle_key_press` in `servo_embed/servo_renderer.rs`, keep pumping the event loop until the page shows the effect. `wait_for_page_value` in that file does this for a script's result.
- A test that starts Servo in a child process must check that the child ran its check. A filter that matches no test exits successfully, and `module_path!` includes the crate name while test names do not. Use `harness_test_name` in `servo_embed/servo_renderer.rs`, and have the child print a marker before it exits.
- The `single-process` feature is declared but nothing reads it. `cargo run --features single-process -- URL` starts the multi-process manager, the same as the default build.
- On macOS the multi-process manager cannot open a tab. `spawn_renderer_process` in `core/process_manager.rs` rejects the dotted IPC server name with `Failed to open new tab: Invalid server name`.
- CI does not build the `chrome` feature or the `roverite` binary.

## Profile paths (`core/config.rs`)

Writable state is isolated from the read-only host image via `BrowserDataDirs`:

| Field | Env override | Default (appliance) |
|-------|----------------|---------------------|
| `profile_dir` | `SOLILOQUY_PROFILE_DIR` | `/var/lib/soliloquy/browser/profiles/default` |
| `cache_dir` | `SOLILOQUY_CACHE_DIR` | `/var/lib/soliloquy/browser/cache` |
| `downloads_dir` | `SOLILOQUY_DOWNLOADS_DIR` | `/var/lib/soliloquy/browser/downloads` |
| `state_dir` | `SOLILOQUY_STATE_DIR` | `/var/lib/soliloquy/browser/state` |
| `logs_dir` | `SOLILOQUY_LOG_DIR` | `/var/lib/soliloquy/browser/logs` |
| `terminal_state_dir` | `SOLILOQUY_TERMINAL_STATE_DIR` | `/var/lib/soliloquy/browser/terminal` |

`BrowserConfig::user_data_dir` mirrors `profile_dir`. Persistent storage opens `{profile_dir}/storage.sled` unless `incognito` is true (in-memory only).

## Architecture (high level)

```
main.rs          → process dispatch (browser / renderer / gpu / network / utility)
core/            → Browser, tabs, config, process manager
extensions/      → WebExtensions API adapter (runtime, tabs, storage, scripting, DNR, ...)
storage/         → sled-backed cookies, session, profile meta
networking/      → NetworkManager (reqwest wiring TODO)
servo_embed/     → DOM/parser/embedder stubs
renderer/        → renderer subprocess
compositor/      → GPU process stubs
js/              → V8 engine wrapper
ipc/             → ipc-channel messages
```

## Boundaries

- No sync envelopes, device trust, or 2FA flows.
- Product shells live in the Roverite apps; engine behavior and polyfills belong here in `rv8`.
- Never push to upstream `servo/servo`; use the `softwarecorporation/servo` fork for RV8 Servo work.

## Code style

- Match existing module layout and `Result<_, String>` at browser boundaries; use `StorageError` inside `storage/`.
- Prefer minimal, focused diffs; no drive-by refactors.
- Run `cargo test` and `cargo build` before opening a PR.

## Related repos

- **roverite** — desktop app shell (previously rover)
- **soliloquy** — appliance runtime; consumes this RV8 engine checkout
