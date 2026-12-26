RV8 passed all eight Rover integration gates on macOS. These checks cover the work Rover asks the browser to do. Run the [Web Platform Tests](../conformance/readme.md#run-static-web-platform-tests) separately to check browser compatibility.

## 1. Build and render with Servo: done

RV8 builds with `servo-render`. `servo_v8_linking_smoke` proves that Servo paints visible content and V8 runs JavaScript. Every script the host evaluates runs in the page, so the title, the ready state and the address it reads come from the page itself.

Servo sets its options once per process. Each test that starts Servo needs its own process. Running `cargo test --features servo-render` in one process fails with `Already initialized`.

## 2. Read live layout: done

`page_script_created_element_renders` shows that a page script can create an element and make it appear in the frame. In `embedder_reads_live_dom`, the host changes the element’s style. Its measured height drops from 160 to 80 pixels, and the box shrinks in the frame.

A script that fails now tells the host its reason, such as `nosuchFunction is not defined`. Before, a failed evaluation gave no reason.

On [RV8 f779683](https://github.com/softwarecorporation/rv8/commit/f7796830df9af74c7782999700219488b2376740), a script in a local HTTP page created a button and checked `instanceof HTMLElement` and `instanceof HTMLButtonElement`. It set and read the button's width, dispatched a `MouseEvent`, read back a `localStorage` value and fetched a same-origin response from a timer. `servo_v8_linking_smoke` checks event construction and dispatch. `page_script_reads_a_collection_by_number` checks indexed DOM access.

## 3. Report stalled loads and show the first frame: done

`navigation_reports_failure_and_frames_arrive_quickly` sets a one-second timeout for a server that never answers. It checks that RV8 reports an error and then renders another page. The first frame no longer waits a fixed 3.5 seconds. It arrived in under a second on this Mac. The test requires less than three seconds.

A new navigation takes the place of one that is still pending, in the same webview. `a_new_navigation_replaces_a_pending_one` loads a page while a navigation to a server that never answers is pending. The page finds what the page before it kept in the session storage of the webview, and it loads in under a second on this Mac. The history of the view keeps the pages it showed: after a load that times out, another page loads and the history holds two entries.

The fork of Servo used to drop a new navigation while the same webview had a load pending, and RV8 made a new webview for the next load, which discarded the page that was on screen.

## 4. Deliver real clicks and keystrokes: done

`real_input_reaches_the_page` checks that the page’s own mouse listeners receive a click at the expected coordinates. A second click focuses a field. The page receives both key events and the field reads `hi`. Rover's `a_real_click_is_a_trusted_event` checks that the page receives a trusted click.

## 5. Match a structured snapshot to the frame: done

`page_read_matches_the_frame` reads a page with a link, a button and a text field. Each comes back with its role, its name and its rectangle, and pixels inside each rectangle have the page’s colours. The `READ` command of `viewportd` returns the same read as JSON, and `tests/viewportd_tests.rs` checks it.

When a click starts a top-level navigation, `READ` can return `RV8E` with `page read: a load is pending`. Retry the read after the destination loads. Do not replay the click: it may already have submitted a form. The daemon test holds the response open, checks that no snapshot of the outgoing page arrives, then verifies the destination on the next read.

The read comes from a script that runs in the page. It covers links, buttons, text fields, check boxes, radio buttons, select menus, images and headings. It leaves out an element outside the viewport, and it does not check that another element is drawn on top of one. Rover’s own page-reading script also runs on RV8, and it returns each control with the address of its page.

## 6. Keep users signed in across tabs: done

`tabs_keep_sign_in_in_each_tab` opens three tabs at once. A page in the first one sets a sign-in cookie, and a page in each of the other two shows that the cookie arrived. The first tab keeps its own page while the others are open.

This test uses three webviews in one renderer. Cookies and storage live in memory only. The test does not cover sharing a sign-in across renderer processes or restarts.

## 7. Protect Rover from page failures: done

`viewportd` runs the engine in a process of its own, and three tests in `tests/viewportd_tests.rs` check what a host can count on.

The host also has a script world of its own on a page. `ServoRenderer::evaluate_in_host_world` runs a script there. The script uses the objects of the page and has a `window` of the world’s own: what it stores on that window stays out of the page, and what the page stored on its window is not found there. The page reading of Rover runs in that world. `host_script_world_is_its_own` checks it, and that a page with an iframe is read as itself.

A server that never answers: `viewportd` reports the failed load within its limit, answers other commands meanwhile, and loads the next page in the same process.

A page whose script never ends: `viewportd` reports the failed load, refuses a page read at once, and still quits when asked. The next page does not load in that process, so the host quits it and starts another.

A crash: the engine ends the process with exit code 1, and a new process that the host starts draws a page.

A load has 60 seconds to finish by default. The host can set `RV8_LOAD_TIMEOUT_SECS` to change that.

## 8. Pass Rover’s WebKit acceptance suite: done

The count depends on the adjacent Rover checkout. The original run against Rover's private main at `cfcbf35` passed 29 shared tests plus RV8's `rv8_replacement_stays_in_the_clicked_field` check. The local Rover checkout used for RV8 `f779683` passed 31 shared tests plus that same RV8 check. It included two unpublished checks for compact observations and approval after a form changes.

The [runner](../conformance/readme.md#run) drives `rv8-conformance-renderer`. Rover reads each page in the host's script world. The runner starts a separate renderer per tab, so these tests do not verify the shared cookies in gate 6.

Rover’s page-reading script runs on RV8 since page script can read an item of a collection by its number. Five defects kept pages from being read, and each has a check in the tests above or in the page: a DOM proxy did not answer page script, the members of `location` were lost, a method called with fewer arguments than it has optional parameters read past its arguments, the embedder answered some scripts away from the page, and the shim gave a new interface object its `name` and `length` with an assignment, which called a setter on a prototype of the page, so the first use of an interface such as the options of a select failed.

Five defects stopped tests that pass now.

- The style threads of Servo read the slots of one DOM from several threads at once, and a slot that was borrowed failed on one load in eight. The style threads stopped and the load never finished. A slot is read in place now, and 40 loads in a row finished in about 0.65 seconds each.
- A choice had no keyboard. A letter typed into a focused choice now chooses the first option after the chosen one whose label starts with the letters typed within a second, and an arrow key, Home or End chooses an enabled option beside the chosen one.
- An event handler written in a page, such as the `onclick` of a button, was never compiled, and a page that removed a dialog about cookies with one stayed covered. The handler runs now, with the document, the form and the element in scope of its body.
- A key or a click was answered before the page handled it. The page was read before the key arrived, a second key was sent for the same purpose, and the count of keys changed from one run to the next. The renderer now answers an input event only after Servo reports that the page handled it, and asks for a frame first, so a key takes about 10 milliseconds.
- Page script that added a listener to the window reached a stand-in that kept the listeners in a list no event read. The listener is the real one now and the `load` and `click` events reach it.

A page read of 260 controls took over 30 seconds and timed out. It takes about 2 seconds now: the shim keeps an index from each object of the engine to its handle, where each native call walked a list.

`a_field_is_emptied_before_it_is_given_new_text` counts 15 keys, as Rover’s test expects since its private main at `cfcbf35`: twelve keys type the first name and three the second, over the whole text of the field. A script of the host watches the click and selects the whole text when the click reached the field and the field kept the focus. An empty text deletes the selection with one key, and a field whose click moves the focus to another field is given nothing. Where WebKit leaves the caret after a click no longer matters, so the engine does not copy the text metrics of WebKit.

`rv8_replacement_stays_in_the_clicked_field` checks this on a page with a text area, a field for an address, a field for a number and a field whose click moves the focus to the text area. The text meant for the last field does not reach the text area. When the runner was made to ignore the refusal, the test failed with `control 0 holds "wrong" instead of ""`.

`a_form_is_filled_in_with_real_keys_and_sent_after_the_user_approves` passes now. Setting a member of `location` used to lead the shim back to the same setter until the stack was full. The shim calls the setter that the binding reads the member through, and `page_script_sets_the_hash_of_its_location` sends a form like the one of the suite and reads the hash back.

Three tests load a page from a small server of the suite or wait for a page under load. They failed in some earlier runs of the suite on a Mac that was running other builds, and passed alone afterwards. Each server gives a connection 200 milliseconds to carry its request. Both runs that passed every test were made while other threads were building.

The harness gives every tab a process of its own, so tabs share no state in the suite. RV8 itself keeps a sign-in across tabs of one renderer, as gate 6 shows.
