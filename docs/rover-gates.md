RV8 has passed 6 of 8 gates on this Mac. Before Rover can use it alongside WebKit, RV8 still needs protection from page crashes and hangs, and a pass on all 19 Rover acceptance tests.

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

## 7. Protect Rover from page failures: not started

`viewportd` runs the engine in a separate process. A test must crash a page and hang a page, then show that Rover stays responsive in both cases. A navigation timeout alone does not prove this.

## 8. Pass Rover’s WebKit acceptance suite: not started

RV8 must pass all 19 shared tests on this Mac. They check, for example, that actions stay on the right tab after tabs move, a repeated operation never clicks twice, and a form submits only after the user approves.
