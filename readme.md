# RV8

A standalone browser-engine repo for Soliloquy and Roverite, combining Servo rendering with V8 JavaScript execution.

## Related repos

| Repo | Role |
|------|------|
| **this repo** (`softwarecorporation/rv8`) | Canonical browser engine: multi-process IPC, Servo embed, V8, storage, extensions, `viewportd` |
| [`atechnology-company/soliloquy`](https://github.com/atechnology-company/soliloquy) | Appliance runtime; in-tree `src/rv8` stays aligned with this repo |
| `roverite` | Desktop app shell (`src/bin/roverite.rs`) |

`atechnology-company/rover` is archived (single-process engine + `rover-proto` contracts); its useful ideas are covered by the RV8 engine + `ipc/messages.rs`.

## Architecture

RV8 uses a Chrome-like multi-process architecture:

```
┌─────────────────────────────────────────────────────────┐
│                   Browser Process                       │
│  • Tab Management    • Navigation    • Process Control  │
│  • Extension Runtime   • WebExtensions API adapter      │
├─────────────────────────────────────────────────────────┤
│                    IPC Channels                         │
├─────────────────────────────────────────────────────────┤
│  ┌──────────────────┐  ┌──────────────────────────────┐│
│  │ Renderer Process │  │           GPU Process        ││
│  │ (per tab)        │  │         (Compositor)         ││
│  │ • HTML/CSS Parse │  │  • Layer Compositing         ││
│  │ • Layout         │  │  • Hardware Acceleration     ││
│  │ • V8 JavaScript  │  └──────────────────────────────┘│
│  └──────────────────┘                                   │
│  ┌──────────────────────────────────────────────────┐  │
│  │              Network Process                      │  │
│  │         • HTTP/HTTPS • Caching • Cookies          │  │
│  └──────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
```

## Status

What works today, checked on macOS:

The eight completion gates for Rover's use of RV8, with which ones pass and what each still needs, are in [docs/rover-gates.md](docs/rover-gates.md).

- Servo parses, lays out and paints static pages through the `servo-render` feature. `viewportd` returns frames and page metadata for local and remote pages.
- V8 compiles classic scripts and links static JavaScript modules in the page realm. Servo fetches dependencies. Dynamic imports, import attributes and `import.meta` remain incomplete. Generated DOM bindings still use the fork's JSAPI calling convention. Run `cargo test --features servo-render servo_v8_linking_smoke` to check page execution, an inline module and native event dispatch. See [conformance](conformance/readme.md) for Web Platform Tests and DOM benchmarks.
- A page script can create an element and attach it to the document, and the element appears in the rendered frame. `page_script_created_element_renders` checks it.
- The host can read live state from a page. An element's size and text come from the page's own script context and follow its current layout. `embedder_reads_live_dom` checks that a size read from the host matches the frame before and after the host changes the page's style.
- `navigate` returns an error when a page load never finishes, and the first frame follows the load without a fixed wait. A page can be loaded after a failed navigation. `navigation_reports_failure_and_frames_arrive_quickly` checks all three.
- A real click and real key presses reach a page. Its own `mousedown`, `click` and `keydown` listeners run, a click focuses an input, and keys type into it. `real_input_reaches_the_page` checks it.
- The host can read a page as data. `ServoRenderer::read_page` and the `READ` command of `viewportd` list each control and heading with its role, its name and its rectangle. `page_read_matches_the_frame` checks that the rectangles match the rendered frame.
- Several tabs can be open at once in one `ServoRenderer`, and they share the engine's cookies. `tabs_keep_sign_in_in_each_tab` signs in on one tab, opens two more, and finds each of them signed in.
- Every script the host evaluates runs in the page. `typeof window`, `location.href` and a page read through Rover's own page-reading script come from the page itself.
- The host has a script world of its own on a page. `ServoRenderer::evaluate_in_host_world` runs a script that uses the page and stores values the page cannot see.
- A script that fails tells the host its reason, and a page that holds an iframe is read as itself.
- All 29 acceptance tests of Rover's browser automation pass on RV8, and so does a test of RV8's own that text meant for a field whose click moves the focus does not reach the other field. `conformance/readme.md` says how to run the suite and what the engine lacks.
- A new navigation takes the place of one that is still pending, in the same webview. `a_new_navigation_replaces_a_pending_one` checks that a page loads while a navigation to a server that never answers is pending.
- A key or a click is answered after the page has handled it, so the page can be read right after a key and shows its effect. A choice takes a letter typed into it, and an event handler written in a page, such as the `onclick` of a button, runs.
- A crashed or hung page does not take the host down. `viewportd` runs the engine in a process of its own. It reports a load that does not finish, keeps answering other commands while a load is pending, and a crashed engine ends only that process. `tests/viewportd_tests.rs` checks a server that never answers, a page stuck in script, and a crash.
- Storage, cookies, IndexedDB, networking, extensions and the optimization modules have unit tests, and `cargo test` passes with the default features.

What does not work yet:

- The DOM is exercised only as far as creating and appending an element, reading attributes such as `id` and `textContent`, reading a collection by number, changing a style, measuring layout, and running mouse and key listeners on one page. Other web APIs, including other events, timers, `fetch` and storage, are untested. [TODO.md](TODO.md) lists what is missing.
- Page script reads collections, the options of a select, `location` and a style by its name. It cannot read what a page lists with timers yet, and `fetch`, storage and events other than mouse and key events are untested.
- Interface names such as `HTMLElement` are not resolved on the page's global object, so `instanceof` checks against them fail in page script, and `new MouseEvent('click')` fails with `MouseEvent is not a constructor`.
- After a page is stuck in script, a later navigation in the same `viewportd` process does not complete. The host must quit that daemon and start another. A server that never answers does not have this problem: the next navigation loads in the same daemon.
- Tabs of one `ServoRenderer` share cookies and storage only inside that process: nothing is saved to disk when it ends. The multi-process tab model does not open a tab on macOS, and the `single-process` feature has no effect.
- Uncaught page-script errors are printed to stdout, which is also the frame channel of `viewportd`.

## `viewportd` (host embed protocol)

Roverite and other GPUI shells spawn `viewportd` as a subprocess to avoid linking Servo into the UI crate.

```bash
cargo build -p rv8 --bin viewportd
RV8_VIEWPORT_WIDTH=1280 RV8_VIEWPORT_HEIGHT=800 ./target/debug/viewportd
```

**Stdin (line-based):**

| Command | Example |
|---------|---------|
| Navigate | `NAV https://example.com/` |
| Resize | `SIZE 1280 800` |
| Scroll | `SCROLL 0.0 120.0` (device pixels; positive `y` reveals content below) |
| Read the page | `READ` (waits for a pending load first) |
| End as a crashed page does | `CRASH` (exit code 1) |
| Quit | `QUIT` |

**Stdout:** `RV8M` metadata (title/url) and `RV8F` frames arrive independently. A frame has a 24-byte header, `RV8F`, a `u64` generation, `u32` width, `u32` height and `u32` byte length, all little-endian, followed by the pixels. Pixel bytes are in BGRA order on macOS: a page colour of `#0b5fff` comes back as `(255, 95, 11, 255)`. A failure, such as a load that did not finish within its limit, is `RV8E`, a `u32` byte length and UTF-8 text. A load has 60 seconds to finish unless `RV8_LOAD_TIMEOUT_SECS` says otherwise. A page read, which answers `READ`, is `RV8J`, a `u32` byte length and UTF-8 JSON: the title, the viewport and a list of the controls and headings drawn in it, each with a `role`, a `name`, a `tag`, a rectangle `x`, `y`, `width` and `height` in CSS pixels, and a `path` from the body to the element.

The daemon can publish the first document frame while images are still loading. Static pages do not send periodic frames. Keep reading stdout, because the daemon blocks when its output is not drained. See `src/bin/viewportd.rs` and `servo_embed/viewport.rs`.

Product-side clients should stay thin (`roverite`); engine behavior, extensions, and polyfills belong here in `rv8`.

## Quick Start

Initialize the Servo submodule with `git submodule update --init --recursive`. On a developer machine, point the `SOLILOQUY_*` data directories at writable folders as described in [AGENTS.md](AGENTS.md).

```bash
# Build
cargo build

# Build with Servo rendering
cargo build --features servo-render

# Run. This starts the multi-process browser process.
cargo run -- https://example.com
```

`--features single-process` currently has no effect, and the multi-process browser cannot open a tab on macOS.

## Structure

```
.
├── lib.rs              # Library entry
├── main.rs             # Binary entry (multi-process)
├── core/               # Browser process
│   ├── browser.rs      # Main browser coordinator
│   ├── tab.rs          # Tab management
│   ├── config.rs       # Configuration
│   └── process_manager.rs # Child process spawning
├── extensions/         # WebExtensions API adapter
├── renderer/           # Renderer process (Servo-based)
├── js/                 # JavaScript engine (V8)
├── compositor/         # GPU compositing
├── networking/         # Network stack
├── storage/            # sled persistence (cookies, session, profile)
├── ipc/                # Inter-process communication
└── optimizations/      # Performance tuning
    ├── flags.rs        # Chrome-like optimization flags
    ├── monitor.rs      # Performance monitoring
    └── preload.rs      # Resource prefetching
```

## Storage

Persistent browser state lives under the profile directory in `storage.sled` (sled-backed). Incognito mode uses in-memory stores only.

| Subsystem | Module | Notes |
|-----------|--------|-------|
| Profile metadata | `storage/profile.rs` | Profile id and meta tree |
| Cookies | `storage/cookie.rs` | `CookieJar` with insert/get/replace |
| Session | `storage/session.rs` | Tab snapshots per profile |

Profile paths are defined in `core/config.rs` (`BrowserDataDirs`); see [AGENTS.md](./AGENTS.md) for env vars and defaults.

```rust
use rv8::StorageManager;
use std::path::Path;

let storage = StorageManager::open(Path::new("/var/lib/soliloquy/browser/profiles/default"), false)?;
storage.cookies.insert(cookie)?;
storage.flush().await;
```

Product adapters and sync protocols live outside this engine repo; the RV8 engine exposes the extension and browser APIs consumed by Roverite and Soliloquy.

## Integrates with the Plates ecosystem (optional)

## 4 different views
- Arc
- Chrome/Standard
- Minimal
- and our own take on the browser
