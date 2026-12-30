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

## Review upstream Servo changes

Keep RV8 builds on their recorded fork pin. To review upstream work without
switching the renderer underneath a build, use a separate Git repository with
both histories. From the RV8 root, with a recent Git:

```sh
history=$(mktemp -d)/servo.git
git clone --bare --filter=blob:none https://github.com/softwarecorporation/servo.git "$history"
git -C "$history" fetch --filter=blob:none https://github.com/servo/servo.git refs/heads/main
python3 conformance/servo_intake.py "$history" "$(git rev-parse HEAD:third_party/servo)" FETCH_HEAD
```

The comparison runs offline. Record both commit IDs from the JSON so the review
can be repeated. `changed_overlap` lists paths both sides changed since their
common base. `touched_overlap` also includes non-merge edits later reverted.
Neither list predicts merge conflicts or catches dependencies across files.

Review a candidate's callers and tests before porting it. Keep upstream authorship
and the source commit, run relevant WPT and RV8 checks, then publish the tested
fork commit before updating the RV8 pin. Never push to `servo/servo`.

## Run

A checkout of Rover must sit beside the RV8 checkout, as `../rover`, from
Rover's private main at `cfcbf35` on, which gives `snapshot::selection_scripts`.
Servo starts once per process, so every tab is a process of its own and tabs share
no state. Each tab is 800 by 600.

Run both commands from the RV8 root. The runner looks for the renderer next
to its own executable. The two Cargo workspaces default to different target
directories, so use the same explicit directory for both.

```bash
cargo build --target-dir target --features servo-render --bin rv8-conformance-renderer &&
cargo run --target-dir target --manifest-path conformance/runner/Cargo.toml
```

The runner prints one line per test, `pass` or `fail` with the reason, and
exits with 0 only when every test passed. Give it one test's name to see the
test's own output.

## What the runner checks

The test count depends on the Rover checkout. RV8 adds its own check, whose
name starts with `rv8_`. The runner reads a page with Rover's own page-reading
script in the host's isolated world. These checks cover browser automation.
Use Web Platform Tests below for web API compatibility.

The runner gives a field new text as the engine of WebKit does. A script
of the host, `select.js` of Rover, watches the click and selects the whole
text of the field when the click reached it and the field kept the focus.
The text is typed over the selection, an empty text deletes the selection
with one key, and a field whose click moves the focus to another field is
given nothing. `rv8_replacement_stays_in_the_clicked_field` checks the three
on a page with a text area, a field for an address, a field for a number
and a field whose click moves the focus.

A choice takes a letter typed into it, a handler written in a page runs,
page script can set a member of `location`, and a key or a click is
answered after the page has handled it.

## Run static Web Platform Tests

`conformance/wpt.py` needs Python 3.9 or newer, the Servo submodule and an
existing `target/release/rv8-conformance-renderer` (override with `--renderer`). It does
not need Rover. Run the DOM, HTML and static module smoke pages or name individual
files relative to `third_party/servo/tests/wpt/tests/`:

```bash
cargo build --locked --release --features servo-render --bin rv8-conformance-renderer
python3 conformance/wpt.py
python3 conformance/wpt.py --dom-nodes --timeout 120
python3 conformance/wpt.py --ranges --timeout 120
python3 conformance/wpt.py --selection
python3 conformance/wpt.py --selection --reference chromium
python3 conformance/wpt.py --dialogs
python3 conformance/wpt.py --dialog-request-close
python3 conformance/wpt.py --templates
python3 conformance/wpt.py --templates --reference chromium
python3 conformance/wpt.py --cssom
python3 conformance/wpt.py --cssom --reference chromium
python3 conformance/wpt.py --animation-types --timeout 120
python3 conformance/wpt.py --animation-types --timeout 120 --reference firefox
python3 conformance/wpt.py --events
python3 conformance/wpt.py --handlers
python3 conformance/wpt.py --webidl
python3 conformance/wpt.py --webidl --reference chromium
python3 conformance/wpt.py --timeout 30 dom/nodes/Document-getElementById.html
python3 conformance/wpt.py webidl/ecmascript-binding/class-string-interface.any.html
python3 conformance/wpt.py --encoding
python3 conformance/wpt.py --encoding-streams
python3 conformance/wpt.py --structured-clone
python3 conformance/wpt.py --workers
python3 conformance/wpt.py --worker-microtasks
python3 conformance/wpt.py --module-metadata
python3 conformance/wpt.py --imports
python3 conformance/wpt.py --import-maps
python3 conformance/wpt.py --module-graphs
python3 conformance/wpt.py --timers
python3 conformance/wpt.py --offscreen --timeout 30
python3 conformance/wpt.py --messaging
python3 conformance/wpt.py --urls
python3 conformance/wpt.py --reflection --timeout 120
python3 conformance/wpt.py --search-params
python3 conformance/wpt.py --image-decode --timeout 60
python3 conformance/wpt.py --lazy-images --timeout 60
python3 conformance/wpt.py --speculative --timeout 45
python3 conformance/lazy_images.py
python3 conformance/wpt.py --response --timeout 15
for engine in chromium webkit firefox; do
    python3 conformance/wpt.py --response --timeout 15 --reference "$engine"
done
python3 -Bu conformance/wpt.py --collections
python3 -Bu conformance/wpt.py --storage-properties
python3 -Bu conformance/wpt.py --inputs
python3 -Bu conformance/wpt.py --typed-inputs
python3 -Bu conformance/wpt.py --user-validity
for engine in chromium firefox webkit; do
    python3 -Bu conformance/wpt.py --collections --reference "$engine"
    python3 -Bu conformance/wpt.py --storage-properties --reference "$engine"
done
python3 conformance/wpt.py --reference chromium encoding/encodeInto.any.html
```

`--ranges` runs 44,517 checks on 51 pages. It includes the smoke tests under
`dom/ranges/`, custom element constructors and insertion into shadow trees.
Two RV8 pages check attribute roots, live selection offsets and mutation
records when a child moves within its parent.

`--selection` runs 23,584 checks on 22 upstream pages outside the smoke
suite. The 15 numbered `addRange` pages check what happens when a script
adds a second range. Firefox differs on 784 assertions that expect the
second call to do nothing. RV8, Chromium and WebKit pass those assertions.
The suite also checks deletion and conversion to a string. The collapse pages exercise
both `collapse()` and `setPosition()`, including invalid offsets and nodes
outside the active document. The suite skips `collapse-45.html` because
`collapse-30.html` already runs those cases.

`--dialogs` runs 18 checks on ten pages, including queued close events and
state changes inside a `toggle` listener. The smoke suite also checks
programmatic `requestClose()` cancellation, return values, disconnected
dialogs and recursive calls. Use `--dialog-request-close` to run just those
78 checks on four pages. Neither suite simulates a trusted Escape key.

`--templates` runs 287 checks on 18 pages covering template contents, cloning,
adoption and serialization. The four document-brand assertions in
`template-contents-owner-document-type.html` expect `[object Document]`.
RV8 and Chromium 151 return `[object HTMLDocument]`. The suite reports these
failures separately from the smoke checks for direct fragment adoption.

