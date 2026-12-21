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

Nine of the 22 tests pass today. The runner reads a page with Rover's own
page-reading script, which runs in the page's script context and finishes
on RV8. The engine still lacks:

- a script world of the host's own. Seven tests need it: four ask for it by
  name, and three read the page in that world before a control is opened;
- a read of the page itself, and not of its frame, when the page holds an
  iframe;
- constructors such as `Event`, which page script needs to dispatch an
  event.

`docs/rover-gates.md` lists what each of the other failures stops at.
