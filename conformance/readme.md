# Rover's browser-automation conformance suite on RV8

Rover's browser automation holds tests that any engine must pass. They are
`conformance::tests::<E>()` in `rover_browser_agent`, and RV8 runs them with
two programs that exchange JSON lines:

- `conformance/renderer` builds `rv8-conformance-renderer`, a binary of RV8
  built with `servo-render`. It holds the engine and runs one request per line.
- `conformance/runner` is a crate of its own, `rv8-conformance`. It implements
  `PageEngine` and `ConformanceEngine` for RV8, and calls `conformance::run`.

Two programs are needed because Rover's browser automation and Servo require
different versions of one crate, so they cannot share a dependency graph.

## Run

A checkout of Rover must sit beside the RV8 checkout, as `../rover`. Servo
starts once per process, so every tab is a process of its own and tabs share
no state. Each tab is 800 by 600.

```bash
cargo build --features servo-render --bin rv8-conformance-renderer
cargo build --manifest-path conformance/runner/Cargo.toml
target/debug/rv8-conformance
```

The runner prints one line per test, `pass` or `fail` with the reason, and
exits with 0 only when every test passed. Give it one test's name to see the
test's own output.

## What the engine still lacks

Twenty-eight of the 29 tests pass today. The runner reads a page with
Rover's own page-reading script, which runs in the world of the host and
finishes on RV8. The engine still lacks:

- constructors such as `Event`, which page script needs to dispatch an
  event.

The runner gives a field new text by clicking it, selecting its whole text
and typing over the selection, so that nothing depends on where a click
leaves the caret. `a_field_is_emptied_before_it_is_given_new_text` counts
15 keys on RV8 and expects 28, the delete keys of WebKit. It passes once
the engine of WebKit selects the whole text too and the test counts 15.

A choice takes a letter typed into it, a handler written in a page runs,
page script can set a member of `location`, and a key or a click is
answered after the page has handled it.

`docs/rover-gates.md` lists what each of the other failures stops at.
