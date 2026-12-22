RV8 has passed 7 of 8 gates on this Mac. The eighth gate is not met: 23 of Rover’s 29 acceptance tests pass on RV8, and six fail.

## 1. Build and render with Servo: done

RV8 builds with `servo-render`. `servo_v8_linking_smoke` proves that Servo paints visible content and V8 runs JavaScript. Every script the host evaluates runs in the page, so the title, the ready state and the address it reads come from the page itself.

Servo sets its options once per process. Each test that starts Servo needs its own process. Running `cargo test --features servo-render` in one process fails with `Already initialized`.

## 2. Read live layout: done

`page_script_created_element_renders` shows that a page script can create an element and make it appear in the frame. In `embedder_reads_live_dom`, the host changes the element’s style. Its measured height drops from 160 to 80 pixels, and the box shrinks in the frame.

A script that fails now tells the host its reason, such as `nosuchFunction is not defined`. Before, a failed evaluation gave no reason.

Many page scripts still fail. The page cannot resolve `HTMLElement` or construct a `MouseEvent`. Page script reads an item of a collection by its number, the length of a `querySelectorAll` result, `location` and a style by its name, and it sets a style by its name. `page_script_reads_a_collection_by_number` checks them. Timers, `fetch` and storage remain untested from page scripts. RV8 logs an error if it cannot inject the embedder’s polyfills.

## 3. Report stalled loads and show the first frame: done

`navigation_reports_failure_and_frames_arrive_quickly` sets a one-second timeout for a server that never answers. It checks that RV8 reports an error and then renders another page. The first frame no longer waits a fixed 3.5 seconds. It arrived in under a second on this Mac. The test requires less than three seconds.

Servo drops a new navigation while the same webview has a load pending. After a timeout, RV8 creates a new webview for the next load. This discards the page that was on screen.

## 4. Deliver real clicks and keystrokes: done

`real_input_reaches_the_page` checks that the page’s own mouse listeners receive a click at the expected coordinates. A second click focuses a field. The page receives both key events and the field reads `hi`. Rover still needs to verify that the page treats the click as trusted.

## 5. Match a structured snapshot to the frame: done

`page_read_matches_the_frame` reads a page with a link, a button and a text field. Each comes back with its role, its name and its rectangle, and pixels inside each rectangle have the page’s colours. The `READ` command of `viewportd` returns the same read as JSON, and `tests/viewportd_tests.rs` checks it.

The read comes from a script that runs in the page. It covers links, buttons, text fields, check boxes, radio buttons, select menus, images and headings. It leaves out an element outside the viewport, and it does not check that another element is drawn on top of one. Rover’s own page-reading script also runs on RV8, and it returns each control with the address of its page.

## 6. Keep users signed in across tabs: done

`tabs_keep_sign_in_in_each_tab` opens three tabs at once. A page in the first one sets a sign-in cookie, and a page in each of the other two shows that the cookie arrived. The first tab keeps its own page while the others are open.

Cookies and storage of a renderer live in memory only. A sign-in does not survive the end of the process, and RV8’s multi-process manager still cannot open a tab on macOS.

## 7. Protect Rover from page failures: done

`viewportd` runs the engine in a process of its own, and three tests in `tests/viewportd_tests.rs` check what a host can count on.

The host also has a script world of its own on a page. `ServoRenderer::evaluate_in_host_world` runs a script there. The script uses the objects of the page and has a `window` of the world’s own: what it stores on that window stays out of the page, and what the page stored on its window is not found there. The page reading of Rover runs in that world. `host_script_world_is_its_own` checks it, and that a page with an iframe is read as itself.

A server that never answers: `viewportd` reports the failed load within its limit, answers other commands meanwhile, and loads the next page in the same process.

A page whose script never ends: `viewportd` reports the failed load, refuses a page read at once, and still quits when asked. The next page does not load in that process, so the host quits it and starts another.

A crash: the engine ends the process with exit code 1, and a new process that the host starts draws a page.

A load has 60 seconds to finish by default. The host can set `RV8_LOAD_TIMEOUT_SECS` to change that.

## 8. Pass Rover’s WebKit acceptance suite: not passed

Twenty-three of the 29 shared tests pass on RV8 today, and the other six fail. The page reading of the suite runs in the world of the host.

The suite runs on RV8 with `conformance/runner`, a crate of its own in the RV8 repository that drives `rv8-conformance-renderer`, a binary of RV8. `conformance/readme.md` says how to run it.

Rover’s page-reading script runs on RV8 since page script can read an item of a collection by its number. Five defects kept pages from being read, and each has a check in the tests above or in the page: a DOM proxy did not answer page script, the members of `location` were lost, a method called with fewer arguments than it has optional parameters read past its arguments, the embedder answered some scripts away from the page, and the shim gave a new interface object its `name` and `length` with an assignment, which called a setter on a prototype of the page, so the first use of an interface such as the options of a select failed.

The host has a script world of its own on a page now, which seven tests need, and a page that holds an iframe is read as itself. One test times out while it reads a page of 260 controls, and one reads a page before its late controls are listed. Two fail while a field or a choice is given text: the text arrives with line breaks, or a choice keeps its first option. Two stop at a dialog about cookies that the page shows, which RV8 does not report to the host.

The harness gives every tab a process of its own, so tabs share no state in the suite. RV8 itself keeps a sign-in across tabs of one renderer, as gate 6 shows.