`--module-metadata` runs the smoke checks for `import.meta`, late import maps
and top-level await in documents and workers. A later map can define `foo`
after `foo/bar` has resolved, but it cannot redirect that resolution through
`foo/`. Run `--imports`, `--import-maps` and `--module-graphs` separately for
broader coverage. The graph suite keeps two disputed error-ordering tests
visible: `choice-of-error-1.html` and `error-type-1.html`. RV8 and Firefox 153
reported the first failing dependency to finish in controlled runs. Chromium
151 passed both tests. See [WPT issue 53447](https://github.com/web-platform-tests/wpt/issues/53447).

`--animation-types` runs six upstream pages outside the smoke suite. They test
how each supported CSS property interpolates, adds and accumulates. The pages
detect properties at runtime, so compare matching test names across engines,
not pass percentages. The runner requires at least 1,332 reported subtests
across the six pages, checks each page separately and exits nonzero on failures.

Variable fonts add 25 checks to those pages in RV8. The smoke suite also runs
449 checks on ten pages for optical sizing, variation settings, font format
specifiers and interpolation. These checks do not compare rasterized glyphs.
Run `python3 conformance/wpt.py css/css-fonts/animations/font-variation-settings-composition.html`
separately: 43 assertions pass and 17 CSS animation composition assertions fail.

The smoke suite separately checks border-image width, slice and outset on five
pages (1,162 assertions) and corner radii on two pages (198 assertions). To
check composition, run the seven mixed pages too:

```sh
python3 conformance/wpt.py \
  css/css-backgrounds/animations/border-image-{width,slice,outset}-composition.html \
  css/css-backgrounds/animations/border-{top,bottom}-{left,right}-radius-composition.html
```

On these pages, all 252 `Web Animations:` assertions pass. The 187 failures
under `Compositing CSS Animations:` are a separate gap. The command reports
both groups and exits nonzero while either has failures.

The smoke suite checks interpolation of minimum and maximum widths and heights
and recalculation of `min-height` after a style change (1,466 assertions).
To check composition for those properties, run:

```sh
python3 conformance/wpt.py css/css-sizing/animation/{min,max}-{width,height}-composition.html
```

All 120 Web Animations assertions pass. CSS Animations passes 33 of 120, so
the command exits nonzero.

Use `--report` to compare two runs of the same suite by page and subtest name.
A completed run writes JSON even when tests fail. A rejected suite, such as
one with changed URL variants, leaves any previous report untouched. Use a
fresh directory for each pair and stop if either runner exits above 1:

```sh
reports=$(mktemp -d) &&
(python3 conformance/wpt.py --renderer "$BASELINE" --animation-types --report "$reports/before.json" || test "$?" -eq 1) &&
(python3 conformance/wpt.py --renderer "$CANDIDATE" --animation-types --report "$reports/after.json" || test "$?" -eq 1) &&
python3 conformance/compare_wpt.py "$reports/before.json" "$reports/after.json"
```

The comparison exits 0 for unchanged results or recoveries, 1 for regressions
or changes to the set of tests, and 2 for unusable reports such as timeouts or
duplicate names. An unchanged failure still fails the original suite.

`--image-decode` runs 581 checks on 41 pages. They cover `img.decode()`
promises, attachment, cached and lazy loads, `<picture>` mutations, `srcset`
parsing, adoption, replacement after a bad URL or during `load`, reselection on
resize and density-corrected dimensions. They do not measure how much
decoding happens without a request.

`--lazy-images` runs 31 checks on 11 pages, including offscreen and hidden
images, changing sources, base URLs and switching from lazy to eager loading.
`lazy_images.py` counts loopback HTTP requests, so a speculative download
fails the check even if the engine delays its `load` event until scrolling.
It also holds a script response until the scanner requests the selected
`<picture>` source, then checks the loaded image and counts every image GET.

`--speculative` runs 16 upstream page-load tests for images, `<picture>`,
inert templates and declarative shadow roots. The fixture delays a script
by 1.5 seconds and records which requests reached the server. The runner
checks the frame, blocker and result requests, including the control frame
where the test supplies one. An empty result from a missing frame cannot pass.

The runner serves the vendored files on `127.0.0.1` and starts a fresh RV8
renderer per page. It sets `HOST_FILE` only for these renderers so `localhost`
connects to the IPv4 listener. Pages keep their `http://localhost` origin.
The runner removes the temporary mapping when the suite ends.
To distinguish engine differences from server limitations,
use `--reference chromium`, `--reference webkit` or `--reference firefox` with
Python Playwright and its matching browser installed. Each page gets a new
browser context. Both paths supply the vendor hook `/resources/testharnessreport.js`
to collect the completion callback from the original `testharness.js`.
For `.any.html` and `.window.html` URLs it wraps the corresponding script with
the harness, reporter and WPT `GLOBAL` helpers. It accepts title, long timeout
and window global metadata. Local static `META: script=` dependencies load in
declaration order, after the reporter and before the test script. Paths can be
relative to the test or start at the WPT root (`/common/sab.js`, for example).
If a required script fails to load at runtime, the wrapper reports `ERROR`
even when a helper registered passing tests. This check ignores resources
loaded by the tests themselves, including intentional 404s.
Missing files, paths outside the WPT checkout, external URLs, query strings,
fragments, non-JavaScript files and `.sub.` substitutions are rejected, as are
worker-only tests. Numeric subsets such as `?1-1000` and `?1001-last` and
scheme filters such as `?include=file` and `?exclude=(file|javascript|mailto)`
run at separate URLs. Other variant formats are rejected.

`--worker-microtasks` checks microtask order and error reporting in dedicated
workers. The DOMException cases check that a listener receives the original
exception and useful message details without requiring a particular prefix.
`--timers` checks cancellation in both windows and dedicated workers, including
an earlier callback clearing a timeout and an interval that are already due.
Smoke includes those eight timer pages and runs `getRandomValues` in both
environments. The offset-view check verifies the original buffer changes and
the bytes on either side stay intact.

`--workers` runs 462 checks on 48 pages. The 125 `DOMException` checks cover
construction, constants, error identity, stack access, and names with lone
surrogates. The window suite also tests a stack from `document.createElement()`,
which workers lack.

Smoke checks JSON parsing in windows and dedicated workers. Fetch and XHR
accept a UTF-8 byte order mark, preserve key order when a key repeats, and
reject UTF-16 input. Fetch rejects the promise and XHR returns `null`.
Fetch removes only the first byte order mark. A second one before the JSON
value makes the input invalid, while one inside a string stays in the result.

Smoke runs the same 98 encoding checks in a window and a dedicated worker.
They cover default inputs, malformed UTF-16, and the difference between
`TextDecoder`, which accepts encoding labels, and `TextEncoder`, which always
produces UTF-8.

Both environments also run the same 39 `FormData` checks. Smoke checks that
`set()` preserves the first entry's position, removes later duplicates and
keeps an iterator opened before the replacement in order.

The smoke and worker suites each include
116 `TextDecoder` checks from [WPT f004511](https://github.com/web-platform-tests/wpt/commit/f0045110fe5cd9736dbd4dee58ede80b0a753ef3).
After a fatal streaming error, the next decode starts a new stream. These tests
check discarded input, byte order marks and stateful encodings such as ISO-2022-JP.

For pinned `.worker.html` pages, the parent collects results with `fetch_tests_from_worker`.
The offscreen canvas tests load their original `.worker.js` files, which import
the harness and call `done()` themselves. Smoke runs the same stroke containment
and dash reset checks in a window and a dedicated worker.
For `.any.worker.html`, the wrapper accepts `title` and `global` metadata and loads
static local `script` dependencies in order for tests such as `AbortSignal.any()`.
It rejects unsupported metadata such as variants rather than silently
running a different test. For the pinned parse and import failure pages, the
server also checks which worker scripts loaded and which returned 404. A missing
entry script can otherwise produce the same error event as a syntax error.

IndexedDB is experimental and off by default. Build a separate renderer for
the window and worker tests so the ordinary smoke run still exercises the default settings:

```bash
cargo build --locked --release --features experimental-indexeddb --bin rv8-conformance-renderer
cp target/release/rv8-conformance-renderer target/release/rv8-indexeddb
python3 conformance/wpt.py --renderer target/release/rv8-indexeddb --indexeddb
python3 conformance/wpt.py --reference chromium --indexeddb
```

The suite checks scheduling across connections, explicit commit, request errors,
transaction timing, keys and key generators, binary views,
object-store cursors, updates, deletes, bulk reads, key ranges and all six
structured clone variants. It also checks upgrade rollback, blocked deletion,
unique constraints, multi-entry indexes, index cursors, bulk index reads,
request event propagation and index `get`, `getKey` and `count`.
Eight dedicated-worker variants repeat 31 checks for cursor overloads,
direction, key ranges and key-only iteration outside a window.
It does not establish persistence across restarts or full index support.
Run `python3 conformance/compare.py
target/release/rv8-indexeddb --idb-cursor --engines chromium webkit firefox`
to compare ascending key-only and descending value walks. The timers exclude
seeding and deletion. Use `--idb-put` instead to time 128 writes of 64 KiB
objects through transaction completion. A separate read checks every byte and
view alias. `--idb-compound` queues 4,096 puts in one transaction with an inline
`id` key and a numeric `['tag', 'id']` index. It checks each returned key and
times through transaction completion. A separate read checks every primary key
in index order and every stored field (`id`, `tag = id % 16`, `value = id * 3`).
Both timers exclude the 32-put warmup, setup, readback and database deletion.
Use `--idb-keys` for 64 sequential `getAllKeys()` calls over 128
records with 64 KiB payloads. Each call checks every key in order. `--idb-values`
reads 128 nested objects 32 times, checking aliases within each clone and
independence across rows and calls. `--idb-names` reads 64 sorted store names
4,096 times, checking one rotating entry per read. It verifies retained lists
across creation, deletion and rename before timing. `--idb-index-names` does the
same for `indexNames` on one store with 64 indexes. Both check UTF-16 name order
and warm up with 256 reads on a separate database, then delete it. Setup,
snapshot checks and database deletion are outside both timers. `--idb-metadata` opens 256
serial readonly transactions on an empty store, checks handle identity and two
index definitions in each, and waits for the final completion. `--idb-index`
seeds four records per tag in descending primary key order. It calls
`IDBIndex.getKey()` three times for each of 128 tags and once for each of 128
missing tags, checking the lowest primary key or `undefined`. Both timers
include readonly transaction completion but exclude seeding and deletion.
`--idb-writers` queues 512 empty readwrite transactions on one store and
checks every completion in creation order. This measures scheduling, not write throughput.
RSS snapshots include setup and verification.
Rebuild with `--features servo-render` before running the ordinary renderer again.

Static files load `__dir__.headers` from their immediate directory, then
their own `.headers`. Generated window pages use the underlying script's
headers, with later values replacing earlier ones for the same field.
The runner accepts `Content-Type`, `Cache-Control`, `Access-Control-Allow-Origin`,
`Timing-Allow-Origin`, `Content-Security-Policy`, `Cross-Origin-Opener-Policy`
and `Cross-Origin-Embedder-Policy`. It rejects other fields and substituted
`.sub.headers` files. The vendored
`encoding/encodeInto.any.js` uses both `/common/sab.js` and these isolation
headers; its window page should report 111 subtests, including failures on
engines that lack the tested behavior. A reference browser need not pass all
of them.

The runner does not rewrite tests or supply missing browser APIs. It serves
the DOM node suite's `encoding.py?label=…` meta charset document and the
default `common/redirect.py?location=…` 302 to a local file. It runs selected
vendored Python fixtures, including the speculative parser's request stash.
It is not a general WPT server. Choose trusted, self-contained HTTP pages that load
both harness scripts. Support for substitutions, alternate hosts and testdriver
is limited to the fixtures and input hooks described here. The runner does not
serve HTTPS or sandbox requests made by page code.

`PASS` requires an OK harness and at least one subtest, all passing. Pages in
`PAGE_MINIMUMS` must meet their minimum even when run individually. Numeric
ranges such as `?1-1000` must report exactly the requested number of subtests.
A missing script can otherwise leave a partial result that looks green.
For `import-subgraph-404.html`, the server also checks that `404.js` returned
404 and `delayed-modulescript.py` returned 200. A failure on either branch
can make the page report a pass, even when the fixture broke.
`OPTIONAL` means every non-passing subtest reported an unsupported optional
feature. It still counts as a non-pass and returns a nonzero exit code.
`FAIL` lists other non-passing subtests. `ERROR` includes harness errors, missing results
and renderer failures. `TIMEOUT` means WPT reported a timeout or the renderer
ran out of time. The default budget including navigation is 20 seconds, or
120 seconds for pages declaring `<meta name=timeout content=long>` or the
equivalent script metadata. `--timeout` overrides both budgets for RV8 and
reference browsers. It does not change the in-page WPT harness timeout.
The runner sets `RV8_LOAD_TIMEOUT_SECS` in each child to the page budget so
the renderer's standalone 60-second limit cannot cut a longer test short.
The RV8 runner samples renderer RSS with `ps` every 200 ms, including while a
command blocks. A sample above `--max-rss-mib` (default 768 MiB) stops that
renderer, records `ERROR` with the observed RSS and continues with a fresh
process. This is a sampled safety budget, not a hard limit or a memory
benchmark. It does not apply to Playwright reference browsers.
The exit status is zero only if every selected page passes. The runner checks
expanded URLs against each pinned suite's manifest. Directory discovery has
no fixed page count, so a missing file can reduce coverage without an error.
`--dom-nodes` selects every
top-level `.html`, `.htm`, `.xhtml`, `.xml` or `.svg` file in `dom/nodes` containing `testharnessreport.js` and
the window wrappers for `.window.js` and `.any.js` tests there.
The six `NodeList-static-length-getter-tampered` pages and the smoke tests
for live Range updates declare a long WPT timeout.
`--events` selects top-level `.html` files containing `testharnessreport.js`
plus `.any.js` and `.window.js` in `dom/events`. `--handlers` uses the same
rules in `html/webappapis/scripting/events` and `--cssom` in `css/cssom`
(187 pages at the current pin, including tentative tests).
All three exclude HTTPS, substituted and manual pages. Tests needing
testdriver actions can fail or time out even in reference browsers.
The smoke suite pairs the 11 upstream `AddEventListenerOptions-signal` checks
with three RV8 checks in `dom/events/rv8-signal-registration.any.html`.
Under the [DOM abort steps](https://dom.spec.whatwg.org/#add-an-event-listener),
aborting a signal removes its original registration. It must leave a callback
registered again during dispatch intact, even when the first listener used
`once`. The three extra checks are local regressions, not upstream WPT scores.

`--window-names --timeout 120` runs 19 static HTML pages for named and indexed
Window access and prototype identity. The long deletion page reports two
subtests, each with 100,000 deletion checks in a loop. The suite
excludes substituted cross-origin tests and generated navigation scripts.
`--webidl` selects such HTML files and window `.any.js` tests at the top level
of `webidl/ecmascript-binding`, excluding `.https.` files. `--encoding` runs
top-level HTTP `encoding/*.any.js` window pages, including the declared subsets
for invalid labels and single-byte fatal decoding. `--encoding-streams` runs
130 checks on 13 window pages for chunk conversion, split characters, error
identity, byte order marks, backpressure and cross-frame or detached realms.
It excludes workers and the separate stringification crash test.
`--structured-clone` runs ten
window pages (484 checks) for `structuredClone`, `MessageChannel`, window
messaging, transfer errors and shared memory. The two `.https.any.js` scripts
run on loopback HTTP without COOP or COEP. They check a non-isolated Window
and blocking waits, not TLS, isolated agent clusters or worker behavior.
The runner rejects incomplete reports, including a missing second port test.
`--offscreen` runs 32 checks on five OffscreenCanvas pages, including 2D and
WebGL contexts, resize, bitmap transfer and a round trip through a blob worker.
The constructor and structured clone transfer-error pages also run in smoke.
`--urls` runs 5,150 checks across 27 pages for construction, origin, static
parsing, JSON serialization and setters on URL objects, anchors and areas.
It also covers XHTML anchor origins, IDNA, JavaScript URLs, historical and
IDL checks, and form decoding through URLSearchParams, Request and Response.
The `.any.js` pages run in a window only.
Smoke also checks live base URL changes using `www.localhost` as the distinct
loopback host for `{{domains[www]}}`.
The runner checks the variant list and each subset's minimum count so loading
a fixture alone cannot pass a page.
`--reflection` runs the ten split HTML attribute reflection pages plus three
pages for `form.action` and `script.noModule`, with a minimum of 56,676
assertions in total. It excludes `reflection-original.html`, which
identifies the split pages as authoritative. Failures count even when the
test harness itself finishes successfully. Smoke runs eight of the split pages
(47,946 assertions). Use `--reflection` to include metadata and sections.
`--search-params` runs 97 checks on 13 URLSearchParams pages. Three local
checks repeat sorting across edits, URL replacements and live iteration. Smoke
runs 86 of those checks on 11 window pages and repeats 82 in dedicated workers.
They cover construction, reads and writes, live iteration, stable sorting,
serialization and updates between a URL and its parameter list.
Smoke also checks all 128 ASCII values in one XHR URLSearchParams upload.
Two upstream Request pages add 26 smoke checks across body types, including
URLSearchParams serialization, default Content-Type and an explicit override.
Four `responseXML` pages check parsed document properties, repeated reads and
response types. The local server serves the XML fixture's last modification
date and the two relative redirects used by the document-properties page.

`--messaging` runs HTTP window `.any.js` pages in `webmessaging` and its
`message-channels` directory. Four also run in `--structured-clone`, so don't
add the totals. Some tests need server features the runner lacks.
Pages without a report contribute no subtests,
so compare page outcomes as well as subtest counts.

### Fetch Response

`--response` runs 25 unmodified window pages under `fetch/api/response` over
static HTTP. `RESPONSE_MINIMUMS` lists each page and its minimum report size
(258 subtests in the pinned checkout). Sixteen pages construct responses in
memory and nine exercise `fetch()` with local fixtures. They cover initialization,
content types, static methods, body consumption, multipart parsing and streams.
For example, `response-consume-empty` checks that reading a null body as text
resolves to `""` while parsing it as JSON rejects. `response-error-from-stream`
checks whether body readers reject with the original stream error.

The default smoke run also checks failures after HTTP headers arrive. The
server uses the pinned WPT fixtures to send an incomplete body, invalid gzip
and a broken chunked response. These four pages exercise both Fetch and XHR:

```bash
python3 conformance/wpt.py fetch/content-length/too-long.window.html \
  fetch/content-encoding/gzip/bad-gzip-body.any.html \
  fetch/api/basic/error-after-response.any.html xhr/response-body-errors.any.html
```

All four pages must finish and report 12 passes. A successful `fetch()` alone
doesn't show that the body arrived: the reader must reject when the transfer
fails. Add `--reference chromium`, `--reference webkit` or `--reference firefox`
to run the same fixtures in another engine.

The suite excludes whole pages rather than filtering individual subtests:

- `response-cancel-stream` and `response-clone` need WPT's dynamic `trickle.py` endpoint.
- The realm tests, `response-clone-iframe` and `multi-globals/` require other
  windows or frames. Worker variants are outside this window suite.
- `many-empty-chunks-crash.html` has no testharness report.

### DOM collections

`--collections` runs 1,011 checks across 138 pages. Two cases hold a live
`childNodes` list across `moveBefore()` within one parent or between parents.
The suite also covers named option lookup,
selection after inserting groups of options, indexed attribute writes without
legacy mutation events, and tag lookups after caption changes, across shadow
boundaries and in parsed SVG and MathML.
On 12 upstream collection pages, RV8 and Firefox 153 passed all 147 checks.
WebKit 26.5 and Chromium 151.0.7922.34 missed a namespaced dataset attribute
count. Chromium also missed four SVG case checks and two `document.applets`
lengths. These results cover those pages only.

`COLLECTION_MINIMUMS` lists each page's minimum report size.
The suite includes all testharness pages in
`dom/collections` and `dom/lists`. It checks `classList` argument conversion,
empty attributes added by `toggleAttribute`, exact UTF-16 tokens on 13 live
lists, `blocking` tokens on link, script and style elements, live `getElementsByClassName`
results after class and tree mutations, tag and class lookups in foreign content,
and `childNodes` while removing a tail
past an earlier indexed read and then appending again. Duplicate IDs must stay
in tree order after a first-match lookup in a document or shadow root. Live
`getElementsByName` results must distinguish lone surrogates from U+FFFD.
The suite also checks collection identity and whether a retained
`fieldset.elements` sees a custom element upgrade outside a form. The
`dom/nodes` pages also run under `--dom-nodes`.

The checks cover live mutations, iteration, indexed and named property
descriptors, assignment, deletion, expandos, `DOMStringMap`, and `NamedNodeMap`.
The `dataset` tests distinguish adjacent hyphens, punctuation and digits when
the page reads, updates or deletes a property.
The select cases follow wrapped options through moves, removal and indexed
replacement. They check that a nested select keeps its own options and that
disabled groups affect the right descendants. The suite also covers named
options and the WebIDL legacy platform object tests for `DefineOwnProperty`,
`GetOwnProperty` and `Set`.
Four local regressions cover prototype-hidden option names, expando precedence,
indexed descriptors on `select.options` and numeric names on `dataset`.
Six more check named properties and getter receivers when script replaces,
removes or restores the prototype of `HTMLCollection` and `HTMLOptionsCollection`.
The `ownKeys` cases check that hidden names stay hidden and that duplicate IDs
and HTML names keep their first position after insertions and removals. An SVG
element contributes its ID but not its `name` attribute.
`childnodes-messagechannel-crash.html` is excluded because it has no
testharness scripts or completion report. Running that crash-only page here
would test a missing reporter, not whether the browser crashes.

Before the two `rv8/selected-options.html` checks were added, Chromium
151.0.7922.34 reported 540 passes and six failures: assignment through
an `HTMLCollection` prototype, namespace collection invalidation, `document.all`
collection identity, redefining a hidden option name, and deferred and module
scripts in SVG documents.

`--storage-properties` runs 64 checks on seven Web Storage pages. It exercises
the same WebIDL property hooks through `localStorage` and `sessionStorage`,
including direct assignment, descriptors, built-in names, symbols and enumeration.
It does not cover quotas, persistence or storage events across windows.

### Input controls

`--inputs` runs 1,752 checks on 57 pages and variants in the pinned WPT checkout, including
fork regressions for UTF-16 edits and default selections. `INPUT_MINIMUMS`
lists each page and its minimum report size. The suite covers type transitions,
`valueAsDate`, Unicode Sets patterns, empty entries in email lists,
range and step constraints, length limits, newline sanitization, textarea child text, form reset,
form ownership, untrusted Space events on checkable controls, text selection,
`setSelectionRange()`, `setRangeText()`, and empty or shared FileLists.
The selection tests check `selectionchange` on connected and detached controls
and changing a value immediately after hiding the control or its parent.
An XHTML case checks that closing a textarea preserves the selection set by a script during parsing.
The `?week,month` variant reads the literal comma in `location.search` to test
two input types. Encoding it as `%2C` tests one unknown type instead.
The file tests include detached inputs. The reset integration
page uses a detached form, and the selection pages also cover textareas.
The suite needs no testdriver actions, file picker, HTTPS, or dynamic fixtures.
The two FileList pages also run in smoke, so do not add their totals twice.

`--typed-inputs` runs 2,630 checks on 92 pages and variants. It covers keyboard
editing, whitespace, textarea line joins, composed key events, tab order around
table captions and whether cloned controls retain validity after a user edit.
The first mouse move fires `pointerenter` on each element it enters without bubbling.
The pointer tests also remove, replace and reinsert elements beneath the mouse.
A fork test checks that `:hover` follows the replacement without another move,
even when a `pointerout` listener replaces the incoming target.
Disabled controls still receive pointer events. Native mouse presses, releases
and clicks stop before reaching a disabled control, even if a handler disables
it during the sequence. Clicks on a disabled fieldset itself still propagate.
The first legend and re-enabled controls still receive trusted clicks.
The paragraph tests send Enter in editable children of `html` and `head`
with `designMode` on and off, under four `white-space` values. Two short
`execCommand` variants check that body scripts still split into blocks.
The Shift+Enter cases cover five display types in rich editors under `normal`,
`pre`, `pre-line` and `pre-wrap`. Four `insertLineBreak` variants check that
text typed after a break retains pending inline formatting under `pre`,
`pre-wrap`, `pre-line` and `nowrap`.
Five fork checks cover replacing a selection, canceling `beforeinput`
and retaining italics after Shift+Enter. The suite also runs the first 1,000 upstream
`insertLineBreak` command checks. It does not cover every plain-text editor
or pending format change.
Tab must resume at the right place after a focused control loses focus, becomes
disabled or leaves the tree. Arrow keys must follow tree order in radio groups.
Enter waits for an uncanceled `keypress` and activates the first submit button
owned by the form, even outside the form or inside a shadow root. A disabled
first button blocks fallback. The three upstream implicit-submission checks
use keypad Enter. Six RV8 checks exercise ordinary Enter in shadow trees.
Backspace must move the caret and fire one `selectionchange` on the input
that bubbles to the document.
The read-only cases check that typing and deletion leave a selection intact,
that Shift and arrow keys can still move it, and that edits resume when the
page removes `readonly` from a focused control. Chromium 151 and Firefox 153
agree on the two textarea line-join cases. WebKit 26.5 moves the caret past a joined
pair and emits another `input` event when a key exceeds `maxlength`.
`--user-validity` runs 18 checks on five
pages, including the same computed-style check after an invalid email loses
focus and the user corrects it. Three tentative checks assume a particular
order for editing parts of dates and times.

The testdriver vendor hook sends clicks at WPT's hit-tested coordinates and
forwards printable ASCII, Backspace, Delete, Tab and keypad Enter to the renderer. For
`test_driver.Actions`, it accepts one mouse or one keyboard per sequence.
The mouse can move, press the primary button, make further instantaneous moves
and release at the last position. The driver checks viewport coordinates and
element references before sending input. It resolves offsets from an element's
visible center just before each gesture, so a click can reveal the next target.
The initial move, press, held moves and release share one command, so the
driver resolves their positions together. The browser decides whether those
mouse events start a drag.
The keyboard sends separate presses and releases to the current focus for
lowercase ASCII letters, digits, space, arrows, Shift, ordinary or keypad Enter,
Tab, Backspace and Delete. The hook rejects unsupported actions before sending
any events, including non-primary buttons, unreleased buttons or keys,
shifted characters and ticks longer than one second. Reference browsers use Playwright
mouse and keyboard input. The hook queues requests in the main document, so a
listener can request a new sequence before the previous key is released.
A focused, same-origin child of the main document can queue keyboard input.
The hook rechecks focus before dispatch. It does not forward child clicks,
nested frame actions or cross-origin requests.

After RV8 acknowledges input, the runner checks for the next action about
once per frame for 250 ms. It then resumes polling every 100 ms. On macOS
the runner uses one-shot timers during that short window and for keyboard
ticks, since background sleeps can take longer than the requested tick.
The page and testharness deadlines stay the same.

## Compare media query listener delivery

Build two release conformance renderers with the same flags. On an idle Mac,
set `before` and `renderer` to their paths. Run timing and physical footprint
separately so sampling memory doesn't affect the timing run:

```sh
bench=conformance/compare_media_queries.py
python3 -Bu "$bench" "$before" "$renderer" > timing.jsonl
python3 -Bu "$bench" "$before" "$renderer" --footprint > footprint.jsonl
for engine in chromium webkit firefox; do
    python3 -B "$bench" --reference "$engine" --lists 128 || break
done
```

Check the renderer hashes, exit status and final `passed: true` in each log.
For a quick check, add `--pairs 2 --lists 128` to the RV8 commands. The full
run alternates six pairs of fresh processes per mode, each with a private home.
An iframe changes width between 100 and 220 CSS pixels. Its 10,000 retained
media queries either cross their thresholds (150–199 px) or stay below them
(300–349 px). Control listeners fire in both modes. The runner checks match
counts, callback order, event values, `once`, and listener removal.

The Playwright commands check behavior only. An earlier handler registers a
listener on another query during the first resize. RV8 and WebKit 26.5 fire it
in the same cycle; Chromium 151 and Firefox 153 first fire it on the next resize.
The reference check records `same_cycle` and allows only this difference.
See the [timing and memory results](../docs/benchmarks.md#media-queries-without-listeners).

## Run all five engines on macOS

Use a release renderer, Python Playwright and the WebDriver bundled with the
[Ladybird macOS release](https://github.com/LadybirdBrowser/ladybird/releases).
Set `LADYBIRD_DRIVER` if the executable is neither on `PATH` nor in
`/Applications/Ladybird.app/Contents/MacOS`. The driver runs headlessly on
loopback with a disposable profile. The pages contain only synthetic data.

Run `python3 -B conformance/test_compare_pages.py` to check the result validators
without a browser. The smoke run below also executes the scripts in each engine.

```sh
cargo build --locked --release --features experimental-indexeddb --bin rv8-conformance-renderer
renderer=target/release/rv8-conformance-renderer
python3 -m pip install playwright==1.62.0
python3 -m playwright install chromium webkit firefox
python3 conformance/compare_pages.py "$renderer" --smoke
python3 conformance/compare_pages.py "$renderer" --output results.json
```

By default, each document uses a `data:` URL with a separate opaque origin.
To check whether navigation history affects the comparison, repeat both commands
with `--same-origin` and a different output file. The runner serves the same HTML
at distinct paths on one loopback HTTP origin and checks the URL after every
navigation. Each engine still decides whether to reuse a JavaScript runtime.
Compare the two `navigation` modes separately. Do not pool their samples.

The smoke run checks 35 combinations without exporting timings. The full run
starts each engine once per round for ten rounds. Every engine occupies each
position twice and follows every other engine twice. The same balance applies
to the first five workloads: DOM construction, table edits, highlights, feed
processing and layout. Two extra JavaScript workloads alternate between sixth
and seventh place. They find meeting windows in 64 calendars and index 1,792
multilingual itineraries. Python checks every interval and ranked search hit
using separate algorithms.

Each workload runs twice in a fresh 800 × 600 standards-mode document, once
to warm up and once to measure. Large scripts travel in the same chunks on
every engine to fit Ladybird’s WebDriver request limit. The runner reads the
source back before execution, checks both results and rejects stale replies
and script hash changes. A failure aborts the run. The full export contains
350 page timings and never replaces an existing file.

Only the page's `performance.now()` intervals enter the [charts](https://rv8.tsc.hk).
Transport, launch, navigation and presentation are outside them. The raw export
includes the engine order, timings in milliseconds, browser versions, renderer
and script hashes, and host load at the start of each session. Run on an idle
machine before interpreting small gaps. `compare.py --evaluations` measures
automation round trips and cannot establish which engine runs JavaScript faster.

To isolate one workload, use `compare.py` with `--engines ladybird chromium
webkit firefox`. `--wide-blocks` forces 32 resizes over 4,096 siblings, reads
four widths on each resize, then verifies all final rectangles and four
positioned markers outside the timer. Single-workload runs use smaller warmups
and must not be pooled with `compare_pages.py` samples.

## Run Speedometer 3.1 on all five engines

Use macOS, Python 3.11 or later, the release renderer and the browsers above.
Point `LADYBIRD_DRIVER` at the packaged `ladybird-driver`. Save the
[pinned Speedometer archive](https://codeload.github.com/WebKit/Speedometer/tar.gz/1386415be8fef2f6b6bbdbe1828872471c5d802a)
as `Speedometer.tar.gz`. The runner verifies its SHA-256 and all 1,118 files,
then serves them unchanged on loopback. It does not download or build anything.

```sh
python3 -B conformance/test_speedometer.py
renderer=target/release/rv8-conformance-renderer
python3 -B conformance/speedometer.py all --archive Speedometer.tar.gz \
  --renderer "$renderer" --renderer-sha256 "$(shasum -a 256 "$renderer" | awk '{print $1}')" \
  --output speedometer-check
```

The default checks compatibility and saves no scores. Each engine gets a
fresh profile, an 850 × 650 viewport and the suite's 800 × 600 workload frame.
Before clicking Start Test, the runner waits for two advancing animation
frames and checks focus, visibility and viewport size. Cold graphics startup
counts against `--startup`, not the 120-second limit between steps. The runner
checks all 20 default workloads across ten iterations (580 steps) and
reconciles both of Speedometer's result formats.
Inspect `result.json` and the engine's HTTP and page logs for failures. Use
`rv8`, `ladybird`, `chromium`, `webkit` or `firefox` instead of `all` to
diagnose one engine. Each invocation needs a new output directory.

For a direct comparison with installed **Google Chrome**, replace `all` with
`rv8-chrome` in the loop below. Odd rounds run RV8 first, even rounds run
Chrome first. `chrome` runs Chrome alone. Both use Playwright's stable Chrome
channel and record the version and executable digest. A missing installation
fails the run. The five-engine `all` comparison still uses bundled Chromium.

To collect scores, close other applications, wait for builds to finish and
add `--score`. Keep the machine awake and leave the benchmark in focus. A
hidden document, loss of focus during a workload, a missing asset or an
incomplete run prevents score export for the whole comparison. These are
headless application workloads, separate from the synchronous page charts.

Use `--round` with `all` to rotate the launch order across ten comparisons.
Each engine runs twice in each position and follows each other engine twice.
Round 1 matches the default order. The order of tasks inside Speedometer
never changes. Keep all ten exports, including slower runs.

```sh
sha=$(shasum -a 256 "$renderer" | awk '{print $1}')
for n in 1 2 3 4 5 6 7 8 9 10; do
  python3 -B conformance/speedometer.py all --archive Speedometer.tar.gz \
    --renderer "$renderer" --renderer-sha256 "$sha" --score --round "$n" \
    --output "speedometer-$n" || break
done
```

## Compare synchronous page work

The [release measurements](../docs/benchmarks.md) cover row creation, flattened slot reads (`--slot-bulk`) and geometry lists (`--rect-lists`). Use the same workload and build flags on both sides of a comparison.

Use `--row-phases` to time creation, attribute writes, text writes, insertion,
selection and checked reads separately. It groups operations into six loops
and checks node identity as well as values. Keep the default interleaved run
as the end-to-end comparison. A phase can fall below the browser clock's resolution.

Use `--row-reflow` to separate building 4,096 connected rows, the first forced
layout and 30 edits. Each edit alternates between one and two lines and checks
the resulting height. The host clock includes all three phases, sibling and
identity checks, removal and the round trip. It excludes navigation and paint.

For the [attribute comparison](../docs/benchmarks.md#creating-attribute-nodes-adds-to-the-navigation-gap),
run these on macOS with a release renderer and Playwright browsers installed:

```sh
renderer=target/release/rv8-conformance-renderer
python3 conformance/compare_attributes.py "$renderer" --engines chromium firefox webkit
python3 conformance/compare_attributes.py "$renderer" --phases --engines chromium
```

The first command runs eight rounds of local navigations from a blank page.
Each engine parses 3,000 spans or constructs them with `setAttribute` or
`setAttributeNode`. The page verifies all 10,000 names and values before
setting its title. A separate control checks custom element reactions,
identity, removal, order and namespaces. The second command groups calls by
operation for ten rounds after a 300-row warmup. It checks node identity after
measuring RSS. Use `--baseline /path/to/older-renderer` instead of `--engines`
to alternate two RV8 builds without Playwright.

To isolate [when RV8 creates attribute nodes](../docs/benchmarks.md#overwriting-parsed-attributes-defers-work-until-the-page-requests-nodes),
save both release renderers and run them alongside Playwright Chromium:

```sh
python3 conformance/compare_overwrites.py "$before" "$after"
```

Each of 12 rounds uses fresh processes for both builds and Chromium, once
with `getAttributeNode` before the writes and once after two writes. All six
engine orders occur twice per case. Each session warms up on 300 rows, then
loads 3,000 fresh rows and overwrites 10,000 attributes three times. The page
checks order, names and values after each step. Once it holds the nodes it also
checks identity and ownership. Only the write and lookup loops are timed.
The runner samples a single renderer's RSS 250 ms after each check, relative
to the checked, parsed page. It rejects a changed or ambiguous renderer PID.

For the [attribute read comparison](../docs/benchmarks.md#attribute-reads-saved-the-most-time-on-small-lists),
run both release renderers and Playwright Chromium:

```sh
python3 conformance/compare_attribute_reads.py "$before" "$after"
```

Each of 18 rounds runs all three engines in fresh processes. Each engine order
occurs three times. The same seed shuffles hits and misses for `getAttribute`
and `hasAttribute` on detached elements with 0, 1, 4 or 32 attributes. Each
case warms up with 1,000 calls and times 30,000. The runner checks the result
of each loop and reports grouped milliseconds, individual ns/call and host
navigation time. It samples renderer RSS after 250 ms on the blank page and
again 250 ms after validation. It excludes browser and GPU processes.

To measure [native DOM callback costs](../docs/benchmarks.md#native-dom-callbacks-still-trail-other-engines),
run the current harness with one release renderer for a four-engine comparison,
or with two release renderers for a paired comparison against Chromium:

```sh
python3 conformance/compare_callbacks.py "$renderer" >four.jsonl 2>four.tsv
python3 conformance/compare_callbacks.py "$before" "$after" >paired.jsonl 2>paired.tsv
```

Use Python 3.10 or later and Playwright on macOS. Each engine gets a fresh
process and the same case order in each round. The four-engine run uses six
rounds. The paired run uses all six engine orders three times each. Each case
warms up with 4,096 reads, then times 98,304 checked reads on a detached `div`.
The nested case also verifies argument conversion, object identity and recovery
from a thrown exception. The total sums the nine page timers per session.

The runner samples renderer RSS before the suite and 250 ms and one second
afterward. It checks Chromium's renderer PID twice. For WebKit and Firefox it
identifies the active content process with a separate CPU probe after the last
sample. Missing or ambiguous PIDs leave the corresponding memory column blank.
The JSON lines retain each session's order, checks, raw timings and samples.

To [measure discarded event listener returns](../docs/benchmarks.md#skipping-ignored-listener-results-saves-object-handles),
use two release renderers and Playwright Chromium on an idle Mac. The second
command checks and summarizes the saved records without launching a browser.

```sh
python3 conformance/compare_listener_returns.py "$before" "$after" >listeners.jsonl 2>listeners.txt
python3 conformance/compare_listener_returns.py listeners.jsonl 2>replay.txt
```

A is the baseline, B the candidate and C Chromium. Each of 12 rounds starts
three fresh processes. The runner uses all six launch orders twice and rotates
the cases. Keep all 324 JSON lines. Each case warms up with 512 dispatches,
then runs batches of 128 for at least 80 ms. One detached `div` receives the
same event each time. `empty` has no listeners. Eight functions return
`undefined`, a number, a shared object or a new object. `object` instead uses
eight `handleEvent` objects returning `undefined`.

Wall time covers the page loop. Renderer CPU includes evaluation. Both use
ns per dispatch. Columns show median[min,max], paired percentage change, the
median change for each A/B order and the number of pairs where B was lower.
Separate `void` and `fresh` probes alternate order and measure RSS growth over
8,192 dispatches (65,536 callbacks). RSS changes are B minus A in KiB. They
measure process residency, not peak memory or live JS objects.

To [compare numeric getter returns](../docs/benchmarks.md#signed-integer-getters-avoid-a-conversion),
use Python 3.11 or newer. Keep the 24 JSON lines for a checked replay:

```sh
python3 conformance/compare_numbers.py "$before" "$after" >numbers.jsonl 2>numbers.txt
python3 conformance/compare_numbers.py numbers.jsonl 2>numbers-replay.txt
python3 conformance/compare_numbers.py "$after" chromium >numbers-chromium.jsonl
```

The runner repeats `AB BA BA AB` three times. It checks numeric boundaries,
receiver errors and live mutations in the page and host worlds before and after
navigation. The Playwright references (`chromium`, `webkit`, `firefox`) run the
page controls only. Each case warms up with 16,384 reads, then records four
batches of 524,288 reads. The report uses the last three. The boolean getters
serve as controls. The page timers do not include the world checks or startup.

To [compare rendered text reads](../docs/benchmarks.md#reading-rendered-text-no-longer-allocates-a-list-per-subtree),
run the same 800 × 600 page with two release renderers or use `chromium` in
place of the second renderer:

```sh
python3 conformance/compare_inner_text.py "$before" "$after" --output text.json
python3 conformance/compare_inner_text.py --replay text.json
python3 conformance/compare_inner_text.py "$after" chromium --smoke --output text-smoke.json
```

Each of eight pairs uses fresh processes. The runner checks the complete text
or box width on every iteration. The one-span fixture also tests edits, repeated
writes and unrelated attribute changes. `--smoke` checks two pairs without a
timing summary. Replay reports hidden line breaks separately and rejects a
regression from an already corrected baseline. Zero times suppress the comparison
for Chromium `attrbox` or `samebox`. All other zero times fail validation.

To [compare fragment moves](../docs/benchmarks.md#moving-all-children-updates-live-ranges-once),
use two different release renderers and Playwright Chromium:

```sh
python3 conformance/compare_fragments.py "$before" "$after" --smoke
python3 conformance/compare_fragments.py "$before" "$after" >fragments.jsonl 2>fragments.txt
```

The full run rotates cases and engine order over 12 rounds, starting a fresh
process for each sample. `--smoke` runs one round without a timing summary.
Each batch moves 768 children from each of 32 detached fragments with live
ranges, or 64 fragments without ranges. The page timer covers just the moves.
The host timer also includes setup, transport and checks of node order, old
children and range endpoints. RSS covers the process tree after the checks,
with nodes and ranges still held. It measures neither growth nor peak memory.

To [compare NodeIterator removal costs](../docs/benchmarks.md#idle-nodeiterators-can-skip-removal-notifications),
use two matched release renderers and Python Playwright with Chromium installed:

```sh
python3 conformance/compare_node_iterator.py "$before" "$after" --smoke
python3 conformance/compare_node_iterator.py "$before" "$after" >iterators.jsonl 2>iterators.txt
```

Smoke runs one full-size ABC round without a comparison. The full run uses all
six engine orders once, launching fresh processes for A, B and Chromium (C).
Each process times 8,192 remove/append pairs on the last child of a detached
fragment, first without iterators, then with the same 1,024 iterators idle,
on the first child and reset to the root. Checks outside the timer verify the
tree and cursor positions after each batch, then re-entry and a second reset.
After one warmup per state, JSONL records five page times and their median in
milliseconds. The summary gives medians across rounds, paired B/A ratios by
launch order and the number of rounds where B was faster. No speed threshold
determines success. Keep build flags and hardware matched and record them
separately. The runner checks binary hashes, not build provenance.

To compare `innerHTML` reads, use two matched release renderers (A and B)
and Python Playwright with Chromium installed:

```sh
python3 conformance/compare_inner_html.py "$before" "$after" --smoke
python3 conformance/compare_inner_html.py "$before" "$after" >inner-html.jsonl 2>inner-html.txt
```

Smoke runs all ten cases once per engine without a timing summary. The full
run alternates AB and BA for ten fresh process pairs, then runs five fresh
Chromium references. Case order rotates by one position per round. Each case
uses 128 children of a detached div. Cases vary the position and density of
escapes and cover mixed Unicode, lone surrogates, raw script and style text,
and twelve attributes per child.

After five warmups, the page times 160 reads including the length and one
UTF-16 code unit per result for a checksum. Setup, transport, checksum
verification and exact markup checks before and after timing and after a
text mutation are outside the timer. JSONL reports microseconds per read,
UTF-16 length and renderer RSS in MiB before setup and after validation
(snapshots, not peak or private memory; null for ambiguous Chromium PIDs).
Stderr reports median times, paired B/A ratios overall and by launch order,
and the number of pairs where B took less time. No timing threshold gates success.

To compare event dispatch, use two matched release renderers and Python
Playwright with Chromium, WebKit and Firefox installed:

```sh
python3 conformance/compare_event_path.py "$before" "$after" --smoke
python3 conformance/compare_event_path.py "$before" "$after" >event-path.jsonl 2>event-path.txt
```

Smoke runs all twelve cases once on each engine. The full run uses six fresh
rounds, reversing launch order and rotating case order each round. A window
listener reads `composedPath()` zero or sixteen times per bubbling, composed
dispatch in light DOM or an open or closed shadow root. All engines use eight
warmups and the same counts: at depth 64, 4,096 dispatches without reads or
512 with reads; at depth 1,024, 256 dispatches either way.

The page timer includes listener checks and excludes setup, transport and full
path checks at the leaf, host and window before and after each batch. Invalid
counts, checksums and nonpositive times fail the run. JSONL records batch ms,
µs per dispatch and before/after suite RSS in MiB. RV8 renderer and Chromium or
Firefox process-tree snapshots have different scopes. WebKit RSS is unavailable
on macOS. Stderr reports medians, paired B/A ratios overall and by launch order,
and how often B took less time. Timing differences do not gate success.

To [compare indexed NodeList checks](../docs/benchmarks.md#indexed-nodelist-checks-reuse-the-binding),
pass two different release renderers. The third engine is Playwright Chromium:

```sh
python3 conformance/compare_node_list.py "$before" "$after" --smoke
python3 conformance/compare_node_list.py "$before" "$after" >lists.jsonl 2>lists.txt
```

Each of 12 rounds launches a fresh process per engine. All six launch orders
run twice. The timed loops query a static list of 64 elements. Setup also
checks inherited properties, deletion, receiver identity and live mutations.
`--smoke` verifies one round with no comparison. The full report shows page
times and paired percentage changes, split by which RV8 build ran first.

To [compare large class list writes](../docs/benchmarks.md#large-class-list-writes-preserve-token-order),
run either command with release renderers:

```sh
python3 conformance/compare.py "$after" --token-writes --baseline "$before"
python3 conformance/compare.py "$after" --token-writes --engines chromium webkit firefox
```

After four warmup pairs, each of 96 detached elements starts with 1,024
classes. A 512-argument `add()` appends 256 new names among hits and
duplicates. A 512-argument `remove()` drops 128 original and 128 new names
among misses and duplicates. Page time includes checking the full class
attribute after both writes on every element. Host time also includes setup,
late invalid arguments that must leave the list unchanged without mutation
records, and two no-op writes that must each queue a record.

To [compare class token reads](../docs/benchmarks.md#small-class-lists-avoid-interning-long-queries),
use Python 3.10 or newer. A single renderer runs the untimed checks. Use two
release renderers for timing, or replace the second one with `chromium`:

```sh
python3 conformance/compare_tokens.py "$after"
python3 conformance/compare_tokens.py "$before" "$after" >tokens.jsonl 2>tokens.txt
python3 conformance/compare_tokens.py --replay tokens.jsonl 2>tokens-replay.txt
```

Each of eight pairs starts fresh processes and alternates which side goes
first in an AB, BA, BA, AB cycle. The runner checks 7,168 results per process,
including live HTML and SVG edits, lone surrogates and calls that mutate the
list during argument conversion. It rotates the order of 20 cases, warms up
each with 4,000 calls and checks every result in the timed 100,000 calls.
Replay checks the schedule, timings and declared call count. Only live runs verify
correct results. Keep the binary revisions separately.

To [compare hyperlink origins](../docs/benchmarks.md#ordinary-hyperlink-origins-reuse-the-serialized-url),
use Python 3.10 or later, two release renderers and Playwright Chromium on
Apple Silicon. Replay only needs Python:

```sh
python3 conformance/compare_anchor_origin.py --smoke "$before" "$after"
python3 conformance/compare_anchor_origin.py "$before" "$after" >origins.jsonl 2>origins.txt
python3 conformance/compare_anchor_origin.py origins.jsonl 2>origins-replay.txt
```

Smoke runs one round without a timing summary. The full run rotates all six
launch orders twice. Each process checks 1,260 URL results and warms each case
with 4,096 reads. It then checks 131,072 reads across 64 anchors per case,
plus one read each on 32,768 fresh anchors. The timer includes the string
comparison and checksum, but excludes construction and setting `href`.
The report gives median [min, max] time and renderer RSS, paired changes,
and the number of rounds in which the candidate used less time or memory.

To [compare native receiver lookups](../docs/benchmarks.md#two-cached-receivers-help-when-getters-switch-between-nodes),
use two matched release renderers and Playwright Chromium on macOS. Run the
untimed checks first:

```sh
python3 conformance/compare_slots.py --check "$before" "$after"
python3 conformance/compare_slots.py "$before" "$after" >slots.jsonl 2>slots.tsv
```

Each of 12 rounds runs all three engines with the same seed and case order.
Each getter loop checks 393,216 results. Other cases check creation, nested
conversions and temporary arrays. The page timer covers the loop. The renderer
CPU sample also includes the evaluation call. Both exclude setup and navigation.

For [live child list reads during tail edits](../docs/benchmarks.md#tail-edits-can-preserve-earlier-child-nodes),
use two release renderers and Playwright Chromium:

```sh
python3 conformance/compare_child_nodes.py "$before" "$after" >children.jsonl 2>children.tsv
```

The runner checks 49 mutation states in each fresh renderer. Each of 12 rounds
uses the same four workloads for all three engines. All six engine orders run
twice. Each workload primes `childNodes.item()` at the midpoint, then alternates
editing the observed parent (`local`) and another parent (`control`). After one
warmup per side, the runner takes the median of seven checked page timings.
`penalty` is local minus control within a session. Renderer RSS growth spans
the replay, setup and loops, from 250 ms after navigation to a second after
the last loop. The JSON lines include the states, raw times and RSS snapshots.

For [DOM string returns](../docs/benchmarks.md#short-mixed-strings-return-faster-on-the-m1-pro),
use the same Python and Playwright setup. Pass two release renderers, then
compare the candidate separately with Chromium:

```sh
python3 conformance/compare_returns.py "$before" "$after" >returns.jsonl 2>returns.tsv
python3 conformance/compare_returns.py "$after" chromium >reference.jsonl 2>reference.tsv
python3 conformance/compare_returns.py "$before" "$after" --sweep >sweep.jsonl 2>sweep.tsv
python3 conformance/compare_returns.py "$before" "$after" --long >long.jsonl 2>long.tsv
python3 conformance/compare_returns.py "$after" chromium --long >long-ref.jsonl 2>long-ref.tsv
```

The arguments are A and B. Eight pairs repeat `AB BA BA AB` twice, starting
a fresh process per side. Both sides rotate the same eight strings and alternate
which getter runs first. `--sweep` adds ASCII and Latin-1 at the same 15, 16,
64 and 65 UTF-8 byte boundaries as mixed text, rotating by five over 16 pairs.
Each case warms up with 8,192 reads, then times 131,072 reads of a detached
`div`'s `textContent` or its only child's `Text.data`. Each read consumes the
length and a rotating UTF-16 code unit. The harness checks both checksums,
all code units, node identity and retained strings across edits. The TSV shows
median [min,max] page milliseconds and paired B minus A changes. Totals sum
the timed loops only. Negative changes favor B.

`--long` runs eight pairs at 64, 66, 256, 1,024 and 4,096 UTF-8 bytes. It puts
one emoji before or after a run of `é` and includes ASCII and Latin-1 controls
at each size. Each of the 40 cases warms up for 4,096 reads and times 32,768.
Use this mode separately from `--sweep`.

For the [midpoint text comparison](../docs/benchmarks.md#midpoint-edits-reuse-the-nearer-text-boundary),
run the same two-build harness with Playwright Chromium:

```sh
python3 conformance/compare_overwrites.py "$before" "$after" --text-offsets
```

Each of 18 rounds runs all seven cases in a fresh session per engine. Each
engine order occurs three times. The cases rotate and reverse together across
engines. Each case warms up with 90 edits, then times 2,999 `replaceData`
calls on a new detached Text node with two live Ranges. After each loop the
runner checks every UTF-16 unit, the text getters and all four Range endpoints.
The total sums the seven page timers per session. The runner prints the initial
renderer RSS in MiB before each JSON result. Growth at 250 ms and one second
after the suite includes warmup and checks. Neither sample measures peak RSS.

To compare [detached text reads](../docs/benchmarks.md#reading-textcontent-from-detached-elements),
replace `--text-offsets` with `--text-reads`. Each of 18 rounds rotates nine
trees in the same order on both RV8 builds and Chromium. The second nine rounds
reverse those rotations. Each case warms up with 4,096 reads, then times 98,304
reads. The runner checks the full UTF-16 result, checksum, child count, node
identity and text data after both loops. It samples RSS after 250 ms of idle
time before the suite, 250 ms after the suite and another 750 ms later.

On macOS with Python Playwright and its Chromium headless shell installed, run
`python3 conformance/compare.py target/release/rv8-conformance-renderer`.
Add `--engines chromium webkit firefox` to time all three Playwright browsers
after installing them. To include [Blood Browser](https://github.com/context-dot-dev/blood-browser/releases),
put its `blood-browser` executable on `PATH` and add `blood` to the engine list.
The runner launches it through Playwright's Chromium pipe without a listening
port. It reads the release number from `blood-browser --version` because Blood
advertises a Chromium compatibility version over the protocol. The [five-engine
comparison](../docs/benchmarks.md#blood-shows-less-rss-growth-on-rows)
covers rows, `--row-phases` and `--evaluations`.

Alternatively, use `--baseline /path/to/older-renderer` to alternate two RV8
builds for ten pairs without Playwright. Copy the older release binary before
rebuilding and use the same build settings for both.
Each round starts a fresh process per engine (five rounds with references, ten
with `--baseline`). Each process creates and reads back 5,000 rows after a
500-row warmup. Add `--indexed` to instead read the warmup rows from a static
NodeList 3,000 times. Each read must match the corresponding element from
the parent's children. Use `--strings` to read the attribute and text of each
warmup row 100 times, checking all 100,000 results against expected strings.
Use `--list-properties` to stress property misses on a static NodeList. Page
time includes building 50,000 distinct property names and checking that each
read returns `undefined` and each subsequent `length` read returns 500.
Use `--live-length` to append and remove one child 250 times. After each
mutation, 500 reads of the same `children` collection must return 501 or 500
as appropriate. Page time includes all 500 mutations and 250,000 reads.

Use `--table-edits` to slide a detached 4,096-row log forward 2,048 entries
and back 1,024. Each forward update deletes the first row and appends a new
one with `insertRow()`. Each backward update deletes the last row with
`deleteRow(-1)` and inserts at position zero. Page time covers both loops,
including cell creation and text writes. Host time also includes setup and
checks of the live row count and every cell in order after each phase.
Warmup uses a separate 64-row table.

```sh
python3 conformance/compare.py "$after" --table-edits --baseline "$before"
python3 conformance/compare.py "$after" --table-edits --engines chromium firefox webkit
```

Use `--evaluations` to time 200 sequential evaluations after 20 warmup calls.
Each increments a page counter. The host checks every reply before sending the
next request. Both clocks include automation, so compare RV8 revisions with
`--baseline`. Playwright uses a different transport than RV8's renderer pipe.

Use `--encoder-stream` for 32 sequential 8 KiB ASCII writes after warming up
on a separate two-write stream. Each write has one pending read. Page timing
includes checking every byte and waiting for both ends to close. Host timing
also includes polling. Neither timer measures peak memory.

Use `--encoding` for 500 warmup and 50,000 measured `TextEncoder.encodeInto`
calls instead of rows. Five offset views fit the entire string or truncate it
at and inside UTF-8 scalar boundaries. Each call checks the UTF-16 units read
and bytes written. The harness checks the resulting bytes and guards outside
the write range before and after timing.

Use `--encoding-prefix` to measure the cost of unused input. Fourteen cases
write to offset views of zero to five bytes. Each prefix has a 32-unit ASCII
suffix in warmup and a 262,144-unit suffix in the measured batch. The page
checks every byte, including both guards, and both counts on each of 140
calls. The batch must write 310 bytes. Host time also includes construction
and one preflight pass. A zero page time is below the browser clock's resolution.

Use `--clone` for 100 warmup and
5,000 timed `structuredClone` calls. Each iteration checks a cycle, shared
references, a Map, a Date and independent storage for an offset byte view.
Use `--transfer` for eight warmup transfers on a separate buffer, followed by
128 timed `structuredClone(graph, {transfer: [graph.buffer]})` calls. Each call
moves the same 1 MiB ordinary `ArrayBuffer` into the next graph, with a cycle,
an offset `Uint8Array` and a shared object that references that view.
Every original buffer and view must detach, and constructing a new view on
the detached buffer must throw `TypeError`. Each result must have new graph
identities, preserve the cycle and shared references, and keep the buffer size
and view bounds. Each transfer checks the previous mutations, then mutates
and rechecks both buffer endpoints and both view endpoints through their aliases.
Two bytes outside the view must remain unchanged. Python checks the transfer
and detachment counts, final size and mutation checksum.
Page time includes transfers, mutations and per-transfer validation, but
excludes buffer allocation, initialization and the final graph check. Host time
includes all of that work. Warmup releases its graph before warm RSS without
forcing collection. Loaded RSS retains only the last result graph, not all 128
graphs. Short page times may report zero.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --transfer --engines chromium webkit firefox`.

Run `python3 conformance/compare_transfers.py "$before" "$after" --smoke > transfers.jsonl`
for one round across both RV8 builds, Chromium, Firefox and WebKit. Omit `--smoke`
for six rounds. Each host request times 32 × 1 MiB resizable transfers, fixed
transfers or resizable copies, including automation and per-call checks but
excluding setup and the final byte scan. Only RV8 on macOS reports current
and lifetime peak physical footprint before and after each request.

Use `--response` for 100 warmup and 2,000 timed empty `Response` constructions.
Each iteration checks the alternating status, `ok`, `bodyUsed` and null body.
This isolates the cost of an unused stream and excludes network and body reads.
Use `--urls` for 100 warmup and 2,000 timed `new URL()` constructions with
distinct HTTP paths, queries and fragments. Each iteration reads and checks
`href`, `pathname`, `search` and `hash`. Python independently checks the count
and checksum of the field lengths. The workload never reads `searchParams`,
so it measures the cost of URLs whose `URLSearchParams` is unused.
Use `--hyperlinks` for 512 warmup and 8,192 timed reads alternating between
an anchor and an area. Every 256 iterations the page changes the document
base and both relative links. Each iteration checks `href`, `pathname`,
`search` and `hash`. Host timing includes fixture creation and cleanup.
Use `--reflected-urls` for 512 warmup and 8,192 timed reads per property:
`q.cite`, `blockquote.cite`, `link.href` and `input.src`. Each uses a fresh
inert document. The base changes every 256 reads and the relative attribute
every 512. Every read must match the expected absolute URL.
Use `--query-appends` for 128 warmup and 2,048 timed `searchParams.append()`
calls on a URL with an existing query and fragment. Page timing includes the
final `href` read. Host timing also includes checking every encoded pair.
Use `--query-sorts` and `--query-resorts` together. Each warms up with 50 sorts
on a separate URL, then times 500 sorts of 256 pairs and a `pathname` read
after each sort. The first keeps the query unchanged. The second deletes the
first pair and appends a replacement before four out of every five sorts.
Both check the full query, stable duplicate order and fragment before and
after timing. For example:

```sh
for workload in query-sorts query-resorts; do
    python3 conformance/compare.py "$renderer" --"$workload" --engines chromium webkit firefox
done
```

Use `--node-contains` for six 10,000-call batches on trees of depth 512.
It checks identity, parent and distant ancestor hits, a leaf miss, a
connectivity mismatch and an unrelated subtree in the same document. Each
case warms up with 2,000 calls. `--node-equality` warms up with 256 calls
per case, then compares a detached 16-card tree and an eight-attribute leaf
with themselves, an equal clone, and clones with a changed first or last
text node. Read the call count next to each result before comparing cases.
Both modes rotate case order and check every batch's hit count. Page timing
excludes tree setup and host timing includes evaluation and result checks.

Use `--collections` for 50 warmup and 20,000 timed `querySelectorAll` calls
on two children. The selectors alternate. Each result must be a distinct
one-element list containing the expected node. Compare with `--indexed`,
which repeatedly reads an existing collection instead of creating new ones.

Use `--collection-keys-small` for 8,192 `Reflect.ownKeys` calls on eight
children with unique IDs. `--collection-keys-unique`, `--collection-keys-mixed`
and `--collection-keys-plain` each run 16 calls on 3,000 children with unique
IDs, mixed HTML/SVG and repeated names, or no names. All four warm up twice
on a separate collection. Page time includes counting the keys. Host time
also includes building the tree and returning the last key list. Python
checks the total and exact final order independently, outside both timers.

Use `--live-tags` for 80 warmup and 20,000 timed `getElementsByTagName` calls
that alternate `i` and `b` on one detached root. Each call checks the length
and exact indexed element identities, including nested descendants in tree order.
The root is itself an `i` and must not appear in its own results.
At quarter intervals, the loop appends a descendant, reorders siblings and
removes a subtree. Results retained before timing must update after every
mutation and still match at the end. Collection object identity is unrestricted.
Both timers include mutations and validation but exclude tree construction.
Warmup uses a separate tree and releases its closure before warm RSS without
forcing garbage collection. Loaded RSS retains the measured root, removed
subtree and original live results. Short page times may report zero.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --live-tags --engines chromium webkit firefox`.

Use `--observer` for 100 warmup and 10,000 timed text-node `data` changes
under a chain of 100 detached descendant elements. A live `MutationObserver`
watches character data, including old values, in a separate detached tree.
Each iteration alternates two strings and checks the value read back; Python
checks the change count and string-length checksum. After timing, the observer
must have zero unrelated records. Changing its own text node must then yield
exactly one `characterData` record with the original target and correct
`oldValue`. The observed text and both trees' detachment are also checked.
Both timers exclude tree construction, string setup and observer registration.
Page time excludes record checks and the positive observed mutation; host time
includes them. Records are drained synchronously with `takeRecords()`, so this
does not measure callback delivery. Warmup uses separate trees and disconnects
and releases its observer and closures before warm RSS, without forcing garbage
collection. Loaded RSS retains both measured trees and their live observer.
Short page times may report zero.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --observer --engines chromium webkit firefox`.

`--normalize-history` merges 2,048 adjacent 64-byte text nodes. An observer
on the first node requests `characterDataOldValue`. The page timer covers
`normalize()` alone. The host timer includes setup, draining the records and
checking the merged text and record count. The runner keeps all 2,047 records
alive through the RSS sample, then changes the surviving node and checks every
old value against the expected prefix. Reading those strings earlier would
include conversion to JavaScript strings in the memory measurement.

```sh
python3 conformance/compare.py "$after" --normalize-history --baseline "$before"
python3 conformance/compare.py "$after" --normalize-history --engines chromium webkit firefox
```

On a busy M5 Pro, five fresh processes per engine gave these medians **before**
the shared-prefix change. RV8 used release `310d661` with Servo `2b6697ad2`.
RSS covers the RV8 renderer or the reference browser's process tree, so compare
changes within an engine. The runner has no WebKit process-tree sample.

| Engine | Page ms [min, max] | Host ms | RSS change MiB |
|---|---:|---:|---:|
| RV8 | 43.21 [34.67, 55.88] | 57.65 | 155.83 |
| Chromium 151 | 21.90 [21.20, 22.60] | 30.57 | 144.16 |
| WebKit 26.5 | 34.00 [32.00, 36.00] | 51.63 | unavailable |
| Firefox 153 | 121.00 [82.00, 161.00] | 155.38 | 286.50 |

In a separate ten-pair **debug** experiment, the candidate shared text prefixes
across consecutive records. Median RSS growth fell from 155.64 to 7.73 MiB
and page time from 96.18 to 55.56 ms. Both fell in every pair. These builds
also contained other experimental changes. They do not establish release speed.

Use `--observer-filter` to time 2,000 alternating text writes under 128 detached
elements. An attributes-only observer watches the entire subtree. Before timing,
an attribute change must reach the observer. After timing, the runner checks
the final text and verifies that no text records arrived. It then switches to
character data and checks all 31 old values with subtree observation enabled
and zero records with it disabled. Both timers exclude setup and controls.
Warmup uses 100 writes on a separate tree. Both runs disconnect the observer
and release the tree before sampling memory, without forcing collection.

Use `--text-writes` for 100 warmup and 15,000 timed `.data` writes on distinct,
preallocated detached text nodes with no ranges. Each node receives one write,
alternating the Latin1 strings `text even` and `café odd` (the latter includes
a non-ASCII character). Every resulting value and node's detachment are checked
after the page timer; Python checks the node count and string-length checksum.
A separate detached text node then gets a live Range with nonzero start and
end offsets. Replacing its `.data` must keep both boundary containers and reset
both offsets to zero. This positive check is outside page timing and creates
the Range only after the timed writes.
Both timers exclude node allocation and string setup. Page time includes only
the write loop; host time includes readback validation and the positive Range
check. Warmup uses separate nodes and releases its closure before warm RSS,
without forcing garbage collection. Loaded RSS retains all measured nodes
through their closure. Short page times may report zero.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --text-writes --engines chromium webkit firefox`.

Use `--text-replace-unpaired` to [measure edits before lone surrogates](../docs/benchmarks.md#editing-a-prefix-no-longer-decodes-an-untouched-tail).
After 32 warmup edits on a different node, the page replaces two letters
16,384 times and checks each substring. The untouched tail repeats `x\uD800yz`
4,096 times. The host timer also includes setup, the exact final string and
both live Range offsets. `--text-replace` uses well-formed Unicode and only
512 edits, so compare builds within each workload.

```sh
python3 conformance/compare.py "$after" --text-replace-unpaired --baseline "$before"
python3 conformance/compare.py "$after" --text-replace-unpaired --engines chromium webkit firefox
```

Use `--split-tail` and `--split-interior` to [compare text splits](../docs/benchmarks.md#splitting-the-last-text-node-skips-a-sibling-walk).
Each page warms up on 32 siblings, then calls `splitText(0)` 256 times after
16,384 siblings. A collapsed Range must follow the emoji at every split.
The interior case adds one trailing comment. The host timer includes setup
and checking every sibling, the final node count and the Range endpoint.

```sh
for workload in split-tail split-interior; do
    python3 conformance/compare.py "$after" --"$workload" --baseline "$before"
    python3 conformance/compare.py "$after" --"$workload" --engines chromium webkit firefox
done
```

Use `--selectors` for 200 warmup and 16,000 timed selector calls on six
detached elements. Four valid selector strings alternate over 4,000 iterations.
They combine child and descendant combinators, classes, attribute operators,
`:not()` and `:nth-child()`. Each iteration checks the exact `querySelector()`
and `closest()` node identities, a positive `matches()` and a negative `matches()`.
The tiny tree keeps traversal short so the workload focuses on repeated selector
parsing and matching, though engines may cache parsed selectors.
Both timers exclude DOM creation, selector strings and expected identities.
Page time also excludes 60 checks after class mutation, sibling reordering and
removal. Host time includes those checks. Warmup uses a separate tree and
releases its closure before warm RSS, without forcing garbage collection.
Loaded RSS retains all six measured elements, including the removed subtree.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --selectors --engines chromium webkit firefox`.
Short page times can fall within one browser clock tick and report zero.

Use `--scoped-controls` to query four controls in a nested form 2,048 times
while an unrelated element changes its ID after 8,192 spans. Compare with
`--scoped-controls-clean` to isolate the cost of those writes. Each query
checks all four identities in order. After timing, moving a control and a
duplicate ID must update form ownership and ID lookup without changing the
earlier snapshot. Warmup uses 32 reads on a separate form.

Use `--direct-deep` and `--direct-wide` to compare 256 pairs of `:scope > .hit`
and `:scope > button` queries on detached trees. Both have 4,098 descendants.
The deep tree has 34 direct children, the wide tree 4,098. After 16 warmup
pairs on a separate tree, each timed query checks the same two buttons.
Moving one under a `div` must then change new results but preserve old ones.
All four workloads exclude setup and final mutation checks from both timers.
They release the test trees before the RSS sample without forcing collection.

Run `python3 conformance/compare.py target/release/rv8-conformance-renderer --closest-class --baseline /path/to/older-renderer`
for 512 warmup calls and two timed batches of 16,384 `closest()` calls each.
Use `--closest-id` instead to exercise single ID selectors. Both workloads
check hits by identity and misses against `null` at depths 2 and 129. Between
batches the root loses its matching class or ID and its first child gains the
other one. Only host time includes the writes. Both timers exclude detached
tree construction.

Use `--events` for 50 warmup and 20,000 timed real `new Event()` constructions.
Each iteration checks unique identity, the Event prototype, a distinct type,
alternating initialization flags, initial dispatch state, and cancellation.
It also checks that `isTrusted` is false and has an own, enumerable,
non-configurable getter with no setter or data value. Repeated descriptor reads
must return the same getter, and calling that getter must return false.
Python independently checks the construction count, unique count, and value checksum.
The same script runs on every engine. It retains all measured events for the
loaded RSS sample and releases warmup events before the warm RSS sample.
No events are dispatched, so this measures construction and validation, not handlers.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --events --engines chromium webkit firefox`.

Use `--listeners` for 100 warmup and 20,000 timed dispatches of one reusable
`Event` on one `EventTarget`. The target has one function listener and one object
with a `handleEvent` method, for 40,000 measured listener calls. Every call checks
the exact event identity and `currentTarget`. The function's `this` must be the
target, while the method's `this` must be the listener object. After each dispatch,
both call counts must increase by exactly one, dispatch must return true, and
`currentTarget` must be null again. Validation failures are checked outside the
callbacks because `dispatchEvent` does not rethrow listener exceptions.
Both timers exclude event construction, target construction and registration.
They include dispatch and validation. Warmup uses a separate target and event,
then releases its closure before warm RSS without forcing garbage collection.
Loaded RSS retains the measured target, event and both listeners through their
closure. Short page times may report zero. This workload uses the same rotating
engine order and `--baseline` comparisons as the other workloads.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --listeners --engines chromium webkit firefox`.

`--input-events` dispatches one synthetic `mousemove` 10,000 times across 100
connected text inputs. Half fail their pattern. The form verifies the target
and event identity on each dispatch. After timing, the runner checks unchanged
values, validity and backward selections, and rejects any input or change event.
Warmup sends 500 events to a separate form and removes it before sampling RSS.

Use `--touch-lists` for 50 warmup and 5,000 timed
`new TouchEvent('')` calls. The timed loop retains each event
in an array and checks only its initial Event properties; it never reads
`touches`, `targetTouches` or `changedTouches`. After page timing, the first
and last events must each expose three distinct empty TouchLists. Repeated
reads must preserve each list's identity, and none of those six lists may be
shared. Each list must have length zero, `item(0) === null` and no indexed
element. Event identities are also checked after page timing. Host time
includes these checks. The measured array remains reachable for loaded RSS;
warmup references are cleared before warm RSS, without forcing collection.
Use Chromium (the default) or a baseline with the constructor. The tested
desktop Firefox and WebKit builds do not support this constructor.

For equivalent work across engines, `--drag-events` runs the same loop with
`document.createEvent('DragEvent')`. After timing it checks distinct identities
and verifies mouse inheritance, zero client X and null data transfer on both ends.
Run `python3 conformance/compare.py target/release/rv8-conformance-renderer --drag-events --engines chromium webkit firefox`.

Use `--file-lists` for 50 warmup and 2,000 timed detached inputs. The timed
loop creates each input, sets `type` to `file`, reads `.files` once and stores
both objects. It never opens a file picker or clones a list. After page timing,
each input must return the same list on a second read, and distinct inputs
must have distinct lists. Every list must have `FileList.prototype`, length
zero and no element at index 0. At indices 0 and 1, bracket reads must return
`undefined` and `item()` must return `null`. Host time includes validation.
Warmup references are cleared before warm RSS without forcing collection.
Loaded RSS retains all measured inputs and lists.
Use `--file-controls` as the connected control. Each iteration also appends
the input to the document after reading `.files`. The harness checks connection
and list identity after timing. This includes insertion but does not time paint.

`--form-values` writes `.value` 200,000 times across 100 text and 100 password
inputs. Every tenth input alternates between two strings. The other 180 inputs
receive their current value and must preserve their backward selection. After
timing, the harness checks cursor positions, values and the dirty value flag
against two untouched controls. Host time includes these checks. Both timers
exclude setup, but the RSS change includes the controls. Warmup uses 400 writes.

`--form-checks` measures `form.checkValidity()` on 128 required text inputs
inside 12 nested `div` elements. It times 256 calls with all fields valid,
then 256 with the first and last empty. A capturing listener checks the 512
`invalid` events for target order, cancelability and lack of bubbling.
Host time includes construction, disabling the first input, repairing the last,
checking the form is valid again and removing it. RSS is sampled after removal.
Warmup runs eight calls per phase on a separate form.

```sh
python3 conformance/compare.py "$after" --form-checks --baseline "$before"
python3 conformance/compare.py "$after" --form-checks --engines chromium webkit firefox
```

`--selected-index` uses a detached multiple select with 1,024 options, half
inside an optgroup. It alternates selecting the last option and clearing the
selection 256 times, checking the index 16 times after each change. Separate
phases read the last, missing and first selections 4,096 times each. Host time
also covers setup, moving options and checking the live selected-options list.
The page clock excludes those checks. Warmup uses a separate 32-option select.

```sh
python3 conformance/compare.py "$after" --selected-index --baseline "$before"
python3 conformance/compare.py "$after" --selected-index --engines chromium webkit firefox
```

`--option-index` measures each option's own position. Eight forward and reverse
walks check 16,384 positions in a detached select with 1,024 options, alternating
16 direct children and 16 inside a group. The host clock includes setup and
checks after moving options within a group, between selects and out of the tree.
Warmup uses two walks in each direction on a separate 64-option select.

```sh
python3 conformance/compare.py "$after" --option-index --baseline "$before"
python3 conformance/compare.py "$after" --option-index --engines chromium webkit firefox
```

To [compare sibling order and live Range updates](../docs/benchmarks.md#sibling-order-and-live-range-updates-take-less-time-on-both-macs), run:

```sh
for workload in order-cluster order-distant order-edges; do
    python3 conformance/compare.py "$after" "--$workload" --baseline "$before"
    python3 conformance/compare.py "$after" "--$workload" --engines chromium firefox webkit
done
```

`--order-cluster` and `--order-distant` check 65,536 calls to
`compareDocumentPosition` in both directions among 4,096 detached siblings.
Index gaps are 2 to 9 and 1,536 to 1,543 respectively. A final move must reverse
the reported order. `--order-edges` alternates 16,384 removals of the second
and penultimate nodes, checking the live Range end after every removal.
Host time includes setup and checks of the surviving nodes and detached ones.
Each workload warms up with 128 operations on a separate tree. The measured
nodes remain reachable when the runner samples RSS.

`--range-clone` copies the two middle children of a detached 2,048-child
element with `Range.cloneContents()`. Compare **clone µs/call**. Engines run
different numbers of calls because the batch grows until it takes at least
30 ms or reaches the call limit. Host time includes setup and checks for
independent copies, live offsets after insertion and partially selected text.

```sh
python3 conformance/compare.py "$after" --range-clone --baseline "$before"
python3 conformance/compare.py "$after" --range-clone --engines chromium firefox webkit
```

Use `--range-clone-rss` to compare memory at a fixed amount of work. The runner
checks and drops two warmup copies, then keeps 8,192 two-child fragments alive
through the RSS sample. It checks the source boundaries, child order, and
identity of every copy after sampling. Both timers exclude setup and checks.
The RSS change includes allocator and garbage collector effects.

```sh
python3 conformance/compare.py "$after" --range-clone-rss --engines chromium firefox webkit
```

`--range-delete-middle` deletes two children at offset 256, 320 times in each
of 32 detached fragments. The page timer includes the 10,240 deletions and
checks of both range endpoints and the next sibling. The host timer also
includes building the fragments and checking all 12,288 surviving nodes in
order. The runner warms up on a separate fragment. RSS includes setup and
can change with garbage collection. The shorter `--range-delete` control
deletes near the front and can round to zero on browser clocks.

```sh
python3 conformance/compare.py "$after" --range-delete-middle --baseline "$before"
python3 conformance/compare.py "$after" --range-delete-middle --engines chromium firefox webkit
```

`--article-edits` highlights four phrases in each of 96 editable paragraphs.
The page timer covers selection, cloning, splitting text, replacing each phrase
with a `mark` and selecting its contents. The host timer also covers setup,
removal, transfer and checks of the full markup and final selection. Warmup uses
eight separate paragraphs. RSS is sampled after removal, not at peak usage.
This measures scripted edits, not keystrokes or paint.

```sh
python3 conformance/compare.py "$after" --article-edits --baseline "$before"
python3 conformance/compare.py "$after" --article-edits --engines chromium firefox webkit
```

`--textarea-values` assigns the same 64 KiB multiline string to a detached
textarea 200 times. The harness checks that a backward selection survives,
that the first write sets the dirty flag, and that a changed last character
moves the caret. Setup also checks that CRLF and LF yield the same API value.
Only the equal writes count toward page time. Warmup uses ten writes.

`--textarea-entities` parses 16 detached fragments, each containing one textarea
with 1,024 copies of `aé&#x1F642;中&copy;` (6,144 decoded UTF-16 units).
`--textarea-siblings` splits the same text across 16 textareas per fragment to
shorten each growing prefix. `--div-entities` parses one div per fragment without
an editor, using 128 fragments to keep the timer readable. Compare builds within
each workload, not raw batch times across workloads.

```sh
for case in textarea-entities textarea-siblings div-entities; do
  python3 conformance/compare.py "$after" "--$case" --baseline "$before"
  python3 conformance/compare.py "$after" "--$case" --engines chromium
done
```

Warmup parses one fragment with 16 copies. Page time covers only `innerHTML`
assignments. Host time includes setup and checks of sibling counts, exact text,
textarea values, defaults, lengths and selection. Loaded RSS retains the parsed
fragments, not the warmup references.

`--fractional` writes 250,000 distinct fractional values to one `DOMRect.x`
and reads each back. The harness verifies their sum and the final value.
The 5,000 warmup values lie outside the measured range so a renderer that
interns numbers cannot reuse the measured entries from warmup.

`--rotating-rects` repeats that workload across eight preallocated rectangles
in rotation. It checks the sum and each final coordinate, so a fast path for
one receiver cannot hide incorrect writes to another.

`--pattern-values` changes one connected input 20,000 times under the same
`[A-Z]{2}[0-9]{4}` constraint. Each write reads `patternMismatch` from the
original validity object. The harness expects 14,000 mismatches across the
prefixes, full matches, extra suffixes and deletions. It removes the warmup
input after 100 writes.

`--file-labels` toggles `.multiple` 10,000 times across 100 connected empty
file inputs. All inputs start with `multiple` false. Each of 100 passes sets
every input to the opposite flag, so every assignment changes its value.
The timed loop reads back every flag and counts the true results to reject
missing intermediate changes. After page timing, the harness checks connection,
input types, final flags and reflected attributes, empty values, and the identity
and emptiness of each input's original, distinct FileList. No files or values
are assigned, and no file picker opens. Both timers exclude control creation
and insertion. Host time includes final checks. Warmup uses 400 toggles on
separate controls, then removes those controls and releases their closure before
warm RSS without forcing collection. Loaded RSS retains the measured controls
and lists. Neither timer measures label paint. Run
`python3 conformance/compare.py /path/to/new-renderer --file-labels --baseline /path/to/old-renderer`
to compare two builds in ten alternating pairs.

`--drag-files` reads `DataTransfer.files` 256 times from a store with a text
item and one 128 KiB file. Each read checks the list length, file name, type
and size. Only metadata is requested. Host time includes creating the store
and file. Page time excludes setup. The page retains the store after timing
and releases a separate eight-read warmup store before measuring RSS.

Use `--handlers` for 50 warmup and 5,000 timed detached buttons, all with the
same ordinary, non-strict `onclick` attribute. Only every fifth button's
handler is read and called directly with `.call(button, event)`; no event is
dispatched. The 1,000 calls must resolve the element's lexical `id`, receive
the exact event argument and use the button as `this`. Repeated reads must
return the same function, distinct buttons must have distinct handlers, and
the call log must show no invocations from attribute assignment or reads.
Python independently checks the button, handler and invocation counts and
the returned IDs' length checksum. Timing includes creation, attribute setup,
selected handler reads, calls and validation, but excludes the shared event's
construction. All buttons and the call log remain reachable for loaded RSS;
warmup references are released before warm RSS (without forcing collection).
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --handlers --engines chromium webkit firefox`.
Use `--frames` for three warmup loads followed by 50 sequential navigations of
one iframe on a loopback HTTP server. Each child appends its query string to
local storage. Python checks the exact sequence and load count so missing or
reordered scripts cannot look fast. Page time ends on the last load; host time
includes polling and removing the iframe. RSS is sampled 500 ms after removal,
without forcing garbage collection. This includes HTTP and storage costs.

Use `--frame-count` to isolate 100,000 `window.length` reads with 16 blank
iframes after 1,000 warmup reads. The host timer includes removing one frame
and checking that the count falls to 15. Both timers exclude frame creation.

Use `--window-names` for 10,000 reads over 100 div IDs after 500 warmup reads.
Each lookup must return the original element. Page time excludes DOM setup and
the subsequent rename and removal checks. Host time includes those checks.
Loaded RSS includes the remaining 98 elements and references to both removed ones.

Use `--fragment-ids` for 10,000 `DocumentFragment.getElementById()` reads over
1,000 distinct divs with unique IDs in a detached fragment. Each element is
read ten times, and every read must return the original element. Both timers
exclude fragment construction. Page time also excludes checks of duplicate-ID
tree order after reordering and removal, ID property changes, and ID attribute
removal and restoration. Host time includes those checks. The script verifies
that the document cannot find the detached IDs and rechecks every fragment ID
after the mutations. Warmup uses a separate 1,000-element fragment with 100
timed reads and the same mutation checks, then releases its closure without
forcing garbage collection. Loaded RSS retains the measured fragment's 999
remaining elements and a reference to the removed original element.
For example, run `python3 conformance/compare.py target/release/rv8-conformance-renderer --fragment-ids --engines chromium webkit firefox`.
Short page times can fall within one browser clock tick and report zero.

Use `--images` for 50 warmup and 1,000 timed detached `new Image(width, height)`
constructions. Each iteration checks unique identity, the image prototype,
detachment, empty `src`, and the dimensions as properties and attributes.
The images remain detached and never receive a `src`, so no image requests run.
Use `--srcset` to stress long candidate lists at device pixel ratio 1. After
10 warmup images, each of 200 detached images gets 512 densities and a second
1x candidate. Page timing starts after string setup and ends when all decode
promises resolve. The host timer includes polling and checks that every image
selected the first 1x GIF, completed and decoded at 1×1. The images remain
reachable for the loaded RSS sample. Use `--srcset-short` as a control with
only 1x, 2x, 3x and duplicate 1x. Both measure selection through decode,
not typical page latency or 200 distinct network fetches.
Use `--detached` for 50 warmup and 1,000 timed changes to a connected element's
width. Each change is followed by both size reads on a detached, sourceless
image created with `createElement`, so older builds without `new Image()` can
run the same workload. The final connected width is checked outside page timing.
The page timer excludes setup; the automation round
trip includes it. Neither measures startup or painting.

The script samples resident memory for RV8's renderer and the Chromium and
Firefox process trees. It identifies Chromium through CDP and Firefox as the
Playwright driver's new child. It skips WebKit because macOS runs its web
processes outside that tree. Summed RSS can count shared pages twice. Compare
changes under load, not absolute renderer versus whole-browser memory.
