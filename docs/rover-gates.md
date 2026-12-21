RV8 has passed 7 of 8 gates on this Mac. The eighth gate is not met: two of Rover’s 19 acceptance tests pass on RV8, and 17 fail, most of them because the page-reading script of Rover’s browser automation does not finish on RV8.

## 1. Build and render with Servo: done

RV8 builds with `servo-render`. `servo_v8_linking_smoke` proves that Servo paints visible content and V8 runs JavaScript. The host supplies the title, ready state and URL from a saved snapshot. Those checks do not prove live page access.

Servo sets its options once per process. Each test that starts Servo needs its own process. Running `cargo test --features servo-render` in one process fails with `Already initialized`.

## 2. Read live layout: done

`page_script_created_element_renders` shows that a page script can create an element and make it appear in the frame. In `embedder_reads_live_dom`, the host changes the element’s style. Its measured height drops from 160 to 80 pixels, and the box shrinks in the frame.

Many page scripts still fail. The page cannot resolve `HTMLElement`, construct a `MouseEvent`, read `location` or get the length of a `querySelectorAll` result. Timers, `fetch` and storage remain untested from page scripts. RV8 logs an error if it cannot inject the embedder’s polyfills.

## 3. Report stalled loads and show the first frame: done

`navigation_reports_failure_and_frames_arrive_quickly` sets a one-second timeout for a server that never answers. It checks that RV8 reports an error and then renders another page. The first frame no longer waits a fixed 3.5 seconds. It arrived in under a second on this Mac. The test requires less than three seconds.

Servo drops a new navigation while the same webview has a load pending. After a timeout, RV8 creates a new webview for the next load. This discards the page that was on screen.

## 4. Deliver real clicks and keystrokes: done

`real_input_reaches_the_page` checks that the page’s own mouse listeners receive a click at the expected coordinates. A second click focuses a field. The page receives both key events and the field reads `hi`. Rover still needs to verify that the page treats the click as trusted.

## 5. Match a structured snapshot to the frame: done

`page_read_matches_the_frame` reads a page with a link, a button and a text field. Each comes back with its role, its name and its rectangle, and pixels inside each rectangle have the page’s colours. The `READ` command of `viewportd` returns the same read as JSON, and `tests/viewportd_tests.rs` checks it.

The read comes from a script that runs in the page. It covers links, buttons, text fields, check boxes, radio buttons, select menus, images and headings. It leaves out an element outside the viewport, and it does not check that another element is drawn on top of one. Rover’s own page-reading script has not run on RV8 yet.

## 6. Keep users signed in across tabs: done

`tabs_keep_sign_in_in_each_tab` opens three tabs at once. A page in the first one sets a sign-in cookie, and a page in each of the other two shows that the cookie arrived. The first tab keeps its own page while the others are open.

Cookies and storage of a renderer live in memory only. A sign-in does not survive the end of the process, and RV8’s multi-process manager still cannot open a tab on macOS.

## 7. Protect Rover from page failures: done

`viewportd` runs the engine in a process of its own, and three tests in `tests/viewportd_tests.rs` check what a host can count on.

A server that never answers: `viewportd` reports the failed load within its limit, answers other commands meanwhile, and loads the next page in the same process.

A page whose script never ends: `viewportd` reports the failed load, refuses a page read at once, and still quits when asked. The next page does not load in that process, so the host quits it and starts another.

A crash: the engine ends the process with exit code 1, and a new process that the host starts draws a page.

A load has 180 seconds to finish by default. The host can set `RV8_LOAD_TIMEOUT_SECS` to change that.

## 8. Pass Rover’s WebKit acceptance suite: not passed

Two of the 19 shared tests pass on RV8 today: `an_executor_used_on_its_own_thread_fails_instead_of_waiting` and `a_page_loads_while_the_host_keeps_drawing`. The other 17 fail.

The suite runs on RV8 with `conformance/runner`, a crate of its own in the RV8 repository that drives `rv8-conformance-renderer`, a binary of RV8. `conformance/readme.md` says how to run it.

Most tests fail before they check what they set out to. They start by reading the page with Rover’s page-reading script, which runs in the page and does not finish on RV8. The script walks the controls of a page through a collection, and an item of a collection cannot be read by its number on RV8 yet. Reading the `length` of a collection, `item`, `style`, `classList` and the reason a native refuses a value were made to work while this was found.

Three tests ask for a script world of the host’s own, which RV8 does not have. The other failures have not been traced past the page read.

The harness gives every tab a process of its own, so tabs share no state in the suite. RV8 itself keeps a sign-in across tabs of one renderer, as gate 6 shows.
