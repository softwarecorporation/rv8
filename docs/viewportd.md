# Embed RV8 through `viewportd`

`viewportd` runs a renderer in a child process. Use it when your host needs to survive a renderer crash. Rust apps that link the engine directly can use `ServoHost` instead.

```sh
cargo build --locked --features servo-render --bin viewportd
RV8_VIEWPORT_WIDTH=1280 RV8_VIEWPORT_HEIGHT=800 ./target/debug/viewportd
```

The example uses the default viewport size. Send one command per line on stdin and continuously drain binary stdout. The daemon can block if the host stops reading. Page dialogs use a separate channel.

## Commands

| Example | Effect |
| --- | --- |
| `NAV https://example.com/` | Start navigation. A new navigation replaces a pending one. |
| `SIZE 1280 800` | Resize the viewport. Repeating the same dimensions does not request a frame. |
| `SCROLL 0.0 120.0` | Scroll by device pixels. Positive `y` reveals content below. |
| `CLICK 120 80` | Click at device coordinates from the top left. |
| `READ` | Wait for a pending load and return a page read or an error. |
| `FIND word FWD` | Request a single-word search. `FINDSTOP` clears the reported search state. |
| `CRASH` | Simulate a crash by exiting with status 1. |
| `QUIT` | Exit normally. |

A load has 60 seconds to finish unless `RV8_LOAD_TIMEOUT_SECS` overrides it. A timed-out network request permits another navigation. If JavaScript stops responding, quit the daemon and start another.

`CLICK` waits up to three seconds for the page to acknowledge mouse-up. On timeout the daemon sends `RV8E` before answering a queued `READ`. The click can still take effect. Check the page before retrying.

`SIZE` waits up to 250 ms for a visible, loaded page to paint the new layout. On timeout the daemon reports `RV8E`, withholds old pixels and accepts more commands. A busy page can combine pending resizes.

## Output records

Each record starts with a four-byte ASCII tag. Integers are little-endian, lengths count bytes and strings use UTF-8. Metadata and frames arrive independently. The first frame can arrive before all images load. A static page does not send periodic frames.

| Tag | Fields after the tag, in order |
| --- | --- |
| `RV8F` | Generation `u64`, width `u32`, height `u32`, length `u32`, pixels. On macOS the bytes are BGRA: `#0b5fff` becomes `(255, 95, 11, 255)`. |
| `RV8M` | Generation `u64`, title length `u32`, URL length `u32`, title, URL. |
| `RV8J` | Length `u32`, page read as JSON. |
| `RV8E` | Length `u32`, error message. |
| `RV8I` | MIME type length `u32`, image length `u32`, low 32 bits of generation `u32`, MIME type, favicon bytes. |
| `RV8S` | Match count `u32`, active match `u32`. |
| `RV8L` | Length `u32`, hovered link URL. An empty string clears the link. |

## Page reads

`RV8J` contains `title`, viewport `width` and `height`, and up to 500 `items`. Each item includes `role`, `name`, `tag`, `path`, and a rectangle in CSS pixels (`x`, `y`, `width`, `height`). Reads follow open shadow roots and skip closed roots and hidden boxes. A path such as `section:1/#shadow-root/button:1` marks the boundary. Slotted controls keep their light DOM path and appear once.

Selects, radio buttons and checkboxes use `aria-labelledby`, `aria-label` or an associated label. A submit or reset input can use its value or its default label. An explicit empty value suppresses the default. An otherwise unnamed button or link can use the name of its only visible image.

A textarea contributes its placeholder instead of its draft. Reads omit fallback text in HTML editors and during `designMode`. Treat names as page-supplied data. Labels, placeholders, custom editors and slotted content can still contain private text.

See the [record writer](../src/bin/viewportd.rs), [viewport loop](../servo_embed/viewport.rs), [page reader](../servo_embed/page_read.rs) and [protocol tests](../tests/viewportd_tests.rs).
