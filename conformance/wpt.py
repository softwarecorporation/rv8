"""Run pinned WPT testharness pages in fresh RV8 renderer processes."""

import argparse
import http.client
import json
import math
import mimetypes
import os
import queue
import re
import runpy
import select
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import ExitStack, closing
from email.utils import formatdate
from html import escape
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urlsplit

# Match pinned tools/wptserve/wptserve/server.py: header-values sends 253 fields.
http.client._MAXHEADERS = max(http.client._MAXHEADERS, 512)

ROOT = Path(__file__).resolve().parents[1]
WPT = (ROOT / 'third_party/servo/tests/wpt/tests').resolve()
RENDERER = ROOT / 'target/release/rv8-conformance-renderer'
SPECULATIVE = 'html/syntax/speculative-parsing/'
UUID_PATTERN = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
DOCUMENT_SUFFIXES = ('.html', '.htm', '.xhtml', '.xml', '.svg')
# Static window coverage only: no workers, substituted hosts, or HTTPS setup.
# The batteries also exercise platform objects; keep their failures visible.
STRUCTURED_CLONE_MINIMUMS = {
    'html/webappapis/structured-clone/structured-clone.any.html': 152,
    'webmessaging/message-channels/dictionary-transferrable.any.html': 1,
    'webmessaging/Channel_postMessage_clone_port.any.html': 2,
    'html/infrastructure/safe-passing-of-structured-data/messagechannel.any.html': 152,
    'html/infrastructure/safe-passing-of-structured-data/window-postmessage.window.html': 152,
    'html/infrastructure/safe-passing-of-structured-data/transfer-errors.window.html': 17,
    'html/infrastructure/safe-passing-of-structured-data/shared-array-buffers/no-coop-coep.https.any.html': 5,
    'html/webappapis/scripting/processing-model-2/integration-with-the-javascript-agent-formalism/requires-failure.https.any.html': 1,
    'webmessaging/Channel_postMessage_clone_port_error.any.html': 1,
    'webmessaging/Channel_postMessage_DataCloneErr.any.html': 1,
}
OFFSCREEN = 'html/canvas/offscreen/manual/the-offscreen-canvas/offscreencanvas'
OFFSCREEN_MINIMUMS = {
    f'{OFFSCREEN}.constructor.html': 3,
    f'{OFFSCREEN}.getcontext.html': 8,
    f'{OFFSCREEN}.resize.html': 10,
    f'{OFFSCREEN}.transfer.to.imagebitmap.html': 6,
    f'{OFFSCREEN}.transferrable.html': 5,
}
# Includes local HTTP and data URL fetches, without dynamic server scripts.
RESPONSE_MINIMUMS = {
    'fetch/api/response/json.any.html': 2,
    'fetch/api/response/response-body-read-task-handling.html': 2,
    'fetch/api/response/response-consume.html': 40,
    'fetch/api/response/response-consume-empty.any.html': 14,
    'fetch/api/response/response-consume-stream.any.html': 15,
    'fetch/api/response/response-error-from-stream.any.html': 14,
    'fetch/api/response/response-error.any.html': 10,
    'fetch/api/response/response-form-data.html': 14,
    'fetch/api/response/response-from-stream.any.html': 3,
    'fetch/api/response/response-headers-guard.any.html': 1,
    'fetch/api/response/response-init-001.any.html': 9,
    'fetch/api/response/response-init-002.any.html': 8,
    'fetch/api/response/response-init-contenttype.any.html': 18,
    'fetch/api/response/response-static-error.any.html': 2,
    'fetch/api/response/response-static-json.any.html': 16,
    'fetch/api/response/response-static-redirect.any.html': 11,
    'fetch/api/response/response-stream-bad-chunk.any.html': 6,
    **{f'fetch/api/response/response-stream-disturbed-{i}.any.html': 12 for i in range(1, 6)},
    'fetch/api/response/response-stream-disturbed-6.any.html': 5,
    'fetch/api/response/response-stream-disturbed-by-pipe.any.html': 2,
    'fetch/api/response/response-stream-with-broken-then.any.html': 6,
}
BLOB_URL_MINIMUMS = {
    'fetch/range/blob.any.html': 27,
    'FileAPI/url/url-format.any.html': 6,
    'FileAPI/url/url-with-fetch.any.html': 16,
    'FileAPI/url/url-with-xhr.any.html': 14,
}
FORM_DATA_TESTS = {
    'append': 7, 'constructor': 1, 'delete': 3, 'foreach': 4, 'get': 6,
    'has': 3, 'iteration': 3, 'set-blob': 5, 'set': 7,
}
FORM_DATA_WORKERS = {f'xhr/formdata/{name}.any.worker.html': n for name, n in FORM_DATA_TESTS.items()}
DOM_EXCEPTION_TESTS = {
    'constants': 51, 'constructor-and-prototype': 3, 'constructor-behavior': 46,
    'custom-bindings': 15, 'is-error': 1,
}
DOM_EXCEPTION_WORKERS = {
    **{f'webidl/ecmascript-binding/es-exceptions/DOMException-{name}.any.worker.html': n
       for name, n in DOM_EXCEPTION_TESTS.items()},
    # Only the window variant can throw an exception from document.createElement().
    'webidl/ecmascript-binding/es-exceptions/DOMException-stack-accessor.any.worker.html': 8,
    'webidl/ecmascript-binding/es-exceptions/rv8-domexception-name.any.worker.html': 1,
}
ENCODING_TESTS = {
    'api-basics': 6, 'api-surrogates-utf8': 6,
    'textencoder-utf16-surrogates': 7, 'textencoder-constructor-non-utf': 79,
}
ENCODING_WORKERS = {f'encoding/{name}.any.worker.html': n for name, n in ENCODING_TESTS.items()}
JSON_WORKERS = {
    'fetch/api/response/json.any.worker.html': 2,
    'fetch/api/response/rv8-json-bom.any.worker.html': 1,
    'xhr/json.any.worker.html': 2,
}
WORKER_MINIMUMS = {
    **FORM_DATA_WORKERS,
    **DOM_EXCEPTION_WORKERS,
    **ENCODING_WORKERS,
    **JSON_WORKERS,
    'dom/abort/AbortSignal.any.worker.html': 2,
    'dom/abort/abort-signal-any.any.worker.html': 14,
    'dom/abort/event.any.worker.html': 16,
    'dom/abort/timeout.any.worker.html': 3,
    'encoding/rv8-encode-into-prefix.any.worker.html': 2,
    'encoding/textdecoder-fatal-streaming.any.worker.html': 8,
    'encoding/textdecoder-mistakes.any.worker.html': 108,
    'FileAPI/url/url-lifetime.html': 2,
    'workers/Worker-terminate-forever.html': 1,
    'workers/Worker-termination-with-port-messages.html': 1,
    'workers/WorkerGlobalScope-close.html': 5,
    'workers/constructors/Worker/terminate.html': 1,
    'workers/dedicated-worker-from-blob-url.window.html': 3,
    'workers/dedicated-worker-parse-error-failure.html': 2,
    'workers/dedicated-worker-runtime-error-is-not-parse-error.html': 3,
    'workers/interfaces/DedicatedWorkerGlobalScope/postMessage/message-event.html': 1,
    'workers/interfaces/DedicatedWorkerGlobalScope/postMessage/structured-clone-message.html': 15,
    'workers/interfaces/DedicatedWorkerGlobalScope/postMessage/second-argument-dictionary.html': 1,
    'workers/interfaces/DedicatedWorkerGlobalScope/postMessage/setting-postMessage.html': 1,
    'workers/interfaces/WorkerGlobalScope/close/incoming-message.html': 1,
    'workers/interfaces/WorkerGlobalScope/close/sending-messages.html': 1,
    'workers/interfaces/WorkerUtils/importScripts/010.html': 1,
    'workers/interfaces/WorkerUtils/importScripts/011.html': 1,
    'workers/interfaces/WorkerUtils/importScripts/012.html': 1,
    'workers/nested_worker_terminate_from_document.html': 1,
}
WORKER_MICROTASK_MINIMUMS = {
    'html/webappapis/microtask-queuing/queue-microtask.any.worker.html': 6,
    'html/webappapis/microtask-queuing/queue-microtask-exceptions.any.worker.html': 1,
    'html/webappapis/microtask-queuing/rv8-domexception-reporting.any.worker.html': 4,
}
TIMER_MINIMUMS = {
    f'html/webappapis/timers/{name}.any{realm}.html': count
    for name, count in (
        ('cleartimeout-clearinterval', 2),
        ('clearinterval-from-callback', 1),
        ('clear-due-timeout', 2),
        ('clear-due-mixed', 1),
    )
    for realm in ('', '.worker')
}
INDEXEDDB_MINIMUMS = {
    'IndexedDB/blob-contenttype.any.html': 1,
    'IndexedDB/blob-composite-blob-reads.any.html': 2,
    'IndexedDB/blob-delete-objectstore-db.any.html': 1,
    'IndexedDB/blob-valid-after-abort.any.html': 1,
    'IndexedDB/blob-valid-after-deletion.any.html': 1,
    'IndexedDB/blob-valid-before-commit.any.html': 1,
    'IndexedDB/bindings-inject-values-bypass.any.html': 2,
    'IndexedDB/cursor-overloads.any.html': 1,
    'IndexedDB/delete-request-queue.any.html': 1,
    'IndexedDB/error-attributes.any.html': 1,
    'IndexedDB/globalscope-indexedDB-SameObject.any.html': 1,
    'IndexedDB/historical.any.html': 15,
    'IndexedDB/idbcursor_iterating.any.html': 1,
    'IndexedDB/idbcursor-advance.any.html': 6,
    'IndexedDB/idbcursor-continue.any.html': 6,
    'IndexedDB/idbdatabase_createObjectStore.any.html': 27,
    'IndexedDB/idbfactory_open.any.html': 29,
    'IndexedDB/idbfactory-open-error-properties.any.html': 1,
    'IndexedDB/idbfactory-open-request-success.any.html': 1,
    'IndexedDB/idbindex-cross-realm-methods.html': 7,
    'IndexedDB/idbobjectstore-cross-realm-methods.html': 11,
    'IndexedDB/idbobjectstore_clear.any.html': 4,
    'IndexedDB/idbobjectstore_deleteIndex.any.html': 1,
    'IndexedDB/idbobjectstore_openCursor_invalid.any.html': 1,
    'IndexedDB/idbrequest_error.any.html': 1,
    'IndexedDB/idbrequest_result.any.html': 1,
    'IndexedDB/interleaved-cursors-small.any.html': 3,
    'IndexedDB/interleaved-cursors-large.any.html': 1,
    'IndexedDB/parallel-cursors-upgrade.any.html': 4,
    'IndexedDB/large-requests-abort.any.html': 4,
    'IndexedDB/list_ordering.any.html': 3,
    'IndexedDB/name-scopes.any.html': 2,
    'IndexedDB/nested-cloning-basic.any.html': 2,
    'IndexedDB/nested-cloning-small.any.html': 6,
    'IndexedDB/nested-cloning-large.any.html': 7,
    'IndexedDB/nested-cloning-large-multiple.any.html': 2,
    'IndexedDB/open-request-queue.any.html': 1,
    'IndexedDB/ready-state-destroyed-execution-context.html': 1,
    'IndexedDB/request-abort-ordering.any.html': 1,
    'IndexedDB/request-event-ordering-small-values.any.html': 1,
    'IndexedDB/request-event-ordering-large-then-small-values.any.html': 1,
    'IndexedDB/request-event-ordering-large-values.any.html': 1,
    'IndexedDB/request-event-ordering-large-mixed-with-small-values.any.html': 1,
    'IndexedDB/string-list-ordering.any.html': 1,
    'IndexedDB/transaction-abort-multiple-metadata-revert.any.html': 3,
    'IndexedDB/value_recursive.any.html': 3,
    'IndexedDB/value.any.html': 8,
    'IndexedDB/writer-starvation.any.html': 1,
    'IndexedDB/transaction-deactivation-timing.any.html': 5,
    'IndexedDB/upgrade-transaction-deactivation-timing.any.html': 3,
    'IndexedDB/abort-in-initial-upgradeneeded.any.html': 1,
    'IndexedDB/close-in-upgradeneeded.any.html': 1,
    'IndexedDB/idbdatabase_close.any.html': 2,
    'IndexedDB/idbversionchangeevent.any.html': 1,
    'IndexedDB/rv8-idbversionchangeevent-init.html': 3,
    'IndexedDB/fire-upgradeneeded-event-exception.any.html': 6,
    'IndexedDB/idbrequest-onupgradeneeded.any.html': 4,
    'IndexedDB/upgrade-transaction-lifecycle-backend-aborted.any.html': 2,
    'IndexedDB/upgrade-transaction-lifecycle-committed.any.html': 2,
    'IndexedDB/upgrade-transaction-lifecycle-user-aborted.any.html': 4,
    'IndexedDB/transaction-abort-object-store-metadata-revert.any.html': 4,
    'IndexedDB/idbobjectstore-rename-abort.any.html': 2,
    'IndexedDB/idbobjectstore-rename-errors.any.html': 6,
    'IndexedDB/idbdatabase_deleteObjectStore.any.html': 3,
    'IndexedDB/idbdatabase-deleteObjectStore-exception-order.any.html': 2,
    'IndexedDB/idbdatabase-transaction-exception-order.any.html': 4,
    'IndexedDB/idbdatabase-createObjectStore-exception-order.any.html': 4,
    'IndexedDB/idbdatabase_transaction.any.html': 5,
    'IndexedDB/transaction_bubble-and-capture.any.html': 1,
    'IndexedDB/idbobjectstore-transaction-SameObject.any.html': 1,
    'IndexedDB/idbobjectstore-add-put-exception-order.any.html': 6,
    'IndexedDB/idbobjectstore-clear-exception-order.any.html': 2,
    'IndexedDB/idbobjectstore-delete-exception-order.any.html': 3,
    'IndexedDB/idbobjectstore-query-exception-order.any.html': 12,
    'IndexedDB/idbcursor_continue_delete_objectstore.any.html': 1,
    'IndexedDB/reading-autoincrement-store.any.html': 3,
    'IndexedDB/idbfactory-deleteDatabase-request-success.any.html': 1,
    'IndexedDB/idbfactory_deleteDatabase.any.html': 4,
    'IndexedDB/get-databases.any.html': 5,
    'IndexedDB/idbtransaction.any.html': 2,
    'IndexedDB/idbtransaction-db-SameObject.any.html': 1,
    'IndexedDB/idbtransaction-objectStore-exception-order.any.html': 1,
    'IndexedDB/idbtransaction-objectStore-finished.any.html': 1,
    'IndexedDB/idbtransaction-oncomplete.any.html': 1,
    'IndexedDB/idbtransaction_abort.any.html': 3,
    'IndexedDB/transaction-lifetime-empty.any.html': 2,
    'IndexedDB/transaction-lifetime.any.html': 2,
    'IndexedDB/transaction-requestqueue.any.html': 1,
    'IndexedDB/transaction-create_in_versionchange.any.html': 1,
    'IndexedDB/transaction-relaxed-durability.any.html': 6,
    'IndexedDB/idbindex_get.any.html': 8,
    'IndexedDB/idbindex_getKey.any.html': 8,
    'IndexedDB/idbindex_count.any.html': 4,
    'IndexedDB/idbindex_getAll-options.any.html': 30,
    'IndexedDB/idbindex_getAll.any.html': 19,
    'IndexedDB/idbindex_getAllKeys-options.any.html': 29,
    'IndexedDB/idbindex_getAllKeys.any.html': 18,
    'IndexedDB/idbindex_getAllRecords.any.html': 29,
    'IndexedDB/idbindex-getAll-enforcerange.any.html': 1,
    'IndexedDB/idbindex-getAllKeys-enforcerange.any.html': 1,
    'IndexedDB/idbindex-query-exception-order.any.html': 12,
    'IndexedDB/idbindex-request-source.any.html': 7,
    'IndexedDB/idbobjectstore-deleteIndex-exception-order.any.html': 3,
    'IndexedDB/request_bubble-and-capture.any.html': 1,
    'IndexedDB/idbindex_tombstones.any.html': 4,
    'IndexedDB/idbcursor-iterating-update.any.html': 2,
    'IndexedDB/idbfactory-open-request-error.any.html': 1,
    'IndexedDB/idbcursor-key.any.html': 3,
    'IndexedDB/idbcursor-primarykey.any.html': 3,
    'IndexedDB/idbcursor-request-source.any.html': 8,
    'IndexedDB/idbcursor-request.any.html': 4,
    'IndexedDB/idbcursor-source.any.html': 2,
    'IndexedDB/idbcursor-direction.any.html': 5,
    'IndexedDB/idbcursor-advance-invalid.any.html': 6,
    'IndexedDB/idbcursor-advance-continue-async.any.html': 4,
    'IndexedDB/idbcursor_continue_invalid.any.html': 1,
    'IndexedDB/idbindex_indexNames.any.html': 1,
    'IndexedDB/idbindex_keyPath.any.html': 3,
    'IndexedDB/idbindex-objectStore-SameObject.any.html': 1,
    'IndexedDB/idbobjectstore_index.any.html': 1,
    'IndexedDB/idbobjectstore-index-finished.any.html': 1,
    'IndexedDB/index_sort_order.any.html': 1,
    'IndexedDB/key-conversion-exceptions.any.html': 27,
    'IndexedDB/reading-autoincrement-indexes-cursors.any.html': 4,
    'IndexedDB/reading-autoincrement-indexes.any.html': 6,
    'IndexedDB/reading-autoincrement-store-cursors.any.html': 2,
    'IndexedDB/transaction-abort-index-metadata-revert.any.html': 6,
    'IndexedDB/idbobjectstore_createIndex.any.html': 21,
    'IndexedDB/idbindex_openCursor.any.html': 3,
    'IndexedDB/idbindex_openKeyCursor.any.html': 4,
    'IndexedDB/idbindex_reverse_cursor.any.html': 2,
    'IndexedDB/idbcursor_advance_index.any.html': 8,
    'IndexedDB/idbcursor_continue_index.any.html': 10,
    'IndexedDB/idbcursor_delete_index.any.html': 5,
    'IndexedDB/idbcursor_update_index.any.html': 9,
    'IndexedDB/idbcursor-direction-index-keyrange.any.html': 4,
    'IndexedDB/idbcursor-direction-index.any.html': 4,
    'IndexedDB/idbcursor-continuePrimaryKey-exception-order.any.html': 13,
    'IndexedDB/idbcursor-continuePrimaryKey-exceptions.any.html': 3,
    'IndexedDB/idbcursor-continuePrimaryKey.any.html': 1,
    'IndexedDB/idbindex-multientry.any.html': 3,
    'IndexedDB/idbindex-rename-abort.any.html': 2,
    'IndexedDB/idbindex-rename-errors.any.html': 6,
    'IndexedDB/idbobjectstore_add.any.html': 16,
    'IndexedDB/idbobjectstore_put.any.html': 16,
    'IndexedDB/idbobjectstore_get.any.html': 7,
    'IndexedDB/idbobjectstore_count.any.html': 4,
    'IndexedDB/idbobjectstore_delete.any.html': 7,
    'IndexedDB/idb-explicit-commit.any.html': 12,
    'IndexedDB/idb-explicit-commit-throw.any.html': 1,
    'IndexedDB/transaction-abort-request-error.any.html': 1,
    'IndexedDB/event-dispatch-active-flag.any.html': 4,
    'IndexedDB/fire-error-event-exception.any.html': 17,
    'IndexedDB/fire-success-event-exception.any.html': 6,
    'IndexedDB/transaction-scheduling-across-connections.any.html': 1,
    'IndexedDB/transaction-scheduling-across-databases.any.html': 1,
    'IndexedDB/transaction-scheduling-mixed-scopes.any.html': 1,
    'IndexedDB/transaction-scheduling-ordering.any.html': 1,
    'IndexedDB/transaction-scheduling-ro-waits-for-rw.any.html': 1,
    'IndexedDB/transaction-scheduling-rw-scopes.any.html': 1,
    'IndexedDB/transaction-scheduling-within-database.any.html': 1,
    'IndexedDB/idbfactory_cmp.any.html': 12,
    'IndexedDB/keyorder.any.html': 24,
    'IndexedDB/keypath.any.html': 20,
    'IndexedDB/idbcursor_continue_objectstore.any.html': 8,
    'IndexedDB/idbobjectstore_openCursor.any.html': 1,
    'IndexedDB/idbcursor_advance_objectstore.any.html': 5,
    'IndexedDB/idbcursor-direction-objectstore.any.html': 4,
    'IndexedDB/idbcursor-direction-objectstore-keyrange.any.html': 4,
    'IndexedDB/idbcursor-reused.any.html': 1,
    'IndexedDB/idbobjectstore_openKeyCursor.any.html': 5,
    'IndexedDB/idbcursor-continue-exception-order.any.html': 3,
    'IndexedDB/idbcursor-advance-exception-order.any.html': 3,
    'IndexedDB/clone-before-keypath-eval.any.html': 6,
    'IndexedDB/structured-clone-transaction-state.any.html': 3,
    'IndexedDB/idbcursor_update_objectstore.any.html': 9,
    'IndexedDB/idbcursor_delete_objectstore.any.html': 5,
    'IndexedDB/idbcursor-delete-exception-order.any.html': 3,
    'IndexedDB/idbcursor-update-exception-order.any.html': 4,
    'IndexedDB/idbobjectstore-request-source.any.html': 11,
    'IndexedDB/idbobjectstore_getAll.any.html': 18,
    'IndexedDB/idbobjectstore_getAllKeys.any.html': 16,
    'IndexedDB/idbobjectstore_getKey.any.html': 17,
    'IndexedDB/idbobjectstore-getAll-enforcerange.any.html': 1,
    'IndexedDB/idbobjectstore-getAllKeys-enforcerange.any.html': 1,
    'IndexedDB/idbobjectstore_getAll-options.any.html': 24,
    'IndexedDB/idbobjectstore_getAllKeys-options.any.html': 23,
    'IndexedDB/idbobjectstore_getAllRecords.any.html': 25,
    'IndexedDB/objectstore_keyorder.any.html': 1,
    'IndexedDB/idbkeyrange.any.html': 10,
    'IndexedDB/idbkeyrange-includes.any.html': 11,
    'IndexedDB/idbkeyrange_incorrect.any.html': 7,
    'IndexedDB/delete-range.any.html': 4,
    'IndexedDB/key_valid.any.html': 18,
    'IndexedDB/idbobjectstore_keyPath.any.html': 1,
    'IndexedDB/keypath_maxsize.any.html': 3,
    'IndexedDB/bindings-inject-keys-bypass.any.html': 1,
    'IndexedDB/keypath-exceptions.any.html': 6,
    'IndexedDB/keygenerator.any.html': 21,
    'IndexedDB/transaction-abort-generator-revert.any.html': 2,
    'IndexedDB/key_invalid.any.html': 35,
    'IndexedDB/keypath_invalid.any.html': 24,
    'IndexedDB/keypath-special-identifiers.any.html': 6,
    'IndexedDB/idb_binary_key_conversion.any.html': 5,
    'IndexedDB/idb-binary-key-roundtrip.any.html': 16,
    'IndexedDB/idb-binary-key-detached.any.html': 2,
    'IndexedDB/cursor-overloads.any.worker.html': 1,
    'IndexedDB/idbcursor-direction-index-keyrange.any.worker.html': 4,
    'IndexedDB/idbcursor-direction-index.any.worker.html': 4,
    'IndexedDB/idbcursor-direction-objectstore-keyrange.any.worker.html': 4,
    'IndexedDB/idbcursor-direction-objectstore.any.worker.html': 4,
    'IndexedDB/idbcursor-direction.any.worker.html': 5,
    'IndexedDB/idbindex_openKeyCursor.any.worker.html': 4,
    'IndexedDB/idbobjectstore_openKeyCursor.any.worker.html': 5,
    **{f'IndexedDB/structured-clone.any.html?{start}-{start + 19}': 20
       for start in range(1, 101, 20)},
    'IndexedDB/structured-clone.any.html?101-last': 25,
}
DYNAMIC_IMPORT = 'html/semantics/scripting-1/the-script-element/module/dynamic-import/'
IMPORT_MINIMUMS = {
    DYNAMIC_IMPORT + 'dynamic-imports.html': 1,
    DYNAMIC_IMPORT + 'dynamic-imports-script-error.html': 11,
    DYNAMIC_IMPORT + 'blob-url.any.html': 6,
    DYNAMIC_IMPORT + 'blob-url-workers.window.html': 3,
    DYNAMIC_IMPORT + 'code-cache-base-url.html': 6,
    DYNAMIC_IMPORT + 'delay-load-event.html': 1,
    DYNAMIC_IMPORT + 'inline-event-handler.html': 1,
    DYNAMIC_IMPORT + 'microtasks/basic.any.html': 3,
    DYNAMIC_IMPORT + 'string-compilation-classic.html': 5,
    DYNAMIC_IMPORT + 'string-compilation-module.html': 5,
    DYNAMIC_IMPORT + 'string-compilation-base-url-inline-classic.html': 5,
    DYNAMIC_IMPORT + 'string-compilation-base-url-inline-module.html': 5,
    DYNAMIC_IMPORT + 'string-compilation-base-url-external-classic.html': 5,
    DYNAMIC_IMPORT + 'string-compilation-base-url-external-module.html': 5,
    DYNAMIC_IMPORT + 'string-compilation-other-document.html': 5,
    'workers/Worker-terminate-forever-during-evaluation.html': 7,
    'workers/modules/dedicated-worker-import-failure.html': 6,
    'workers/modules/dedicated-worker-parse-error-failure.html': 2,
    'workers/modules/dedicated-worker-options-type.html': 5,
}
MODULE_METADATA_MINIMUMS = {
    'html/semantics/scripting-1/the-script-element/module/import-meta/import-meta-url.html': 6,
    'html/semantics/scripting-1/the-script-element/module/import-meta/import-meta-resolve-importmap.html': 4,
    'html/semantics/scripting-1/the-script-element/module/import-meta/import-meta-resolve-multiple-scripts.html': 3,
    'html/semantics/scripting-1/the-script-element/module/import-meta/rv8-late-import-map.html': 6,
    'html/semantics/scripting-1/the-script-element/module/top-level-await/rv8-late-element-error.html': 1,
    'html/semantics/scripting-1/the-script-element/module/top-level-await/sibling-imports-not-blocked.any.html': 2,
    'workers/modules/dedicated-worker-import-meta.html': 3,
    'workers/modules/shared-worker-import-meta.html': 3,
}
SCRIPT_ELEMENT = 'html/semantics/scripting-1/the-script-element/'
MODULE_GRAPH_MINIMUMS = {
    SCRIPT_ELEMENT + 'import-attributes/dynamic-import-with-attributes-argument.any.html': 3,
    **{SCRIPT_ELEMENT + 'import-attributes/' + page + '.html': 1 for page in (
        'empty-attributes-clause', 'invalid-import-errors-order', 'invalid-type-attribute-error',
        'unsupported-attribute',
    )},
    SCRIPT_ELEMENT + 'module/imports.html': 5,
    **{SCRIPT_ELEMENT + 'module/' + page + '.html': 1 for page in (
        'nested-imports', 'slow-cycle', 'error-and-slow-dependency', 'specifier-error',
        'dynamic-import/microtasks/with-import-assertions.any',
        'late-namespace-request', 'late-star-export-request', 'currentScript-null',
        'module-vs-script-1', 'module-vs-script-2', 'import-subgraph-404',
        'inline-async-execorder',
        'inline-async-onload', 'inline-no-async-onload', 'inline-defer-onload', 'nomodule-attribute',
    )},
    # Report both legacy precedence failures as-is: web-platform-tests/wpt#53447.
    **{f'{SCRIPT_ELEMENT}module/{group}-{i}.html': 1 for group, count in {
        'single-evaluation': 2, 'duplicated-imports': 2, 'choice-of-error': 3,
        'compilation-error': 2, 'instantiation-error': 8, 'evaluation-error': 5,
        'error-type': 3,
    }.items() for i in range(1, count + 1)},
}
JSON_MODULE_MINIMUMS = {
    SCRIPT_ELEMENT + 'json-module/' + page + '.html': minimum for page, minimum in {
        'charset': 5, 'charset-bom.any': 3, 'invalid-content-type.any': 100,
        'load-error-events': 8, 'module': 1, 'non-object.any': 5, 'parse-error': 1,
        'repeated-imports.any': 5, 'script-element-json-src': 1, 'valid-content-type': 8,
    }.items()
}
# No substituted hosts.
CSS_MODULE_MINIMUMS = {
    SCRIPT_ELEMENT + 'css-module/' + page + '.html': minimum for page, minimum in {
        'charset': 5, 'charset-bom': 3, 'content-type-checking': 5, 'css-module-parse-error': 3,
        'css-module-worker-test': 3, 'import-css-module-basic': 5, 'import-css-module-dynamic': 2,
        'integrity': 2, 'load-error-events': 8, 'relative-urls': 1, 'script-element-css-src': 1,
    }.items()
}

# Pinned static pages, not the data-driven iframe runner or host substitutions.
IMPORT_MAP_MINIMUMS = {
    'import-maps/' + page + '.html': minimum for page, minimum in {
        'multiple-import-maps/already-resolved-dropped': 1,
        'multiple-import-maps/basic': 1,
        'multiple-import-maps/conflict-first-persists': 3,
        'multiple-import-maps/resolution-consistency-in-module-tree': 1,
        'multiple-import-maps/resolution-consistency-in-module-tree-inline': 1,
        'multiple-import-maps/scope-ordering': 1,
        'multiple-import-maps/scope-ordering-reverse': 1,
        'multiple-import-maps/url-resolution-conflict': 1,
        'multiple-import-maps/with-errors': 1,
        'module-map-key': 1,
        'dynamic-module-map-key': 5,
        'static-after-innerText': 1,
        'not-as-classic-script': 5,
        'external-import-map-errors': 3,
        'script-supports-importmap': 2,
        'dynamic-integrity': 12,
        'static-integrity': 5,
        'nonimport-integrity': 10,
        'no-referencing-script-integrity': 1,
        'no-referencing-script-integrity-valid': 1,
        'not-overridden/dynamic': 2,
        'not-overridden/external-script-bare-descendent': 3,
        'not-overridden/external-script-descendent-with-scope': 1,
        'not-overridden/external-script-descendent': 1,
        'not-overridden/prefix': 2,
        'not-overridden/script-descendent': 1,
        'not-overridden/url-resolution-conflict': 1,
        'not-overridden/integrity': 1,
        'acquiring/script-tag-inline': 1,
        'csp/nonce': 1,
        'csp/nonce-failure': 1,
        'csp/hash': 1,
        'csp/hash-failure': 1,
        'csp/unsafe-inline': 1,
    }.items()
}
# All pinned Headers window pages; the original inspect-headers.py handles echoes.
# headers-no-cors registers 19 more tests after loading its static JSON fixture.
HEADER_MINIMUMS = {
    'fetch/api/headers/header-setcookie.any.html': 24,
    'fetch/api/headers/header-values-normalize.any.html': 62,
    'fetch/api/headers/header-values.any.html': 8,
    'fetch/api/headers/headers-basic.any.html': 23,
    'fetch/api/headers/headers-casing.any.html': 4,
    'fetch/api/headers/headers-combine.any.html': 6,
    'fetch/api/headers/headers-errors.any.html': 18,
    'fetch/api/headers/headers-forbidden-override.any.html': 90,
    'fetch/api/headers/headers-no-cors.any.html': 27,
    'fetch/api/headers/headers-normalize.any.html': 3,
    'fetch/api/headers/headers-record.any.html': 13,
    'fetch/api/headers/headers-structure.any.html': 8,
}
# A module that never loads can silently skip registering its tests.
SMOKE_SEARCH_PARAMS = {
    'url/url-searchparams.any.html': 4,
    'url/urlsearchparams-append.any.html': 4,
    'url/urlsearchparams-constructor.any.html': 27,
    'url/urlsearchparams-foreach.any.html': 6,
    'url/urlsearchparams-get.any.html': 2,
    'url/urlsearchparams-getall.any.html': 2,
    'url/urlsearchparams-has.any.html': 4,
    'url/urlsearchparams-set.any.html': 2,
    'url/urlsearchparams-size.any.html': 4,
    'url/urlsearchparams-sort.any.html': 17,
    'url/urlsearchparams-stringifier.any.html': 14,
}
ENCODING_STREAM_MINIMUMS = {
    'encoding/streams/backpressure.any.html': 4,
    'encoding/streams/decode-attributes.any.html': 28,
    'encoding/streams/decode-bad-chunks.any.html': 5,
    'encoding/streams/decode-ignore-bom.any.html': 12,
    'encoding/streams/decode-incomplete-input.any.html': 2,
    'encoding/streams/decode-non-utf8.any.html': 13,
    'encoding/streams/decode-split-character.any.html': 11,
    'encoding/streams/decode-utf8.any.html': 12,
    'encoding/streams/encode-bad-chunks.any.html': 6,
    'encoding/streams/encode-utf8.any.html': 19,
    'encoding/streams/invalid-realm.window.html': 4,
    'encoding/streams/readable-writable-properties.any.html': 2,
    'encoding/streams/realms.window.html': 12,
}
STREAM_MINIMUMS = {
    'streams/idlharness.any.html': 228,
    'streams/piping/abort.any.html': 33,
    'streams/piping/close-propagation-backward.any.html': 16,
    'streams/piping/close-propagation-forward.any.html': 30,
    'streams/piping/error-propagation-backward.any.html': 35,
    'streams/piping/error-propagation-forward.any.html': 32,
    'streams/piping/flow-control.any.html': 5,
    'streams/piping/general-addition.any.html': 1,
    'streams/piping/general.any.html': 14,
    'streams/piping/multiple-propagation.any.html': 9,
    'streams/piping/pipe-through.any.html': 43,
    'streams/piping/then-interception.any.html': 2,
    'streams/piping/throwing-options.any.html': 8,
    'streams/piping/transform-streams.any.html': 1,
    'streams/queuing-strategies-size-function-per-global.window.html': 2,
    'streams/queuing-strategies.any.html': 20,
    'streams/readable-byte-streams/bad-buffers-and-views.any.html': 24,
    'streams/readable-byte-streams/construct-byob-request.any.html': 16,
    'streams/readable-byte-streams/enqueue-with-detached-buffer.any.html': 1,
    'streams/readable-byte-streams/general.any.html': 101,
    'streams/readable-byte-streams/non-transferable-buffers.any.html': 4,
    'streams/readable-byte-streams/patched-global.any.html': 1,
    'streams/readable-byte-streams/read-min.any.html': 24,
    'streams/readable-byte-streams/respond-after-enqueue.any.html': 3,
    'streams/readable-byte-streams/tee.any.html': 39,
    'streams/readable-byte-streams/templated.any.html': 34,
    'streams/readable-streams/async-iterator.any.html': 41,
    'streams/readable-streams/bad-strategies.any.html': 8,
    'streams/readable-streams/bad-underlying-sources.any.html': 22,
    'streams/readable-streams/cancel.any.html': 11,
    'streams/readable-streams/constructor.any.html': 1,
    'streams/readable-streams/count-queuing-strategy-integration.any.html': 4,
    'streams/readable-streams/cross-realm-crash.window.html': 1,
    'streams/readable-streams/default-reader.any.html': 29,
    'streams/readable-streams/floating-point-total-queue-size.any.html': 4,
    'streams/readable-streams/from.any.html': 50,
    'streams/readable-streams/garbage-collection.any.html': 5,
    'streams/readable-streams/general.any.html': 38,
    'streams/readable-streams/global.html': 9,
    'streams/readable-streams/patched-global.any.html': 5,
    'streams/readable-streams/read-task-handling.window.html': 1,
    'streams/readable-streams/reentrant-strategies.any.html': 10,
    'streams/readable-streams/tee.any.html': 26,
    'streams/readable-streams/templated.any.html': 91,
    'streams/transform-streams/backpressure.any.html': 14,
    'streams/transform-streams/cancel.any.html': 11,
    'streams/transform-streams/errors.any.html': 21,
    'streams/transform-streams/flush.any.html': 6,
    'streams/transform-streams/general.any.html': 26,
    'streams/transform-streams/invalid-realm.tentative.window.html': 1,
    'streams/transform-streams/lipfuzz.any.html': 20,
    'streams/transform-streams/patched-global.any.html': 2,
    'streams/transform-streams/properties.any.html': 6,
    'streams/transform-streams/reentrant-strategies.any.html': 11,
    'streams/transform-streams/strategies.any.html': 10,
    'streams/transform-streams/terminate.any.html': 6,
    'streams/transferable/readable-stream.html': 16,
    'streams/transferable/reason.html': 26,
    'streams/transferable/transfer-with-messageport.window.html': 10,
    'streams/transferable/transform-stream-members.any.html': 4,
    'streams/transferable/transform-stream.html': 5,
    'streams/transferable/window.html': 4,
    'streams/transferable/writable-stream.html': 8,
    'streams/writable-streams/aborting.any.html': 65,
    'streams/writable-streams/bad-strategies.any.html': 7,
    'streams/writable-streams/bad-underlying-sinks.any.html': 14,
    'streams/writable-streams/byte-length-queuing-strategy.any.html': 1,
    'streams/writable-streams/close.any.html': 26,
    'streams/writable-streams/constructor.any.html': 13,
    'streams/writable-streams/count-queuing-strategy.any.html': 3,
    'streams/writable-streams/error.any.html': 5,
    'streams/writable-streams/floating-point-total-queue-size.any.html': 4,
    'streams/writable-streams/garbage-collection.any.html': 1,
    'streams/writable-streams/general.any.html': 16,
    'streams/writable-streams/properties.any.html': 8,
    'streams/writable-streams/reentrant-strategy.any.html': 7,
    'streams/writable-streams/start.any.html': 8,
    'streams/writable-streams/write.any.html': 13,
}

SMOKE_REFLECTION = {
    'html/dom/reflection-embedded.html': 8922,
    'html/dom/reflection-forms-weekmonth.html': 1579,
    'html/dom/reflection-forms.html': 8271,
    'html/dom/reflection-grouping.html': 5358,
    'html/dom/reflection-misc.html': 4877,
    'html/dom/reflection-obsolete.html': 2621,
    'html/dom/reflection-tabular.html': 6116,
    'html/dom/reflection-text.html': 10202,
}

DIALOG = 'html/semantics/interactive-elements/the-dialog-element/'
# Programmatic cancellation needs no testdriver input or trusted Escape key.
DIALOG_REQUEST_CLOSE_MINIMUMS = {
    DIALOG + 'dialog-requestclose.html': 75,
    DIALOG + 'dialog-requestclose-2.html': 1,
    DIALOG + 'dialog-requestclose-3.html': 1,
    DIALOG + 'dialog-requestclose-recurse.html': 1,
}

RENDERED_TEXT = 'html/dom/elements/the-innertext-and-outertext-properties/'
SMOKE_MINIMUMS = {
    **SMOKE_REFLECTION,
    **DIALOG_REQUEST_CLOSE_MINIMUMS,
    **MODULE_METADATA_MINIMUMS,
    **TIMER_MINIMUMS,
    'WebCryptoAPI/getRandomValues.any.html': 39,
    'WebCryptoAPI/getRandomValues.any.worker.html': 39,
    'WebCryptoAPI/rv8-random-view.any.html': 1,
    'WebCryptoAPI/rv8-random-view.any.worker.html': 1,
    RENDERED_TEXT + 'dynamic-getter.html': 7,
    RENDERED_TEXT + 'getter-first-letter-marker-multicol.html': 1,
    RENDERED_TEXT + 'innertext-setter.html': 126,
    RENDERED_TEXT + 'innertext-whitespace-pre-line.html': 2,
    RENDERED_TEXT + 'outertext-setter.html': 43,
    **{f'{RENDERED_TEXT}innertext-with-white-spaces.html?white-space={space}{host}': 79
       for host in ('', '&contenteditable=true', '&contenteditable=plaintext-only')
       for space in ('normal', 'pre', 'pre-line', 'pre-wrap')},
    RENDERED_TEXT + 'multiple-text-nodes.window.html': 1,
    RENDERED_TEXT + 'rv8-adjacent-whitespace.window.html': 16,
    RENDERED_TEXT + 'rv8-details-rendered-text.html': 4,
    RENDERED_TEXT + 'rv8-rendered-br.window.html': 12,
    'resize-observer/calculate-depth-for-node.html': 1,
    'resize-observer/change-layout-in-error.html': 1,
    'resize-observer/eventloop.html': 5,
    'resize-observer/callback-cross-realm-report-exception.html': 1,
    'resize-observer/sibling-animation-frame-before-resize-observer.html': 1,
    'page-visibility/test_default_view.html': 7,
    'page-visibility/test_attributes_exist.html': 4,
    'page-visibility/test_child_document.html': 14,
    'page-visibility/test_read_only.html': 4,
    'page-visibility/onvisibilitychange.html': 1,
    'page-visibility/iframe-session-history.html': 1,
    'page-visibility/iframe-unload.html': 1,
    'html/browsers/browsing-the-web/navigating-across-documents/multiple-globals/location-href-promise-entry.html': 4,
    'html/browsers/browsing-the-web/scroll-to-fragid/fragment-and-encoding.html': 4,
    'html/browsers/browsing-the-web/scroll-to-fragid/fragment-and-encoding-2.html': 3,
    'html/browsers/browsing-the-web/scroll-to-fragid/scroll-frag-percent-encoded.html': 1,
    'html/browsers/browsing-the-web/unloading-documents/unload/001.html': 1,
    'html/browsers/browsing-the-web/unloading-documents/unload/004.html': 1,
    'html/browsers/browsing-the-web/unloading-documents/unload/008.html': 1,
    'html/browsers/browsing-the-web/unloading-documents/unload/009.html': 1,
    'html/browsers/browsing-the-web/unloading-documents/unload/rv8-lifecycle-events.html': 4,
    'html/browsers/browsing-the-web/unloading-documents/beforeunload-synchronous.html': 1,
    'html/browsers/browsing-the-web/unloading-documents/pagehide-on-history-forward.html': 1,
    'html/browsers/browsing-the-web/navigating-across-documents/navigation-unload-same-origin-fragment.html': 1,
    'html/browsers/browsing-the-web/navigating-across-documents/empty-iframe-load-event.html': 2,
    'html/browsers/history/joint-session-history/joint-session-history-remove-iframe.html': 1,
    'html/browsers/history/the-history-interface/replacestate-middle-entry.html': 1,
    'html/browsers/windows/nested-browsing-contexts/window-parent.html': 3,
    'html/browsers/windows/nested-browsing-contexts/window-parent-null.html': 2,
    'html/browsers/windows/nested-browsing-contexts/window-top.html': 3,
    'html/browsers/windows/nested-browsing-contexts/window-top-null.html': 2,
    'html/semantics/embedded-content/the-iframe-element/sandbox-ascii-case-insensitive.html': 2,
    'html/semantics/embedded-content/the-iframe-element/sandbox_011.htm': 8,
    'html/semantics/embedded-content/the-iframe-element/iframe_remove_src.html': 1,
    'html/semantics/embedded-content/the-iframe-element/iframe-load-event.html': 2,
    'html/semantics/embedded-content/the-iframe-element/srcdoc-attribute-reset.html': 1,
    'html/semantics/embedded-content/the-iframe-element/srcdoc_process_attributes.html': 3,
    'html/semantics/embedded-content/the-iframe-element/srcdoc-anchor.html': 1,
    'html/browsers/browsing-the-web/read-text/load-text-plain.html': 3,
    'html/browsers/browsing-the-web/read-media/pageload-image.html': 1,
    'html/browsers/browsing-the-web/read-media/pageload-video.html': 1,
    'html/semantics/forms/form-submission-0/form-data-set-empty-file.window.html': 4,
    'html/semantics/forms/the-button-element/button-type.html': 3,
    'html/semantics/the-button-element/command-and-commandfor/command-reflection.html': 16,
    'html/semantics/the-button-element/command-and-commandfor/button-type-reflection.html': 27,
    'html/semantics/forms/the-form-element/form-autocomplete.html': 67,
    'html/rendering/non-replaced-elements/tables/table-bgcolor-mutation.html': 1,
    'html/rendering/non-replaced-elements/tables/table-border-attributes-computed-style.html': 9,
    'html/semantics/tabular-data/the-table-element/table-rows.html': 5,
    'html/semantics/tabular-data/the-table-element/table-insertRow.html': 3,
    'html/semantics/tabular-data/the-table-element/insertRow-method-01.html': 1,
    'html/semantics/tabular-data/the-table-element/insertRow-method-02.html': 4,
    'html/semantics/tabular-data/the-table-element/insertRow-method-03.html': 3,
    'html/semantics/tabular-data/the-table-element/insertRow-mutation-records.html': 2,
    'html/semantics/tabular-data/the-table-element/remove-row.html': 6,
    'html/semantics/tabular-data/the-table-element/createTBody.html': 15,
    'html/semantics/tabular-data/the-table-element/tHead.html': 3,
    'html/semantics/tabular-data/the-table-element/tFoot.html': 2,
    'html/semantics/tabular-data/the-table-element/tBodies.html': 1,
    'html/semantics/tabular-data/the-tbody-element/rows.html': 1,
    'html/semantics/tabular-data/the-thead-element/rows.html': 1,
    'html/semantics/tabular-data/the-tfoot-element/rows.html': 1,
    'html/semantics/tabular-data/the-tr-element/cells.html': 1,
    'html/semantics/tabular-data/the-tr-element/rowIndex.html': 12,
    'html/semantics/tabular-data/the-tr-element/row-index-order.html': 3,
    'html/semantics/tabular-data/the-tr-element/sectionRowIndex.html': 19,
    'html/semantics/tabular-data/the-tr-element/insertCell.html': 7,
    'html/semantics/tabular-data/the-tr-element/deleteCell.html': 6,
    'html/semantics/tabular-data/attributes-common-to-td-and-th-elements/cellIndex.html': 6,
    'html/semantics/tabular-data/attributes-common-to-td-and-th-elements/cell-index-order.html': 1,
    'html/semantics/tabular-data/the-tbody-element/deleteRow.html': 6,
    'html/semantics/tabular-data/the-tbody-element/insertRow.html': 6,
    'html/semantics/forms/the-meter-element/meter-leading-plus-sign.html': 12,
    'html/semantics/forms/the-meter-element/meter.html': 50,
    'html/semantics/forms/the-progress-element/progress.html': 11,
    'html/semantics/forms/the-progress-element/progress-2.html': 4,
    'html/semantics/forms/the-progress-element/progress-max-setting.html': 1,
    'html/semantics/forms/the-progress-element/progress.window.html': 3,
    'html/semantics/selectors/pseudo-classes/indeterminate.html': 6,
    'html/semantics/selectors/pseudo-classes/indeterminate-radio.html': 1,
    'html/semantics/selectors/pseudo-classes/indeterminate-type-change.html': 1,
    'html/semantics/selectors/pseudo-classes/checked.html': 3,
    'html/semantics/selectors/pseudo-classes/checked-indeterminate.window.html': 1,
    'html/semantics/selectors/pseudo-classes/checked-noncheckable-option.html': 5,
    'html/semantics/selectors/pseudo-classes/checked-type-change.html': 1,
    'html/semantics/forms/constraints/radio-valueMissing.html': 6,
    'html/semantics/forms/constraints/radio-group-valueMissing.html': 2,
    'html/semantics/forms/the-input-element/radio-form-owner.html': 1,
    'custom-elements/form-associated/form-elements-namedItem.html': 3,
    'html/semantics/forms/form-control-infrastructure/form-named-items-non-descendant.html': 4,
    'html/semantics/forms/the-form-element/form-elements-form-owner.html': 1,
    'html/semantics/forms/the-form-element/form-nameditem.html': 17,
    'html/semantics/forms/the-form-element/form-elements-interfaces-01.html': 3,
    'html/semantics/forms/the-form-element/form-elements-nameditem-01.html': 3,
    'html/semantics/forms/the-form-element/form-elements-nameditem-02.html': 1,
    'html/semantics/forms/the-form-element/form-elements-filter.html': 2,
    'html/semantics/forms/the-form-element/form-elements-sameobject.html': 1,
    'html/semantics/forms/the-form-element/form-elements-matches.html': 2,
    'html/semantics/forms/the-form-element/form-checkvalidity.html': 1,
    'html/semantics/forms/the-form-element/form-requestsubmit.html': 10,
    'html/semantics/forms/the-form-element/form-indexed-element.html': 2,
    'html/semantics/forms/the-form-element/form-indexed-element-shadow.html': 1,
    'html/semantics/forms/the-form-element/form-length.html': 1,
    'html/semantics/forms/form-control-infrastructure/form_attribute.html': 100,
    'html/semantics/forms/the-button-element/button-events.html': 9,
    'html/semantics/forms/resetting-a-form/reset-event.html': 1,
    'html/semantics/forms/resetting-a-form/reset-form.html': 12,
    'html/semantics/forms/resetting-a-form/reset-form-event-realm.html': 1,
    'html/semantics/forms/resetting-a-form/rv8-reset-order.html': 9,
    'html/semantics/forms/the-select-element/rv8/placeholder-validity.html': 17,
    'html/semantics/forms/the-select-element/rv8/selected-index-invalidation.html': 5,
    'html/semantics/forms/constraints/form-validation-checkValidity.html': 130,
    'html/semantics/forms/constraints/form-validation-reportValidity.html': 130,
    'html/semantics/forms/constraints/form-validation-validate.html': 8,
    'html/semantics/forms/constraints/form-validation-willValidate.html': 73,
    'html/semantics/forms/constraints/form-validation-willValidate-datalist.html': 17,
    'html/semantics/forms/constraints/rv8-datalist-ancestry.html': 5,
    'html/semantics/forms/constraints/input-pattern-dynamic-value.html': 1,
    'html/semantics/forms/constraints/inputwillvalidate.html': 2,
    'html/semantics/forms/form-submission-0/form-double-submit-preventdefault.html': 2,
    'html/semantics/forms/form-submission-0/form-submission-algorithm.html': 11,
    'html/semantics/forms/form-submission-0/historical.window.html': 1,
    'html/semantics/forms/setCustomValidity-normalize-newlines.html': 1,
    'html/semantics/forms/the-button-element/button-checkvalidity.html': 1,
    'html/semantics/forms/the-button-element/button-setcustomvalidity.html': 1,
    'html/semantics/forms/the-button-element/button-validation.html': 6,
    'html/semantics/forms/the-button-element/button-validationmessage.html': 1,
    'html/semantics/forms/the-button-element/button-validity.html': 1,
    'html/semantics/forms/the-button-element/button-willvalidate-readonly-attribute.html': 1,
    'html/semantics/forms/the-button-element/button-willvalidate.html': 1,
    'html/semantics/forms/the-datalist-element/datalistoptions.html': 2,
    'html/semantics/forms/the-input-element/button.html': 5,
    'html/semantics/forms/the-input-element/input-checkvalidity.html': 1,
    'html/semantics/forms/the-input-element/input-setcustomvalidity.html': 1,
    'html/semantics/forms/the-input-element/input-validationmessage.html': 1,
    'html/semantics/forms/the-input-element/input-validity.html': 1,
    'html/semantics/forms/the-input-element/input-willvalidate.html': 1,
    'html/semantics/forms/the-input-element/number-lang-change.html': 2,
    'html/semantics/forms/the-input-element/parser-reset-late-max.html': 2,
    'html/semantics/forms/the-output-element/mutations.window.html': 2,
    'html/semantics/forms/the-output-element/output.html': 1,
    'html/semantics/forms/the-output-element/output-setcustomvalidity.html': 1,
    'html/semantics/forms/the-output-element/output-validity.html': 1,
    'html/semantics/forms/the-select-element/customizable-select/option-color-inheritance.html': 1,
    'html/semantics/forms/the-select-element/select-setcustomvalidity.html': 1,
    'html/semantics/forms/the-select-element/select-validity.html': 6,
    'html/semantics/forms/the-select-element/select-validity.tentative.html': 2,
    'html/semantics/forms/the-select-element/select-willvalidate-readonly-attribute.html': 1,
    'html/semantics/forms/the-textarea-element/textarea-setcustomvalidity.html': 1,
    'html/semantics/forms/the-textarea-element/textarea-validity-clone.html': 1,
    'html/semantics/forms/the-textarea-element/textarea-validity-valueMissing-inside-datalist.html': 1,
    'custom-elements/form-associated/ElementInternals-validation.html': 14,
    'custom-elements/form-associated/fieldset-elements.html': 1,
    'custom-elements/form-associated/form-associated-callback.html': 5,
    'custom-elements/form-associated/form-disabled-callback.html': 10,
    'html/semantics/forms/the-fieldset-element/HTMLFieldSetElement.html': 4,
    'html/semantics/forms/the-fieldset-element/disabled-001.html': 5,
    'html/semantics/forms/the-fieldset-element/disabled-003.html': 2,
    'html/semantics/forms/the-fieldset-element/fieldset-checkvalidity.html': 1,
    'html/semantics/forms/the-fieldset-element/fieldset-setcustomvalidity.html': 1,
    'html/semantics/forms/the-fieldset-element/fieldset-validationmessage.html': 1,
    'html/semantics/forms/the-fieldset-element/fieldset-validity.html': 1,
    'html/semantics/forms/the-fieldset-element/fieldset-willvalidate.html': 1,
    'html/semantics/selectors/pseudo-classes/valid-invalid-fieldset-disconnected.html': 2,
    'html/semantics/selectors/pseudo-classes/valid-invalid.html': 30,
    'html/semantics/selectors/pseudo-classes/out-of-range-dynamic.html': 7,
    'html/semantics/selectors/pseudo-classes/readwrite-readonly.html': 25,
    'html/semantics/selectors/pseudo-classes/readwrite-readonly-type-change.html': 1,
    'html/editing/editing-0/contenteditable/contenteditable-enumerated-ascii-case-insensitive.html': 24,
    'html/editing/editing-0/contenteditable/user-interaction-editing-contenteditable.html': 9,
    'html/editing/editing-0/contenteditable/selection-in-contentEditable-at-turning-designMode-on-off.tentative.html': 1,
    'selection/ancestor-boundary-order.html': 8,
    'selection/collapseToStartEnd.html': 57,
    'selection/deleteFromDocument.html': 60,
    'selection/Document-open.html': 1,
    'selection/extend-00.html': 2024,
    'selection/extend-20.html': 2376,
    'selection/extend-40.html': 176,
    'selection/extend-exception.html': 1,
    'selection/getRangeAt.html': 4,
    'selection/getSelection.html': 18,
    'selection/isCollapsed.html': 29,
    'selection/move-selection-range-into-different-root.tentative.html': 16,
    'selection/onselectionchange-on-document.html': 4,
    'selection/removeAllRanges.html': 116,
    'selection/removeRange.html': 29,
    'selection/rv8-contains-node.html': 3,
    'selection/rv8-direction.html': 4,
    'selection/rv8-shadow-direction.html': 12,
    'selection/rv8-text-control-stringifier.html': 3,
    'selection/selectAllChildren.html': 2242,
    'selection/selection-range-after-editinghost-removed.html': 4,
    'selection/selection-range-in-shadow-after-the-shadow-removed.tentative.html?mode=open': 4,
    'selection/selection-range-in-shadow-after-the-shadow-removed.tentative.html?mode=closed': 4,
    'selection/setBaseAndExtent.html': 120,
    'selection/stringifier-input-children.tentative.html': 5,
    'selection/type.html': 29,
    'selection/contenteditable/initial-selection-on-focus.tentative.html?div': 100,
    'selection/contenteditable/initial-selection-on-focus.tentative.html?span': 51,
    'html/editing/editing-0/contenteditable/contentEditable-slotted-inherit.html': 2,
    'html/editing/editing-0/making-entire-documents-editable-the-designmode-idl-attribute/user-interaction-editing-designMode.html': 3,
    'editing/other/exec-command-never-throw-exceptions.tentative.html': 6,
    'editing/other/recursive-exec-command-calls.tentative.html': 1,
    'editing/other/exec-command-without-editable-element.tentative.html': 222,
    'editing/other/rv8-insert-paragraph-hr.html': 3,
    'editing/other/insert-text-code-units.html': 12,
    'editing/other/insert-text-across-links.html': 5,
    'editing/other/unlink-boundaries.html': 6,
    'editing/other/delete-line-break.html': 10,
    'editing/other/forward-delete-graphemes.html': 7,
    'editing/other/forward-delete-merge.html': 4,
    'editing/other/backspace-merge.html': 3,
    'editing/other/command-colors.html': 4,
    'editing/other/style-after-edit.html': 7,
    'editing/other/link-boundaries-insertion.html': 2,
    'editing/plaintext-only/delete-part-of-white-spaces.html?white-space=pre': 7,
    'editing/plaintext-only/delete-part-of-white-spaces.html?white-space=pre-wrap': 7,
    'html/interaction/focus/processing-model/focus-fixup-rule-one-no-dialogs.html': 8,
    'html/interaction/focus/processing-model/iframe-focus-confirmation.html': 1,
    'inert/dynamic-inert-on-focused-element.html': 6,
    'inert/inert-editing-boundaries.html': 14,
    'inert/inert-and-contenteditable.html': 2,
    'inert/inert-canvas-fallback-content.html': 12,
    'inert/inert-computed-style.html': 1,
    'inert/inert-does-not-match-disabled-selector.html': 1,
    'inert/inert-iframe-child-focus.html': 1,
    'inert/inert-in-shadow-dom.html': 1,
    'inert/inert-node-is-unselectable.html': 1,
    'inert/inert-on-non-html.html': 27,
    'inert/inert-on-slots.html': 1,
    'inert/inert-with-modal-dialog-001.html': 4,
    'inert/inert-with-modal-dialog-002.html': 3,
    'inert/nested-inert-unfocusable.html': 3,
    'inert/selection-inert-partial.html': 9,
    DIALOG + 'inert-node-is-unselectable.html': 1,
    'selection/selection-full-rendered.html': 1,
    'dom/nodes/moveBefore/fieldset-child-blur-event.html': 1,
    'html/infrastructure/common-dom-interfaces/collections/htmlformcontrolscollection.html': 16,
    'html/infrastructure/common-dom-interfaces/collections/radionodelist.html': 5,
    'html/semantics/forms/the-input-element/radio.html': 12,
    'html/semantics/forms/the-input-element/radio-input-cancel.html': 2,
    'html/semantics/forms/the-input-element/radio-multiple-selected.html': 1,
    'html/semantics/forms/the-input-element/radio-morphed.html': 1,
    'html/semantics/forms/the-input-element/radio-disconnected-group-owner.html': 8,
    'html/semantics/forms/the-input-element/radio-groupname-case.html': 7,
    'html/semantics/forms/the-input-element/clone.html': 19,
    'html/semantics/forms/the-input-element/cloning-steps.html': 68,
    'html/semantics/forms/the-input-element/fragment-input-first-layout.html': 3,
    'html/semantics/forms/the-input-element/fragment-template-adoption.html': 4,
    'html/semantics/forms/the-textarea-element/cloning-steps.html': 2,
    'html/semantics/forms/the-input-element/image-click-form-data.html': 1,
    'html/semantics/forms/the-input-element/input-width.html': 1,
    'html/semantics/forms/the-input-element/input-height.html': 1,
    'html/semantics/forms/the-input-element/checkbox.html': 6,
    'html/semantics/forms/the-input-element/input-valueasnumber.html': 64,
    'html/semantics/forms/the-input-element/number.html': 34,
    'html/semantics/forms/the-input-element/range.html': 25,
    'fetch/api/basic/error-after-response.any.html': 2,
    'fetch/api/request/request-constructor-init-body-override.any.html': 2,
    'fetch/api/request/request-init-002.any.html': 8,
    'fetch/api/request/request-init-contenttype.any.html': 18,
    'fetch/api/request/request-init-stream.any.html': 23,
    'fetch/api/request/rv8-request-body-ownership.any.html': 5,
    'fetch/api/response/json.any.html': 2,
    'fetch/api/response/rv8-json-bom.any.html': 1,
    **JSON_WORKERS,
    'fetch/content-encoding/gzip/bad-gzip-body.any.html': 7,
    'fetch/content-length/too-long.window.html': 1,
    'FileAPI/blob/Blob-array-buffer.any.html': 5,
    'FileAPI/blob/Blob-bytes.any.html': 5,
    'FileAPI/blob/Blob-constructor-dom.window.html': 4,
    'FileAPI/blob/Blob-constructor-endings.any.html': 11,
    'FileAPI/blob/Blob-constructor.any.html': 73,
    'FileAPI/blob/Blob-newobject.any.html': 4,
    'FileAPI/blob/Blob-slice-overflow.any.html': 4,
    'FileAPI/blob/Blob-slice.any.html': 150,
    'FileAPI/blob/Blob-stream.any.html': 6,
    'FileAPI/blob/Blob-text.any.html': 8,
    'FileAPI/blob/Blob-textStream.any.html': 8,
    'FileAPI/reading-data-section/filereader_readAsArrayBuffer.any.html': 1,
    'FileAPI/reading-data-section/filereader_readAsText.any.html': 2,
    'html/canvas/element/manual/imagebitmap/createImageBitmap-bounds.html': 4,
    'html/canvas/element/manual/imagebitmap/createImageBitmap-premultiplyAlpha.html': 12,
    'html/canvas/element/manual/imagebitmap/createImageBitmap-sizeOverflow.html': 7,
    'html/canvas/element/manual/imagebitmap/rv8-crop.window.html': 5,
    'html/canvas/element/manual/line-styles/setLineDash.html': 2,
    **{f'html/canvas/{context}/line-styles/2d.line.{test}{realm}.html': 1
       for context, realm in (('element', ''), ('offscreen', ''), ('offscreen', '.worker'))
       for test in (
           'cap.butt', 'cap.closed', 'cap.invalid', 'cap.open', 'cap.round', 'cap.square', 'cap.valid',
           'width.basic', 'width.invalid', 'width.scaledefault', 'width.transformed', 'width.valid',
       )},
    'html/canvas/element/path-objects/2d.path.clip.winding.evenodd.1.html': 1,
    'html/canvas/element/path-objects/2d.path.clip.winding.evenodd.2.html': 1,
    'html/canvas/element/path-objects/2d.path.fill.winding.evenodd.1.html': 1,
    'html/canvas/element/path-objects/2d.path.fill.winding.evenodd.2.html': 1,
    'html/canvas/element/path-objects/2d.path.isPointInStroke.scaleddashes.html': 1,
    'html/canvas/element/path-objects/2d.path.isPointInpath.invalid.html': 1,
    'html/canvas/element/path-objects/2d.path.isPointInpath.multi.path.html': 1,
    'html/canvas/element/path-objects/2d.path.lineTo.nonfinite.details.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.create2.double.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.create2.nonfinite.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.create2.round.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.create2.zero.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.put.alpha.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.put.clip.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.put.dirty.negative.html': 1,
    'html/canvas/element/pixel-manipulation/2d.imageData.put.unchanged.html': 1,
    'html/canvas/element/pixel-manipulation/rv8-put-image-data.window.html': 1,
    'html/canvas/element/reset/2d.reset.state.line_dash.html': 1,
    'html/canvas/element/reset/2d.reset.state.line_dash_offset.html': 1,
    'html/canvas/element/text/2d.text.drawing.style.measure.direction.html': 1,
    'html/canvas/element/text/2d.text.measure.actualBoundingBox.html': 1,
    'html/canvas/element/text/2d.text.measure.emHeights.html': 1,
    'html/canvas/element/text/2d.text.measure.emHeights-low-ascent.html': 1,
    'html/canvas/element/text/2d.text.measure.emHeights-zero-descent.html': 1,
    'html/canvas/element/text/2d.text.measure.fontBoundingBox.html': 1,
    'html/canvas/element/text/2d.text.measure.fontBoundingBox-reduced-ascent.html': 1,
    'html/canvas/element/text/2d.text.measure.fontBoundingBox-zero-descent.html': 1,
    **{f'html/canvas/offscreen/{test}{realm}.html': 1 for test in (
        'path-objects/2d.path.isPointInStroke.basic',
        'path-objects/2d.path.isPointInStroke.scaleddashes',
        'reset/2d.reset.state.line_dash',
        'reset/2d.reset.state.line_dash_offset',
    ) for realm in ('', '.worker')},
    **{f'html/canvas/offscreen/path-objects/2d.path.{test}.worker.html': 1 for test in (
        'beginPath', 'closePath.empty', 'closePath.nextpoint', 'lineTo.basic', 'moveTo.multiple', 'rect.closed',
    )},
    **{f'html/canvas/offscreen/the-canvas-state/2d.state.saverestore.{test}.worker.html': count
       for test, count in {
           'bitmap': 1, 'clip': 1, 'clip.2': 1, 'fillStyle': 4, 'globalAlpha': 4, 'globalCompositeOperation': 4,
           'lineCap': 4, 'lineJoin': 4, 'lineWidth': 4, 'miterLimit': 4, 'path': 1, 'shadowBlur': 4,
           'shadowColor': 4, 'shadowOffsetX': 4, 'shadowOffsetY': 4, 'stack': 1, 'stackdepth': 1,
           'strokeStyle': 4, 'transformation': 1, 'underflow': 1,
       }.items()},
    **{f'html/canvas/offscreen/transformations/2d.transformation.{test}.worker.html': 1 for test in (
        'order', 'rotate.direction', 'scale.negative', 'scale.zero', 'setTransform.skewed', 'transform.multiply',
    )},
    'FileAPI/filelist-section/filelist.html': 7,
    'clipboard-apis/data-transfer-file-list-change-reference-updates.html': 1,
    'clipboard-apis/dataTransfer-clearData.html': 1,
    'html/semantics/forms/the-input-element/files.html': 24,
    'html/semantics/forms/the-input-element/input-list.html': 7,
    'html/semantics/forms/the-input-element/hidden.html': 9,
    'shadow-dom/attach-shadow-host-restyle.html': 1,
    'shadow-dom/input-element-list.html': 2,
    'html/editing/dnd/datastore/datatransfer-constructor-001.html': 1,
    'html/editing/dnd/datastore/datatransfer-types.html': 5,
    'html/editing/dnd/datastore/datatransferitemlist-remove.html': 2,
    f'{OFFSCREEN}.constructor.html': 3,
    'html/webappapis/structured-clone/structured-clone-cross-realm-method.html': 4,
    'html/infrastructure/safe-passing-of-structured-data/transfer-errors.window.html': 17,
    'orientation-event/motion/create-event.https.html': 1,
    'orientation-event/orientation/create-event.https.html': 1,
    'pointerevents/rv8-pointer-dimensions.html': 2,
    'pointerevents/pointerevent_fractional_coordinates_untrusted.html': 1032,
    'html/editing/dnd/synthetic/001.html': 16,
    **SMOKE_SEARCH_PARAMS,
    **{page.replace('.any.html', '.any.worker.html'): count
       for page, count in SMOKE_SEARCH_PARAMS.items() if page.startswith('url/urlsearchparams-')},
    'urlpattern/rv8-exec-groups.html': 4,
    'urlpattern/urlpattern-empty-regexp-group.html': 2,
    'html/infrastructure/urls/dynamic-changes-to-base-urls/dynamic-urls.sub.html': 19,
    'html/infrastructure/urls/dynamic-changes-to-base-urls/rv8-origin.html': 2,
    'url/a-element-origin.html': 402,
    'custom-elements/reactions/customized-builtins/HTMLModElement.html': 8,
    'custom-elements/reactions/customized-builtins/HTMLEmbedElement.html': 8,
    'custom-elements/reactions/customized-builtins/HTMLAreaElement.html': 16,
    'custom-elements/reactions/customized-builtins/HTMLBaseElement.html': 4,
    'custom-elements/reactions/customized-builtins/HTMLImageElement.html': 22,
    'custom-elements/reactions/customized-builtins/HTMLMetaElement.html': 6,
    'custom-elements/reactions/customized-builtins/HTMLParamElement.html': 4,
    'custom-elements/reactions/customized-builtins/HTMLMediaElement.html': 28,
    'custom-elements/reactions/customized-builtins/HTMLLIElement.html': 6,
    'custom-elements/reactions/customized-builtins/HTMLOListElement.html': 6,
    'custom-elements/reactions/customized-builtins/HTMLTableCellElement.html': 16,
    'custom-elements/reactions/customized-builtins/HTMLTableColElement.html': 2,
    'custom-elements/reactions/customized-builtins/HTMLSourceElement.html': 10,
    'custom-elements/reactions/customized-builtins/HTMLButtonElement.html': 20,
    'custom-elements/reactions/customized-builtins/HTMLCanvasElement.html': 4,
    'custom-elements/reactions/customized-builtins/HTMLDataElement.html': 2,
    'custom-elements/reactions/customized-builtins/HTMLDetailsElement.html': 2,
    'custom-elements/reactions/customized-builtins/HTMLFieldSetElement.html': 4,
    'custom-elements/reactions/customized-builtins/HTMLLabelElement.html': 2,
    'custom-elements/reactions/customized-builtins/HTMLMapElement.html': 2,
    'custom-elements/reactions/customized-builtins/HTMLMeterElement.html': 12,
    'custom-elements/reactions/customized-builtins/HTMLOptGroupElement.html': 4,
    'custom-elements/reactions/customized-builtins/HTMLProgressElement.html': 4,
    'custom-elements/reactions/customized-builtins/HTMLQuoteElement.html': 4,
    'custom-elements/reactions/customized-builtins/HTMLSlotElement.html': 2,
    'custom-elements/reactions/customized-builtins/HTMLStyleElement.html': 2,
    'custom-elements/reactions/customized-builtins/HTMLTimeElement.html': 2,
    'html/semantics/embedded-content/media-elements/event_volumechange.html': 16,
    'html/semantics/embedded-content/media-elements/loading-the-media-resource/resource-selection-candidate-remove-onerror.html': 1,
    'html/semantics/embedded-content/media-elements/user-interface/muted.html': 41,
    'custom-elements/CustomElementRegistry.html': 46,
    'custom-elements/CustomElementRegistry-getName.html': 4,
    'custom-elements/Document-createElement.html': 36,
    'custom-elements/Document-createElement-customized-builtins.html': 4,
    'custom-elements/Document-createElement-svg.svg': 2,
    'custom-elements/Document-createElementNS.html': 4,
    'custom-elements/Document-createElementNS-prefix-timing.html': 3,
    'custom-elements/adopted-callback.html': 71,
    'custom-elements/attribute-changed-callback.html': 13,
    'custom-elements/builtin-coverage.html': 444,
    'custom-elements/connected-callbacks.html': 40,
    'custom-elements/connected-callbacks-html-fragment-parsing.html': 8,
    'custom-elements/parser/parser-constructs-custom-elements.html': 2,
    'custom-elements/parser/parser-constructs-custom-elements-with-is.html': 2,
    'custom-elements/parser/parser-custom-element-in-foreign-content.html': 1,
    'custom-elements/parser/parser-sets-attributes-and-children.html': 5,
    'custom-elements/parser/parser-uses-registry-of-owner-document.html': 10,
    'custom-elements/parser/serializing-html-fragments-customized-builtins.html': 3,
    'custom-elements/perform-microtask-checkpoint-before-construction.html': 2,
    'custom-elements/reactions/AriaMixin-string-attributes.html': 80,
    'custom-elements/reactions/AriaMixin-string-attributes.tentative.html': 8,
    'custom-elements/reactions/Attr.html': 2,
    'custom-elements/reactions/CSSStyleDeclaration.html': 30,
    'custom-elements/reactions/ChildNode.html': 7,
    'custom-elements/reactions/DOMStringMap.html': 8,
    'custom-elements/reactions/Document.html': 12,
    'custom-elements/reactions/Element.html': 47,
    'custom-elements/reactions/ElementContentEditable.html': 2,
    'custom-elements/reactions/HTMLAnchorElement.html': 1,
    'custom-elements/reactions/HTMLOptionElement.html': 1,
    'custom-elements/reactions/HTMLOptionsCollection.html': 5,
    'custom-elements/reactions/HTMLOutputElement.html': 2,
    'custom-elements/reactions/HTMLSelectElement.html': 5,
    'custom-elements/reactions/HTMLTableElement.html': 10,
    'custom-elements/reactions/HTMLTableRowElement.html': 1,
    'custom-elements/reactions/HTMLTableSectionElement.html': 2,
    'custom-elements/reactions/HTMLTitleElement.html': 1,
    'custom-elements/reactions/NamedNodeMap.html': 14,
    'custom-elements/reactions/Node.html': 14,
    'custom-elements/reactions/ParentNode.html': 4,
    'custom-elements/reactions/Range.html': 10,
    'custom-elements/reactions/Selection.html': 1,
    'custom-elements/reactions/ShadowRoot.html': 3,
    'custom-elements/reactions/with-exceptions.html': 1,
    'custom-elements/cross-realm-callback-report-exception.html': 5,
    'custom-elements/disconnected-callbacks.html': 40,
    'custom-elements/custom-element-reaction-queue.html': 6,
    'custom-elements/element-internals/aria-reference-defaults.html': 23,
    'custom-elements/element-internals/aria-string-defaults.html': 177,
    'custom-elements/ElementInternals-accessibility.html': 50,
    'custom-elements/ElementInternals-accessibility.tentative.html': 3,
    'custom-elements/HTMLElement-constructor.html': 12,
    'custom-elements/HTMLElement-constructor-customized-builtins.html': 2,
    'custom-elements/microtasks-and-constructors.html': 5,
    'custom-elements/pseudo-class-defined.html': 24,
    'custom-elements/pseudo-class-defined-customized-builtins.html': 16,
    'custom-elements/registries/Construct.html': 3,
    'custom-elements/registries/CustomElementRegistry-define.html': 3,
    'custom-elements/registries/CustomElementRegistry-initialize.html': 13,
    'custom-elements/registries/CustomElementRegistry-multi-register.html': 2,
    'custom-elements/registries/CustomElementRegistry-upgrade.html': 5,
    'custom-elements/registries/Document-createElement.html': 10,
    'custom-elements/registries/Document-createElementNS.html': 10,
    'custom-elements/registries/Document-customElementRegistry.html': 4,
    'custom-elements/registries/Document-importNode-cross-document.window.html': 12,
    'custom-elements/registries/Document-importNode.html': 20,
    'custom-elements/registries/Element-customElementRegistry-exceptions.html': 3,
    'custom-elements/registries/Element-customElementRegistry.html': 11,
    'custom-elements/registries/Element-innerHTML.html': 11,
    'custom-elements/registries/ShadowRoot-init-customElementRegistry.html': 12,
    'custom-elements/registries/ShadowRoot-init-declarative.html': 2,
    'custom-elements/registries/ShadowRoot-innerHTML.html': 4,
    'custom-elements/registries/adoption.window.html': 36,
    'custom-elements/registries/constructor-reentry-with-different-definition.html': 4,
    'custom-elements/registries/define-customized-builtins.html': 15,
    'custom-elements/registries/define.html': 70,
    'custom-elements/registries/element-mutation-null-registry-removal.html': 1,
    'custom-elements/registries/element-mutation.html': 16,
    'custom-elements/registries/global.window.html': 5,
    'custom-elements/registries/parser-constructor-timing.html': 2,
    'custom-elements/registries/pseudo-class-defined.window.html': 3,
    'custom-elements/registries/scoped-custom-element-registry-customelementregistry-attribute.html': 23,
    'custom-elements/registries/scoped-registry-append-does-not-upgrade.html': 10,
    'custom-elements/registries/scoped-registry-define-upgrade-order.html': 7,
    'custom-elements/registries/scoped-registry-initialize-upgrades.html': 12,
    'custom-elements/registries/scoped-registry-initialize.html': 27,
    'custom-elements/registries/scoped-registry-registry-define-get-etc.html': 7,
    'custom-elements/registries/template.window.html': 10,
    'custom-elements/registries/upgrade.html': 5,
    'custom-elements/registries/valid-custom-element-names.html': 1975,
    'custom-elements/upgrading.html': 28,
    'custom-elements/upgrading/constructor-result.html': 1,
    'custom-elements/upgrading/late-candidates.html': 2,
    'custom-elements/upgrading/non-extensible-element.html': 1,
    'custom-elements/upgrading/upgrade-custom-element-error-event.html': 4,
    'dom/abort/AbortSignal.any.html': 2,
    'dom/abort/abort-signal-any.any.html': 14,
    'dom/abort/event.any.html': 16,
    'dom/abort/reason-constructor.html': 1,
    'dom/events/AddEventListenerOptions-once.any.html': 4,
    'dom/events/AddEventListenerOptions-passive.any.html': 5,
    'dom/events/AddEventListenerOptions-signal.any.html': 11,
    'dom/events/rv8-signal-registration.any.html': 3,
    'dom/events/Body-FrameSet-Event-Handlers.html': 48,
    'dom/events/EventListenerOptions-capture.html': 4,
    'dom/events/EventTarget-add-listener-platform-object.html': 1,
    'dom/events/EventTarget-add-remove-listener.any.html': 1,
    'dom/events/EventTarget-addEventListener.any.html': 1,
    'dom/events/EventTarget-constructible.any.html': 3,
    'dom/events/EventTarget-dispatchEvent-returnvalue.html': 2,
    'dom/events/EventTarget-removeEventListener.any.html': 1,
    'dom/events/EventTarget-this-of-listener.html': 6,
    'dom/events/CustomEvent.html': 3,
    'dom/events/Event-constructors.any.html': 14,
    'dom/events/Event-dispatch-click.tentative.html': 6,
    'dom/events/Event-dispatch-handlers-changed.html': 1,
    'dom/events/Event-dispatch-listener-order.window.html': 1,
    'dom/events/Event-dispatch-omitted-capture.html': 1,
    'dom/events/Event-dispatch-order-at-target.html': 1,
    'dom/events/Event-dispatch-throwing.html': 2,
    'dom/events/rv8-exception-checkpoint.html': 1,
    'dom/events/Event-isTrusted.any.html': 1,
    'dom/events/Event-subclasses-constructors.html': 49,
    'dom/events/Event-type.html': 9,
    'dom/events/Event-type-empty.html': 2,
    'dom/events/Event-init-while-dispatching.html': 5,
    'dom/events/EventListener-handleEvent-cross-realm.html': 5,
    'dom/events/EventListener-handleEvent.html': 6,
    'dom/events/EventListener-invoke-legacy.html': 6,
    'dom/events/EventTarget-dispatchEvent.html': 25,
    'dom/events/event-global.html': 8,
    'dom/events/event-handler-attribute-replace-preserves-passive.html': 2,
    'dom/events/passive-by-default.html': 100,
    'dom/events/remove-all-listeners.html': 2,
    'dom/events/mouse-event-retarget.html': 1,
    'dom/events/webkit-animation-end-event.html': 13,
    'dom/events/webkit-animation-iteration-event.html': 13,
    'dom/events/webkit-animation-start-event.html': 13,
    'dom/events/webkit-transition-end-event.html': 13,
    'webidl/current-realm.html': 33,
    'webidl/ecmascript-binding/put-forwards.html': 11,
    'css/css-flexbox/abspos/flex-abspos-staticpos-align-content-001.html': 24,
    **{f'css/css-flexbox/abspos/flex-abspos-staticpos-{prop}-{i:03}.html': 24
       for prop in ('align-self', 'justify-content') for i in range(1, 9)},
    'css/css-flexbox/abspos/flex-abspos-staticpos-align-self-rtl-001.html': 24,
    'css/css-flexbox/abspos/flex-abspos-staticpos-align-self-rtl-002.html': 24,
    'css/css-flexbox/abspos/flex-abspos-staticpos-align-self-rtl-003.html': 24,
    'css/css-flexbox/abspos/flex-abspos-staticpos-align-self-rtl-004.html': 24,
    'css/css-flexbox/abspos/flex-abspos-staticpos-justify-content-rtl-001.html': 24,
    'css/css-flexbox/abspos/flex-abspos-staticpos-justify-content-rtl-002.html': 24,
    'css/css-flexbox/box-sizing-oversized-padding-border.html': 5,
    'css/css-flexbox/gap-022.html': 5,
    'css/css-flexbox/negative-overflow.html': 11,
    'css/css-flexbox/rv8-column-intrinsic-reflow.html': 7,
    'css/css-flexbox/rv8-rtl-line-offsets.html': 3,
    'css/css-fonts/parsing/font-optical-sizing-valid.html': 2,
    'css/css-fonts/parsing/font-optical-sizing-invalid.html': 2,
    'css/css-fonts/parsing/font-optical-sizing-computed.html': 2,
    'css/css-fonts/parsing/font-variation-settings-valid.html': 7,
    'css/css-fonts/parsing/font-variation-settings-invalid.html': 18,
    'css/css-fonts/parsing/font-variation-settings-computed.html': 8,
    'css/css-fonts/variations/font-variation-settings-inherit.html': 3,
    'css/css-fonts/font-variation-settings-serialization-002.html': 1,
    'css/css-fonts/format-specifiers-variations.html': 48,
    'css/css-fonts/animations/font-variation-settings-interpolation.html': 358,
    'css/css-font-loading/empty-family-load.html': 1,
    'css/css-font-loading/font-face-reject.html': 1,
    'css/css-font-loading/fontface-descriptor-updates-2.html': 3,
    'css/css-font-loading/fontface-font-variation-settings-persisted-js-api.html': 1,
    'css/css-font-loading/fontface-fonts-loading.html': 1,
    'css/css-font-loading/fontface-invalid-arraybuffer.html': 1,
    'css/css-font-loading/fontface-invalid-family.tentative.html': 9,
    'css/css-font-loading/fontface-load-in-modal-dialog.html': 1,
    'css/css-font-loading/fontface-loadingevent.html': 1,
    'css/css-font-loading/fontface-override-descriptor-getter-setter.sub.html': 24,
    'css/css-font-loading/fontfaceset-clear-css-connected.html': 1,
    'css/css-font-loading/fontfaceset-cross-document-css-connected.html': 18,
    'css/css-font-loading/fontfaceset-delete-css-connected.html': 1,
    'css/css-font-loading/fontfaceset-glyph-demand.html': 4,
    'css/css-font-loading/fontfaceset-has.html': 1,
    'css/css-font-loading/fontfacesetloadevent-constructor.html': 2,
    'css/css-font-loading/fontfaceset-live-matching.html': 2,
    'css/css-font-loading/fontfaceset-load-css-connected.html': 1,
    'css/css-font-loading/fontfaceset-load-css-wide-keywords.html': 24,
    'css/css-font-loading/fontfaceset-load-var.html': 4,
    'css/css-font-loading/fontfaceset-overlapping-faces.html': 8,
    'css/css-font-loading/fontfaceset-ready-after-insertion.html': 2,
    'css/css-font-loading/fontfaceset-ready-fallback.html': 1,
    'css/css-font-loading/fontfaceset-rule-lifetime.html': 5,
    'css/css-font-loading/fontfaceset-script-events.html': 2,
    'css/css-font-loading/fontfaceset-script-matching.html': 18,
    'css/css-font-loading/fontfaceset-script-registration.html': 4,
    'css/css-font-loading/fontfaceset-update-after-stylesheet-change.html': 1,
    'css/css-font-loading/fontfaceset-worker-lifecycle.html': 1,
    'css/css-animations/idlharness.html': 98,
    'css/css-backgrounds/animations/border-image-outset-interpolation.html': 168,
    'css/css-backgrounds/animations/border-image-slice-interpolation.html': 434,
    'css/css-backgrounds/animations/border-image-slice-interpolation-stability.html': 1,
    'css/css-backgrounds/animations/border-image-width-interpolation.html': 558,
    'css/css-backgrounds/animations/border-radius-interpolation.html': 196,
    'css/css-box/animation/margin-interpolation.html': 144,
    'css/css-box/animation/padding-interpolation.html': 144,
    'css/css-box/parsing/padding-invalid.html': 10,
    'css/css-box/parsing/padding-shorthand.html': 20,
    'css/css-box/parsing/padding-valid.html': 11,
    'css/css-content/element-replacement-dynamic-002.html': 1,
    'css/css-display/display-list-item-height-after-dom-change.html': 1,
    'css/css-font-loading/historical.html': 1,
    'css/css-font-loading/nonexistent-file-url.html': 1,
    'css/css-grid/abspos/grid-static-position-owner.html': 12,
    'css/css-lists/list-and-block-textarea-001.html': 1,
    'css/css-lists/list-and-margin-collapse-001.html': 1,
    'css/css-lists/list-and-margin-collapse-002.html': 1,
    'css/css-lists/list-inside-contain.html': 1,
    'css/css-lists/nested-list-with-list-style-type-none.html': 1,
    'css/css-lists/parsing/list-style-image-invalid.html': 2,
    'css/css-lists/parsing/list-style-image-valid.html': 3,
    'css/css-lists/parsing/list-style-invalid.html': 2,
    'css/css-lists/parsing/list-style-position-computed.html': 2,
    'css/css-lists/parsing/list-style-position-invalid.html': 2,
    'css/css-lists/parsing/list-style-position-valid.html': 2,
    'css/css-lists/parsing/list-style-type-invalid.html': 8,
    'css/css-logical/animations/margin-block-interpolation.html': 24,
    'css/css-logical/animations/margin-inline-interpolation.html': 24,
    'css/css-logical/animations/padding-block-interpolation.html': 24,
    'css/css-logical/animations/padding-inline-interpolation.html': 24,
    'css/css-logical/parsing/padding-block-inline-computed.html': 16,
    'css/css-logical/parsing/padding-block-inline-invalid.html': 17,
    'css/css-logical/parsing/padding-block-inline-shorthand.html': 12,
    'css/css-logical/parsing/padding-block-inline-valid.html': 9,
    'css/css-nesting/cssom.html': 14,
    'css/css-nesting/invalidation-004.html': 1,
    'css/css-nesting/nested-rule-cssom-invalidation.html': 1,
    'css/css-masking/animations/clip-interpolation.html': 324,
    'css/css-align/blocks/align-content-table-cell.html': 8,
    'css/css-inline/baseline-source/scroll-container-explicit-last.html': 6,
    'css/css-position/animations/bottom-interpolation.html': 144,
    'css/css-position/animations/left-interpolation.html': 144,
    'css/css-position/animations/right-interpolation.html': 144,
    'css/css-position/animations/top-interpolation.html': 144,
    'css/css-position/position-absolute-dynamic-formatting-context.html': 12,
    'css/CSS2/floats/float-dynamic-formatting-context.html': 12,
    'css/CSS2/floats/list-item-taller-than-opportunity-001.html': 1,
    'css/css-position/sticky/position-sticky-get-bounding-client-rect.html': 3,
    'css/css-position/sticky/position-sticky-nested-top.html': 5,
    'css/css-position/sticky/position-sticky-offset-overflow.html': 1,
    'css/css-position/sticky/position-sticky-offset-top-left.html': 2,
    'css/css-position/sticky/position-sticky-overflow-hidden.html': 2,
    'css/css-position/sticky/position-sticky-overflow-padding.html': 3,
    'css/css-sizing/animation/height-interpolation.html': 438,
    'css/css-sizing/animation/max-height-interpolation.html': 366,
    'css/css-sizing/animation/max-width-interpolation.html': 366,
    'css/css-sizing/animation/min-height-interpolation.html': 366,
    'css/css-sizing/animation/min-width-interpolation.html': 366,
    'css/css-sizing/animation/width-interpolation.html': 456,
    'css/css-sizing/aspect-ratio/flex-aspect-ratio-border-box-transferred-size.html': 2,
    'css/css-sizing/stretch/stretch-with-huge-padding-avoiding-float.html': 1,
    'css/css-transforms/animation/rotate-interpolation.html': 360,
    'css/css-transforms/animation/scale-interpolation.html': 360,
    'css/css-transforms/animation/transform-interpolation-006.html': 96,
    'css/css-transforms/animation/translate-interpolation.html': 408,
    'css/css-transforms/parsing/perspective-origin-computed.html': 21,
    'css/css-transforms/parsing/transform-computed.html': 9,
    'css/css-transforms/parsing/transform-origin-computed.html': 23,
    'css/css-transforms/rv8-static-transform.html': 1,
    'css/css-ui/animation/cursor-no-interpolation.html': 42,
    'css/cssom/CSSConditionRule-conditionText.html': 1,
    'css/cssom/CSSGroupingRule-cssRules.html': 1,
    'css/cssom/CSSKeyframesRule.html': 2,
    'css/cssom/CSSKeyframeRule.html': 2,
    'css/cssom/CSSKeyframeRule-keyText.html': 3,
    'css/cssom/CSSFontFaceRule.html': 1,
    'css/cssom/CSSNamespaceRule.html': 1,
    'css/cssom/CSSStyleRule.html': 10,
    'css/cssom/CSSStyleRule-set-selectorText-namespace.html': 5,
    'css/cssom/selectorSerialize.html': 23,
    'css/cssom/serialize-namespaced-type-selectors.html': 60,
    'css/cssom/set-selector-text-attachment.html': 1,
    'css/cssom/MutationObserver-style.html': 2,
    'css/cssom/css-style-attr-decl-block.html': 7,
    **{f'css/cssom/cssstyledeclaration-mutationrecord-{i:03}.html': 1 for i in range(1, 6)},
    'css/cssom/css-style-reparse.html': 2,
    'css/cssom/caretPositionFromPoint-audioVideo.html': 2,
    'css/cssom/caretPositionFromPoint-in-flex-container.html': 3,
    'css/cssom/caretPositionFromPoint-with-transformation.html': 1,
    'css/cssom/caretRangeFromPoint.tentative.html': 8,
    'css/cssom/caretRangeFromPoint-replace-document.tentative.html': 1,
    'css/cssom/caretRangeFromPoint-textarea-transform.tentative.html': 2,
    'css/cssom/inline-style-serialization.html': 3,
    'css/cssom/cssstyledeclaration-csstext.html': 11,
    'css/cssom/cssstyledeclaration-csstext-all-shorthand.html': 6,
    'css/cssom/cssstyledeclaration-csstext-final-delimiter.html': 3,
    'css/cssom/cssstyledeclaration-csstext-important.html': 1,
    'css/cssom/cssstyledeclaration-csstext-setter.window.html': 9,
    'css/cssom/cssstyledeclaration-custom-properties.html': 1,
    'css/cssom/cssstyledeclaration-registered-custom-properties.html': 2,
    'css/cssom/rv8-late-property-registration.html': 1,
    'css/cssom/cssstyledeclaration-mutability.html': 3,
    'css/cssom/style-properties-prototypes.html': 8,
    'css/cssom/escape.html': 10,
    'css/cssom/computed-style-002.html': 1,
    'css/cssom/computed-style-003.html': 1,
    'css/cssom/computed-style-004.html': 2,
    'css/cssom/getComputedStyle-dynamic-subdoc.html': 1,
    'css/cssom-view/HTMLBody-ScrollArea_quirksmode.html': 10,
    'css/cssom-view/client-props-inline-list-item.html': 1,
    'css/cssom-view/rv8-flex-scroll-origin.html': 8,
    'css/cssom-view/rv8-svg-overlay-barriers.html': 3,
    'css/cssom-view/rv8-svg-rounded-edges.html': 6,
    'css/cssom-view/svg-line-client-rects.html': 6,
    'css/cssom-view/svg-rect-event-target.html': 6,
    'css/cssom-view/svg-rect-live-client-geometry.html': 9,
    'css/cssom-view/svg-styled-capture.html': 4,
    'css/cssom-view/scroll-options-axes.html': 6,
    'css/cssom-view/scroll-attribute-axes.html': 5,
    'css/cssom-view/scrollWidthHeight-negative-margin-001.html': 4,
    'css/cssom-view/scrollWidthHeight-overflow-visible-margin-collapsing.html': 140,
    'css/cssom-view/scrollWidthHeight-overflow-visible-negative-margins.html': 50,
    'css/cssom-view/scrollWidthHeight-subpixel-position.tentative.html': 36,
    'css/cssom-view/offset-size-fragments.html': 5,
    'css/cssom-view/htmlelement-offset-width-001.html': 1,
    'css/cssom-view/offsetParent-block-in-inline.html': 1,
    'css/cssom-view/offsetTopLeftInScrollableParent.html': 8,
    'css/cssom-view/offsetTopLeft-empty-inline-offset.html': 6,
    'css/cssom-view/offsetTopLeft-table-caption.html': 1,
    'css/cssom-view/outer-svg.html': 2,
    'css/cssom-view/pt-to-px-width.html': 1,
    'css/cssom-view/table-border-collapse-client-width-height.html': 1,
    'css/cssom-view/table-border-separate-client-width-height.html': 1,
    'css/cssom-view/table-with-border-client-width-height.html': 1,
    'css/cssom-view/scroll-nested-transforms.html': 1,
    'css/cssom-view/scroll-offset-after-reinsertion.html': 4,
    'css/cssom-view/scroll-offset-after-display-change.html': 5,
    'css/cssom-view/scrollHeight-moved-sibling.html': 8,
    'dom/nodes/moveBefore/Node-moveBefore.html': 32,
    'dom/nodes/moveBefore/live-range-updates.html': 3,
    'dom/nodes/moveBefore/moveBefore-name-map.html': 3,
    'dom/nodes/moveBefore/moveBefore-nodeiterator.html': 1,
    'dom/nodes/moveBefore/mutation-observer.html': 2,
    'dom/nodes/moveBefore/mutation-observer-moved-subtree.window.html': 1,
    'dom/nodes/moveBefore/throws-exception.html': 1,
    'dom/nodes/moveBefore/moveBefore-scroll-offset-preserve.html': 2,
    'dom/nodes/moveBefore/moveBefore-parent-slot-changed-detach.html': 3,
    'css/geometry/DOMMatrix-001.html': 138,
    'css/geometry/DOMMatrix-002.html': 13,
    'css/geometry/DOMMatrix-003.html': 24,
    'css/geometry/DOMMatrix-a-f-alias.html': 36,
    'css/geometry/DOMMatrix-attributes.html': 22,
    'css/geometry/DOMMatrix-css-string.worker.html': 11,
    'css/geometry/DOMMatrix-invert-invertible.html': 6,
    'css/geometry/DOMMatrix-invert-non-invertible.html': 2,
    'css/geometry/DOMMatrix-invert-preserves-2d.html': 2,
    'css/geometry/DOMMatrix-invertSelf.html': 4,
    'css/geometry/DOMMatrix-newobject.html': 30,
    'css/geometry/DOMMatrix-stringifier.html': 78,
    'css/geometry/DOMMatrix-typed-views.html': 44,
    'css/geometry/DOMMatrix2DInit-validate-fixup.html': 112,
    'css/geometry/DOMMatrixInit-validate-fixup.html': 91,
    'css/geometry/DOMPoint-001.html': 16,
    'css/geometry/DOMPoint-002.html': 40,
    'css/geometry/DOMQuad-001.html': 33,
    'css/geometry/DOMQuad-002.html': 17,
    'css/geometry/DOMQuad-nan.html': 8,
    'css/geometry/DOMRect-001.html': 30,
    'css/geometry/DOMRect-002.html': 32,
    'css/geometry/DOMRect-nan.html': 8,
    'css/geometry/DOMRectList.html': 5,
    'css/geometry/WebKitCSSMatrix.html': 3,
    'css/geometry/WebKitCSSMatrix.worker.html': 1,
    'css/geometry/historical.html': 39,
    'css/geometry/rv8-rotation-axis.window.html': 2,
    'css/geometry/spec-examples.html': 7,
    'css/geometry/structured-serialization.html': 31,
    'css/cssom-view/DOMRectList.html': 2,
    'css/cssom-view/rectlist-snapshot.window.html': 2,
    'css/cssom-view/cssom-getClientRects.html': 1,
    'css/cssom-view/instant-scroll-results.html': 7,
    'css/cssom-view/smooth-scroll-playback.html': 5,
    'css/cssom-view/smooth-scroll-nonstop.html': 2,
    'css/cssom-view/smooth-scroll-in-load-event.html': 1,
    'css/cssom-view/scrollIntoView-smooth.html': 4,
    'css/cssom-view/scrollIntoView-horizontal-tb-writing-mode-and-rtl-direction.html': 9,
    'css/css-position/rv8-static-inline-edges.html': 2,
    'css/css-position/rv8-float-in-relative-inline.html': 4,
    'css/cssom-view/element-scroll-arguments.html': 12,
    'css/cssom-view/window-scroll-arguments.html': 12,
    'dom/events/scrolling/instant-scroll-targets.html': 1,
    'dom/events/scrolling/scrollend-event-fired-after-instant-scroll-in-microtask.html': 1,
    'dom/events/scrolling/scroll-event-fired-to-element.html': 4,
    'dom/events/scrolling/scrollend-fires-to-text-input.html': 5,
    **{
        f'dom/events/scrolling/scrollend-event-fired-for-{page}.html?include={target}-{action}-{behavior}': 1
        for page, actions in [('programmatic-scroll', ('scrollTo', 'scrollBy')),
                              ('scroll-attr-change', ('scrollTop', 'scrollLeft'))]
        for action in actions
        for target in ('root', 'subframe')
        for behavior in ('auto', 'smooth')
    },
    'dom/events/scrolling/scrollend-event-fired-for-scrollIntoView.html?include=nested-scrollIntoView': 1,
    **{
        f'dom/events/scrolling/scrollend-event-fired-for-scrollIntoView.html?include={target}-inline-{edge}-block-{edge}-behavior-{behavior}': 1
        for target in ('root', 'subframe')
        for edge, behavior in [('end', 'auto'), ('start', 'smooth')]
    },
    'visual-viewport/cached-iframe-size.html': 1,
    'visual-viewport/viewport-no-resize-event-on-overflow-recalc.html': 1,
    'visual-viewport/viewport-read-size-causes-layout.html': 1,
    'visual-viewport/viewport-read-size-in-iframe-causes-layout.html': 1,
    'visual-viewport/viewport-resize-event-on-iframe-show.html': 1,
    'visual-viewport/viewport-resize-event-on-iframe-size-change.html': 1,
    'visual-viewport/viewport-scrollbars-cause-resize-in-iframe.html': 1,
    'visual-viewport/viewport-scrollbars-cause-resize.html': 3,
    'visual-viewport/viewport-type.html': 2,
    'visual-viewport/viewport-unscaled-scale-iframe.html': 1,
    'visual-viewport/viewport-unscaled-scale.html': 1,
    'visual-viewport/viewport-unscaled-scroll-iframe.html': 4,
    'visual-viewport/viewport-unscaled-scroll.html': 4,
    'visual-viewport/viewport-unscaled-size-iframe.html': 4,
    'visual-viewport/viewport-unscaled-size.html': 4,
    'css/cssom-view/cssom-view-img-attributes-001.html': 4,
    'css/cssom-view/HTMLImageElement-x-and-y-ignore-transforms.html': 1,
    'css/cssom-view/visibility-box-changes.html': 3,
    'css/cssom-view/elementsFromPoint-block-in-inline.html': 6,
    'css/cssom-view/MediaQueryList-addListener-removeListener.html': 8,
    'css/cssom-view/MediaQueryList-extends-EventTarget.html': 7,
    'css/cssom-view/MediaQueryList-extends-EventTarget-interop.html': 8,
    'css/cssom-view/MediaQueryList-change-event-matches-value.html': 1,
    'css/cssom-view/MediaQueryList-change-listeners-during-dispatch.html': 1,
    'css/cssom-view/matchMedia.html': 10,
    'css/cssom-view/matchMedia-display-none-iframe.html': 2,
    'css/cssom-view/mouseEvent.html': 3,
    'css/cssom-view/client-props-input.html': 1,
    'css/cssom-view/client-size-adoption.html': 4,
    'css/cssom-view/range-bounding-client-rect-with-display-contents.html': 1,
    'css/cssom-view/range-bounding-client-rect-with-nested-text.html': 1,
    'css/cssom-view/caret-position-source.html': 9,
    'css/cssom-view/range-client-rects-boundaries.html': 7,
    'css/cssom-view/range-client-rects-surrogate-indexing.html': 1,
    'css/css-text/line-break/line-break-anywhere-graphemes.html': 2,
    'css/css-text/line-breaking/line-breaking-atomic-nowrap-001.html': 4,
    'css/css-text/line-breaking/line-breaking-atomic-nowrap-002.html': 1,
    'css/css-text/overflow-wrap/overflow-wrap-anywhere-span-002.html': 1,
    'css/css-text/overflow-wrap/overflow-wrap-break-word-keep-all-001.html': 2,
    'css/css-text/overflow-wrap/overflow-wrap-break-word-long-crash.html': 1,
    'css/css-text/overflow-wrap/overflow-wrap-break-word-span-002.html': 1,
    'css/css-text/overflow-wrap/overflow-wrap-break-word-white-space-crash.html': 1,
    'css/css-text/overflow-wrap/overflow-wrap-break-word-white-space-crash-002.html': 1,
    'css/css-text/overflow-wrap/word-wrap-alias.html': 2,
    'css/cssom-view/scrollParent.html': 12,
    'css/cssom-view/scrollParent-quirks-mode.html': 1,
    'css/cssom-view/scrollParent-shadow-tree.html': 4,
    'css/cssom-view/scrollParent-slotted-target.html': 2,
    'css/selectors/placeholder-shown.html': 7,
    'css/selectors/invalidation/placeholder-shown.html': 4,
    'css/selectors/invalidation/placeholder-shown-range-reset.html': 20,
    'css/selectors/selector-placeholder-shown-emptify-placeholder.html': 2,
    'html/semantics/selectors/pseudo-classes/placeholder-shown-type-change.html': 1,
    'css/selectors/invalidation/rv8-empty-siblings.html': 2,
    'css/css-typed-om/factory-absolute-length.html': 7,
    'css/css-typed-om/factory-duration.html': 2,
    'css/css-typed-om/factory-frequency.html': 2,
    'css/css-typed-om/factory-font-relative-length.html': 12,
    'css/css-typed-om/rv8-calc-sums.html': 8,
    'css/css-typed-om/rv8-unit-conversions.html': 3,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/add-two-types.tentative.html': 7,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/arithmetic.tentative.html': 67,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/create-a-type.tentative.html': 8,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/cssMathInvert-type.html': 3,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/cssMathNegate-type.html': 2,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/cssMathValue.tentative.html': 23,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/cssnumericvalue-multiply-two-types.tentative.html': 7,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/equals.tentative.html': 11,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/numeric-factory.tentative.html': 34,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/parse.tentative.html': 18,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/to.tentative.html': 18,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/toSum.tentative.html': 11,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/cssUnitValue.html': 36,
    'css/css-typed-om/stylevalue-subclasses/numeric-objects/cssUnitValue-value.html': 1,
    'css/cssom/computed-style-set-property.html': 5,
    'css/cssom/getComputedStyle-detached-subtree.html': 6,
    'css/cssom/getComputedStyle-display-none-001.html': 2,
    'css/cssom/getComputedStyle-display-none-002.html': 1,
    'css/cssom/getComputedStyle-display-none-003.html': 1,
    'css/cssom/getComputedStyle-property-order.html': 1,
    'css/cssom/getComputedStyle-select-option.html': 3,
    'css/cssom/getComputedStyle-logical-enumeration.html': 1,
    'css/cssom/getComputedStyle-getter-v-properties.tentative.html': 10,
    'css/css-variables/variable-invalidation.html': 4,
    'css/css-variables/variable-cssText.html': 11,
    'css/css-variables/variable-reference-variable.html': 2,
    'css/css-variables/vars-border-shorthand-serialize.html': 3,
    'css/cssom/HTMLLinkElement-disabled-001.html': 2,
    'css/cssom/HTMLLinkElement-disabled-002.html': 1,
    'css/cssom/HTMLLinkElement-disabled-003.html': 1,
    'css/cssom/HTMLLinkElement-disabled-004.html': 1,
    'css/cssom/HTMLLinkElement-disabled-005.html': 1,
    'css/cssom/HTMLLinkElement-disabled-006.html': 1,
    'css/cssom/HTMLLinkElement-disabled-007.html': 1,
    'css/cssom/CSSGroupingRule-insertRule.html': 7,
    'css/cssom/CSSRuleList.html': 1,
    'css/cssom/CSSStyleSheet.html': 17,
    'css/cssom/CSSStyleSheet-constructable.html': 32,
    'css/cssom/CSSStyleSheet-constructable-baseURL.html': 3,
    'css/cssom/CSSStyleSheet-constructable-cssRules.html': 1,
    'css/cssom/CSSStyleSheet-constructable-disabled-regular-sheet-insertion.html': 1,
    'css/cssom/CSSStyleSheet-constructable-disallow-import.tentative.html': 4,
    'css/cssom/CSSStyleSheet-constructable-duplicate.html': 4,
    'css/cssom/CSSStyleSheet-constructable-invalidation.html': 3,
    'css/cssom/CSSStyleSheet-constructable-replace-cssRules.html': 2,
    'css/cssom/CSSStyleSheet-constructable-replace-on-regular-sheet.html': 3,
    'css/cssom/CSSStyleSheet-constructable-replace-thenable.html': 1,
    'css/cssom/CSSStyleSheet-modify-after-removal.html': 2,
    'css/cssom/CSSStyleSheet-template-adoption.html': 1,
    'css/cssom/link-element-stylesheet-title.html': 2,
    'css/cssom/preferred-stylesheet-order.html': 1,
    'css/cssom/preferred-stylesheet-reversed-order.html': 1,
    'css/cssom/stylesheet-title.html': 2,
    'css/cssom/StyleSheetList.html': 1,
    'css/cssom/StyleSheetList-constructable.html': 1,
    'css/cssom/StyleSheetList-constructable-shadow.html': 1,
    'css/cssom/StyleSheetList-constructable-shadow-with-style-recalc.html': 1,
    'css/cssom/StyleSheetList-constructable-with-style-recalc.html': 1,
    'css/cssom/adoptedstylesheets-modify-array-and-sheet.html': 3,
    'css/cssom/adoptedstylesheets-observablearray.html': 4,
    'css/cssom/cssimportrule-parent.html': 1,
    'css/cssom/cssimportrule-sheet-identity.html': 1,
    'css/cssom/cssom-fontfacerule.html': 1,
    'css/cssom/cssom-fontfacerule-constructors.html': 2,
    'css/cssom/cssstyledeclaration-cssfontrule.tentative.html': 1,
    'css/cssom/property-accessors.html': 9,
    'css/cssom/getComputedStyle-insets-sticky.html': 252,
    'css/cssom/getComputedStyle-insets-sticky-container-for-abspos.html': 252,
    'css/cssom/insertRule-across-context.html': 2,
    'css/cssom/insertRule-charset-no-index.html': 2,
    'css/cssom/insertRule-import-no-index.html': 2,
    'css/cssom/insertRule-namespace-no-index.html': 3,
    'css/cssom/insertRule-no-index.html': 2,
    'css/cssom/insertRule-syntax-error-01.html': 1,
    'css/cssom/MediaList.html': 1,
    'css/cssom/medialist-interfaces-001.html': 4,
    'css/cssom/medialist-interfaces-002.html': 3,
    'css/cssom/medialist-interfaces-004.html': 2,
    'webidl/ecmascript-binding/observable-array-no-leak-of-internals.window.html': 1,
    'webidl/ecmascript-binding/observable-array-ownkeys.window.html': 1,
    'css/cssom/variable-names.html': 6,
    **ENCODING_WORKERS,
    **{f'encoding/{name}.any.html': n for name, n in ENCODING_TESTS.items()},
    'encoding/rv8-encode-into-prefix.any.html': 2,
    'encoding/textdecoder-utf16-surrogates.any.html': 10,
    'encoding/textdecoder-arguments.any.html': 4,
    'encoding/textdecoder-copy.any.html': 2,
    'encoding/textdecoder-fatal.any.html': 36,
    'encoding/textdecoder-fatal-streaming.any.html': 8,
    'encoding/textdecoder-mistakes.any.html': 108,
    'encoding/textdecoder-streaming.any.html': 32,
    'dom/nodes/DOMImplementation-createDocument.html': 434,
    'dom/nodes/DOMImplementation-createDocumentType.html': 82,
    'dom/nodes/DOMImplementation-createHTMLDocument-with-saved-implementation.html': 1,
    'dom/nodes/DOMImplementation-createHTMLDocument.html': 13,
    'dom/nodes/DOMImplementation-hasFeature.html': 137,
    'trusted-types/trusted-types-createHTMLDocument.html': 13,
    'dom/nodes/Document-constructor-svg.svg': 4,
    'dom/nodes/Document-constructor-xml.xml': 4,
    'dom/nodes/Document-constructor.html': 5,
    'dom/nodes/Document-contentType/contentType/createDocument.html': 1,
    'dom/nodes/Document-contentType/contentType/createHTMLDocument.html': 1,
    'dom/nodes/Document-doctype.html': 2,
    'dom/nodes/Document-implementation.html': 2,
    'dom/nodes/DocumentType-literal-xhtml.xhtml': 1,
    'dom/nodes/DocumentType-literal.html': 1,
    'dom/nodes/DocumentType-remove.html': 4,
    'dom/nodes/Document-adoptNode.html': 4,
    'dom/nodes/Document-adoptNode-DocumentFragment-with-host.window.html': 7,
    'dom/nodes/Node-mutation-adoptNode.html': 2,
    'dom/nodes/Node-appendChild.html': 11,
    'dom/nodes/Node-insertBefore.html': 40,
    'dom/nodes/adoption.window.html': 6,
    'dom/nodes/adopted-iframe-load.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-script-and-iframe.html': 4,
    'dom/nodes/insertion-removing-steps/Node-append-form-and-script-from-fragment.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-script-and-button-from-div.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-script-and-custom-from-fragment.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-script-and-div-from-fragment.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-script-and-source-from-fragment.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-script-in-script.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-script-with-mutation-observer-takeRecords.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-text-and-script-in-style.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-text-in-script.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-three-scripts-from-fragment.html': 1,
    'dom/nodes/insertion-removing-steps/Node-appendChild-three-scripts.html': 1,
    'dom/nodes/insertion-removing-steps/blur-event.window.html': 2,
    'dom/nodes/insertion-removing-steps/insertion-removing-steps-script.window.html': 1,
    'dom/nodes/insertion-removing-steps/later-script-removed-by-earlier-script.html': 2,
    'dom/nodes/insertion-removing-steps/script-does-not-run-on-child-removal.window.html': 1,
    'dom/nodes/moveBefore/child-style-preserve.html': 1,
    'dom/nodes/moveBefore/custom-element-move-reactions.html': 6,
    'dom/nodes/moveBefore/listed-form-element-reset.html': 1,
    'dom/nodes/moveBefore/moveBefore-from-light-to-shadow.html': 1,
    'dom/nodes/moveBefore/moveBefore-lang.html': 1,
    'dom/nodes/moveBefore/moveBefore-selector-matching.html': 1,
    'dom/nodes/moveBefore/moveBefore-shadow-inside.html': 1,
    'dom/nodes/moveBefore/moveBefore-shadow-root.html': 1,
    'dom/nodes/moveBefore/script-move-before.html': 2,
    'dom/nodes/moveBefore/select-option-optgroup.html': 2,
    'dom/nodes/moveBefore/slotchange-events.html': 4,
    'dom/nodes/moveBefore/style-applies.html': 1,
    'html/semantics/scripting-1/the-script-element/change-src-attr-prepare-a-script.html': 1,
    'dom/nodes/Document-createElement.html': 147,
    'dom/nodes/Document-createElement-namespace.html': 51,
    'dom/nodes/Document-createElementNS.html': 596,
    'dom/nodes/Document-importNode.html': 5,
    'dom/nodes/name-validation.html': 5,
    'dom/nodes/case.html': 285,
    'dom/nodes/Element-tagName.html': 6,
    'dom/nodes/rv8-element-local-name.html': 2,
    'dom/nodes/Node-cloneNode-XMLDocument.html': 1,
    'dom/nodes/Node-cloneNode-document-allow-declarative-shadow-roots.window.html': 1,
    'dom/nodes/Node-cloneNode-document-with-doctype.html': 3,
    'dom/nodes/Node-cloneNode-external-stylesheet-no-bc.sub.html': 1,
    'dom/nodes/Node-cloneNode-svg.html': 4,
    'html/semantics/document-metadata/the-style-element/historical.html': 1,
    'html/semantics/document-metadata/the-style-element/mutations.window.html': 5,
    'html/semantics/document-metadata/the-style-element/non-parser-created-doc.html': 1,
    'html/semantics/document-metadata/the-style-element/style-child-text.html': 2,
    'html/semantics/document-metadata/the-style-element/style-load-mutate-while-parsing.xhtml': 1,
    'html/semantics/document-metadata/the-style-element/style_disabled.html': 1,
    'html/semantics/document-metadata/the-style-element/style_load_async.html': 1,
    'html/semantics/document-metadata/the-style-element/style_load_event.html': 1,
    'html/semantics/document-metadata/the-style-element/style_media.html': 1,
    'html/semantics/document-metadata/the-style-element/style_media_change.html': 2,
    'html/semantics/document-metadata/the-style-element/style_non_matching_media.html': 1,
    'html/semantics/document-metadata/the-style-element/style_type_change.html': 3,
    'html/semantics/document-metadata/the-style-element/style_type_html.html': 5,
    'html/semantics/document-metadata/the-style-element/style_type_svg.svg': 5,
    'svg/styling/attr-style-media.html': 3,
    'svg/styling/attr-style-title.html': 3,
    'svg/styling/attr-style-type.html': 3,
    'svg/styling/style-parser.html': 4,
    'svg/styling/style-sheet-lifecycle.html': 4,
    'svg/types/SVGElement.ownerSVGElement-01.html': 16,
    'svg/types/SVGElement.ownerSVGElement-02.html': 2,
    'dom/nodes/Document-getElementById.html': 18,
    'dom/nodes/DocumentFragment-getElementById.html': 5,
    'dom/nodes/rv8-getElementById-utf16.window.html': 12,
    'dom/nodes/Element-closest.html': 29,
    'dom/nodes/ParentNode-querySelector-All.html': 1975,
    'dom/nodes/querySelector-mixed-case.html': 1,
    'dom/nodes/ParentNode-querySelectors-namespaces.html': 1,
    'dom/nodes/ParentNode-querySelectorAll-removed-elements.html': 1,
    'dom/nodes/DocumentFragment-querySelectorAll-after-modification.html': 1,
    'dom/nodes/ParentNode-querySelector-scope.html': 4,
    'css/selectors/has-basic.html': 18,
    'css/selectors/has-matches-to-uninserted-elements.html': 12,
    'css/selectors/has-relative-argument.html': 35,
    'css/selectors/has-argument-with-explicit-scope.html': 13,
    'shadow-dom/getElementById-dynamic-001.html': 1,
    'shadow-dom/getElementById-dynamic-002.html': 1,
    'dom/nodes/Document-getElementsByTagName.html': 18,
    'dom/nodes/Element-getElementsByTagName.html': 19,
    'dom/nodes/Element-getElementsByTagName-change-document-HTMLNess.html': 1,
    'dom/nodes/Document-getElementsByTagNameNS.html': 14,
    'dom/nodes/Element-getElementsByTagNameNS.html': 16,
    'dom/nodes/Document-createTextNode.html': 6,
    'dom/nodes/Document-createComment.html': 6,
    'dom/nodes/Document-createCDATASection.html': 1,
    'dom/nodes/Document-createCDATASection-xhtml.xhtml': 7,
    'dom/nodes/Document-createProcessingInstruction.html': 12,
    'dom/nodes/Document-createProcessingInstruction-xhtml.xhtml': 12,
    'dom/nodes/Document-createAttribute.html': 36,
    'dom/nodes/attributes.html': 67,
    'dom/nodes/rv8/attribute-attachment.html': 5,
    'dom/nodes/rv8/attribute-code-units.html': 7,
    'dom/nodes/rv8/reflection.html': 11,
    'dom/nodes/rv8/detached-attributes.html': 4,
    'dom/nodes/rv8/equal-attributes.html': 2,
    'dom/nodes/rv8/class-tokens.html': 16,
    'dom/nodes/attributes-namednodemap.html': 8,
    'dom/nodes/attributes-namednodemap-cross-document.window.html': 2,
    'dom/nodes/Element-setAttribute-crbug-1138487.html': 1,
    'dom/nodes/Element-hasAttribute.html': 2,
    'dom/nodes/Element-hasAttributes.html': 2,
    'dom/nodes/Element-removeAttribute.html': 2,
    'dom/nodes/Element-removeAttributeNS.html': 1,
    'dom/nodes/Element-setAttribute.html': 2,
    'dom/nodes/Element-children.html': 2,
    'dom/nodes/Element-childElementCount.html': 1,
    'dom/nodes/Element-childElementCount-nochild.html': 1,
    'dom/nodes/Element-childElementCount-dynamic-add.html': 1,
    'dom/nodes/Element-childElementCount-dynamic-remove.html': 1,
    'dom/nodes/Element-childElement-null-svg.svg': 1,
    'dom/nodes/Element-childElement-null-xhtml.xhtml': 1,
    'dom/nodes/Element-childElement-null.html': 1,
    'dom/nodes/Element-childElementCount-dynamic-add-svg.svg': 1,
    'dom/nodes/Element-childElementCount-dynamic-add-xhtml.xhtml': 1,
    'dom/nodes/Element-childElementCount-dynamic-remove-svg.svg': 1,
    'dom/nodes/Element-childElementCount-dynamic-remove-xhtml.xhtml': 1,
    'dom/nodes/Element-childElementCount-nochild-svg.svg': 1,
    'dom/nodes/Element-childElementCount-nochild-xhtml.xhtml': 1,
    'dom/nodes/Element-childElementCount-svg.svg': 1,
    'dom/nodes/Element-childElementCount-xhtml.xhtml': 1,
    'dom/nodes/Element-firstElementChild-namespace-svg.svg': 1,
    'dom/nodes/Element-firstElementChild-namespace-xhtml.xhtml': 1,
    'dom/nodes/Element-firstElementChild-namespace.html': 1,
    'dom/nodes/Element-firstElementChild-svg.svg': 1,
    'dom/nodes/Element-firstElementChild-xhtml.xhtml': 1,
    'dom/nodes/Element-firstElementChild.html': 1,
    'dom/nodes/Element-lastElementChild-svg.svg': 1,
    'dom/nodes/Element-lastElementChild-xhtml.xhtml': 1,
    'dom/nodes/Element-lastElementChild.html': 1,
    'dom/nodes/Element-nextElementSibling-svg.svg': 1,
    'dom/nodes/Element-nextElementSibling-xhtml.xhtml': 1,
    'dom/nodes/Element-nextElementSibling.html': 1,
    'dom/nodes/Element-previousElementSibling-svg.svg': 1,
    'dom/nodes/Element-previousElementSibling-xhtml.xhtml': 1,
    'dom/nodes/Element-previousElementSibling.html': 1,
    'dom/nodes/Element-siblingElement-null-svg.svg': 1,
    'dom/nodes/Element-siblingElement-null-xhtml.xhtml': 1,
    'dom/nodes/Element-siblingElement-null.html': 1,
    'dom/nodes/ChildNode-before.html': 45,
    'dom/nodes/ChildNode-after.html': 45,
    'dom/nodes/ChildNode-replaceWith.html': 33,
    'dom/nodes/remove-next-sibling-during-replace-with.html': 1,
    'dom/nodes/moveBefore/moveBefore-id-map.html': 4,
    'dom/nodes/Node-replaceChild.html': 29,
    'dom/nodes/append-on-Document.html': 5,
    'dom/nodes/prepend-on-Document.html': 5,
    'dom/nodes/ParentNode-children.html': 1,
    'dom/nodes/ParentNode-append.html': 25,
    'dom/nodes/ParentNode-prepend.html': 22,
    'dom/nodes/ParentNode-replaceChildren.html': 31,
    'dom/nodes/rv8-live-element-count.html': 7,
    'dom/nodes/Element-classlist.html': 1420,
    'dom/lists/DOMTokenList-iteration.html': 6,
    'webidl/ecmascript-binding/rv8-indexed-list.html': 5,
    'custom-elements/reactions/DOMTokenList.html': 19,
    'dom/nodes/Node-childNodes.html': 6,
    'dom/nodes/Node-cloneNode.html': 135,
    'dom/nodes/Node-compareDocumentPosition.html': 1444,
    'dom/nodes/Node-compareDocumentPosition-attributes.html': 10,
    'dom/nodes/rv8-sibling-position.window.html': 1,
    'dom/nodes/Node-contains.html': 1482,
    'dom/nodes/Node-contains-xml.xml': 8,
    'dom/nodes/rv8-disconnected-position.html': 2,
    'dom/nodes/Node-lookupNamespaceURI.html': 75,
    'dom/nodes/Node-lookupPrefix.xhtml': 11,
    'dom/nodes/ProcessingInstruction-literal-1.xhtml': 1,
    'dom/nodes/ProcessingInstruction-literal-2.xhtml': 1,
    'dom/nodes/Node-isEqualNode.html': 9,
    'dom/nodes/Node-isEqualNode-xhtml.xhtml': 14,
    'dom/nodes/Node-isSameNode.html': 9,
    'dom/nodes/Node-nodeName.html': 6,
    'dom/nodes/Node-nodeName-xhtml.xhtml': 7,
    'dom/nodes/Node-nodeValue.html': 7,
    'dom/nodes/Node-properties.html': 726,
    'dom/nodes/Node-textContent.html': 81,
    'dom/nodes/rootNode.html': 5,
    'dom/nodes/Comment-constructor.html': 16,
    'dom/attributes-are-nodes.html': 4,
    'dom/nodes/insert-adjacent.html': 14,
    'dom/nodes/Element-insertAdjacentElement.html': 6,
    'dom/nodes/Element-insertAdjacentText.html': 6,
    'dom/nodes/CharacterData-appendChild.html': 9,
    'dom/nodes/CharacterData-appendData.html': 14,
    'dom/nodes/CharacterData-data.html': 16,
    'dom/nodes/CharacterData-deleteData.html': 18,
    'dom/nodes/CharacterData-insertData.html': 18,
    'dom/nodes/CharacterData-remove.html': 12,
    'dom/nodes/CharacterData-replaceData.html': 34,
    'dom/nodes/CharacterData-substringData.html': 28,
    'dom/nodes/CharacterData-surrogates.html': 8,
    'dom/nodes/Node-normalize.html': 4,
    'dom/nodes/Node-normalize-live-boundaries.html': 3,
    'dom/nodes/Node-normalize-oldValue.html': 2,
    'dom/nodes/Node-adjacent-text-ranges.window.html': 3,
    'dom/nodes/Document-createEvent-touchevent.window.html': 3,
    'touch-events/expose-legacy-touch-event-apis.html': 16,
    'touch-events/historical.html': 8,
    'touch-events/touch-touchevent-constructor.html': 5,
    'dom/nodes/Text-constructor.html': 16,
    'dom/nodes/Text-joined-code-units.html': 5,
    'dom/nodes/Text-splitText.html': 6,
    'dom/nodes/Text-wholeText.html': 1,
    'dom/nodes/query-target-in-load-event.html': 1,
    'dom/nodes/Document-createTreeWalker.html': 5,
    'dom/interface-objects.html': 23,
    'shadow-dom/untriaged/shadow-trees/upper-boundary-encapsulation/dom-tree-accessors-001.html': 14,
    'shadow-dom/untriaged/shadow-trees/upper-boundary-encapsulation/ownerdocument-001.html': 6,
    'shadow-dom/untriaged/shadow-trees/upper-boundary-encapsulation/ownerdocument-002.html': 18,
    'dom/traversal/NodeFilter-constants.html': 2,
    'dom/traversal/rv8-filter-receiver.window.html': 2,
    'dom/traversal/NodeIterator-before-removal.window.html': 7,
    'dom/traversal/NodeIterator-removal.html': 25,
    'dom/traversal/NodeIterator-removal-during-filtering.html': 4,
    'dom/traversal/NodeIterator.html': 766,
    'dom/traversal/TreeWalker-acceptNode-filter-cross-realm-null-browsing-context.html': 1,
    'dom/traversal/TreeWalker-acceptNode-filter-cross-realm.html': 5,
    'dom/traversal/TreeWalker-acceptNode-filter.html': 14,
    'dom/traversal/TreeWalker-basic.html': 6,
    'dom/traversal/TreeWalker-currentNode.html': 4,
    'dom/traversal/TreeWalker-nextNode-detached-currentNode.window.html': 3,
    'dom/traversal/TreeWalker-nextNode-root-boundary.window.html': 2,
    'dom/traversal/TreeWalker-previousNodeLastChildReject.html': 1,
    'dom/traversal/TreeWalker-previousSiblingLastChildSkip.html': 1,
    'dom/traversal/TreeWalker-realm.html': 2,
    'dom/traversal/TreeWalker-traversal-reject.html': 6,
    'dom/traversal/TreeWalker-traversal-skip-most.html': 2,
    'dom/traversal/TreeWalker-traversal-skip.html': 6,
    'dom/traversal/TreeWalker-walking-outside-a-tree.html': 1,
    'dom/traversal/TreeWalker.html': 761,
    'dom/ranges/Range-cloneContents-around-shadow.html': 25,
    'dom/ranges/Range-cloneContents-in-ShadowRoot.html': 4,
    'dom/ranges/Range-deleteContents-around-shadow.html': 27,
    'dom/ranges/Range-deleteContents-in-ShadowRoot.html': 4,
    'dom/ranges/Range-extractContents-around-shadow.html': 44,
    'dom/ranges/Range-extractContents-in-ShadowRoot.html': 4,
    'dom/ranges/Range-mutations-appendData.html': 384,
    'dom/ranges/Range-mutations-dataChange.html': 2808,
    'dom/ranges/Range-mutations-deleteData.html': 564,
    'dom/ranges/Range-mutations-insertData.html': 382,
    'dom/ranges/Range-mutations-normalize.html': 6,
    'dom/ranges/Range-mutations-replaceData.html': 1146,
    'dom/ranges/Range-mutations-splitText.html': 116,
    'dom/ranges/Range-remove-all.window.html': 1,
    'dom/ranges/Range-stringifier.html': 5,
    'dom/nodes/remove-unscopable.html': 6,
    'dom/nodes/MutationObserver-childList.html': 38,
    'dom/nodes/MutationObserver-attributes.html': 42,
    'dom/nodes/MutationObserver-textContent.html': 4,
    'dom/nodes/MutationObserver-characterData.html': 23,
    'dom/nodes/MutationObserver-disconnect.html': 2,
    'dom/nodes/MutationObserver-takeRecords.html': 3,
    'dom/nodes/MutationObserver-callback-arguments.html': 1,
    'dom/nodes/MutationObserver-callback-order.window.html': 3,
    'dom/nodes/MutationObserver-callback-tricky.html': 2,
    'dom/nodes/MutationObserver-cross-realm-callback-report-exception.html': 1,
    'dom/nodes/MutationObserver-document.html': 4,
    'dom/nodes/MutationObserver-inner-outer.html': 3,
    'dom/nodes/MutationObserver-overlapping-registrations.html': 3,
    'dom/nodes/MutationObserver-sanity.html': 16,
    'dom/nodes/MutationObserver-transient-registered-observers.window.html': 17,
    'dom/nodes/MutationObserver-xml-parser.xhtml': 1,
    'dom/nodes/rv8/observer-snapshots.html': 4,
    'content-security-policy/nonce-hiding/dangling-html-or-body.html': 2,
    'content-security-policy/nonce-hiding/nonce-hiding-move-document.html': 1,
    'content-security-policy/nonce-hiding/nonces.html': 44,
    'content-security-policy/nonce-hiding/nonces-css-selector.html': 9,
    'content-security-policy/nonce-hiding/script-nonces-hidden.html': 12,
    'content-security-policy/nonce-hiding/script-nonces-hidden-meta.sub.html': 11,
    'content-security-policy/nonce-hiding/svgscript-nonces-hidden.html': 9,
    'content-security-policy/nonce-hiding/svgscript-nonces-hidden-meta.sub.html': 9,
    'html/semantics/text-level-semantics/the-wbr-element/wbr-soft-wrap.html': 3,
    'shadow-dom/assign-slottables-after-removing-shadow-tree-from-document.html': 1,
    'shadow-dom/build-deep-detached-shadow-then-append-text.html': 1,
    'shadow-dom/declarative/declarative-after-attachshadow.html': 1,
    'shadow-dom/declarative/innerhtml-before-closing-tag.html': 1,
    'shadow-dom/declarative/innerhtml-on-ordinary-template.html': 1,
    'shadow-dom/declarative/move-template-before-closing-tag.html': 3,
    'shadow-dom/declarative/script-access.html': 2,
    'shadow-dom/Document-caretPositionFromPoint.tentative.html': 14,
    'shadow-dom/DocumentOrShadowRoot-prototype-elementFromPoint.html': 41,
    'input-events/rv8-composed.window.html': 4,
    'uievents/rv8-modifiers.window.html': 40,
    'shadow-dom/event-composed.html': 9,
    'shadow-dom/rv8-event-subclasses-composed.html': 84,
    'shadow-dom/event-dispatch-order.tentative.html': 1,
    'shadow-dom/event-inside-shadow-tree.html': 12,
    'shadow-dom/event-inside-slotted-node.html': 20,
    'shadow-dom/event-post-dispatch-no-listeners.html': 5,
    'shadow-dom/event-post-dispatch.html': 16,
    'shadow-dom/untriaged/events/retargeting-focus-events/test-002.html': 1,
    'shadow-dom/untriaged/events/retargeting-focus-events/test-003.html': 1,
    'shadow-dom/form-control-form-attribute.html': 3,
    'shadow-dom/form-control-order.html': 1,
    'shadow-dom/HTMLSlotElement-interface.html': 18,
    'shadow-dom/MouseEvent-prototype-offsetX-offsetY.html': 3,
    'shadow-dom/inline-style-after-flush.html': 4,
    'shadow-dom/rv8-retained-slot-style.html': 2,
    'shadow-dom/imperative-slot-api.html': 16,
    'shadow-dom/imperative-slot-api-slotchange.html': 14,
    'shadow-dom/imperative-slot-fallback-clear.html': 2,
    'shadow-dom/imperative-slot-initial-fallback.html': 2,
    'shadow-dom/manual-slot-transfer-order.html': 1,
    'shadow-dom/named-slot-insertion.html': 2,
    'shadow-dom/offsetParent-across-shadow-boundaries.html': 22,
    'shadow-dom/offsetTop-offsetLeft-across-shadow-boundaries.html': 3,
    'shadow-dom/slot-flatten-nested-reassignment.html': 2,
    'shadow-dom/slot-reconciliation-at-node-removal.html': 1,
    'shadow-dom/slot-removal-transfer.html': 10,
    'shadow-dom/slot-rename-transfer.html': 1,
    'shadow-dom/slotchange-customelements.html': 1,
    'shadow-dom/slotchange-event.html': 32,
    'shadow-dom/slotchange.html': 17,
    'shadow-dom/slots-fallback-in-document.html': 2,
    'shadow-dom/slots-fallback.html': 13,
    'shadow-dom/slots-outside-shadow-dom.html': 1,
    'shadow-dom/slots.html': 26,
    'shadow-dom/Slottable-mixin.html': 4,
    'html/webappapis/microtask-queuing/queue-microtask.window.html': 2,
    'html/webappapis/microtask-queuing/queue-microtask.any.html': 6,
    'html/webappapis/microtask-queuing/queue-microtask-exceptions.any.html': 1,
    'html/webappapis/microtask-queuing/queue-microtask-cross-realm-callback-report-exception.html': 1,
    'html/webappapis/microtask-queuing/rv8-domexception-reporting.any.html': 4,
    'html/webappapis/scripting/event-loops/task_microtask_ordering.html': 2,
    'html/webappapis/scripting/event-loops/microtask_after_script.html': 1,
    'html/webappapis/scripting/event-loops/microtask_after_raf.html': 1,
    'html/webappapis/scripting/event-loops/microtask_before_prepare_the_script_element-01.html': 1,
    SCRIPT_ELEMENT + 'microtasks/checkpoint-after-window-onerror.html': 2,
    SCRIPT_ELEMENT + 'microtasks/checkpoint-after-window-onerror-module.html': 2,
    'html/dom/aria-attribute-reflection.html': 41,
    'html/dom/aria-attribute-reflection.tentative.html': 3,
    'html/dom/documents/resource-metadata-management/document-compatmode-03.html': 1,
    'html/dom/elements/global-attributes/document-dir.html': 3,
    'html/dom/elements/global-attributes/lang-attribute.window.html': 1,
    'html/dom/elements/global-attributes/lang-attribute-shadow.window.html': 6,
    'html/dom/elements/global-attributes/lang-attribute-document-element-replacement.html': 1,
    **{f'html/dom/elements/global-attributes/the-lang-attribute-{i:03}.html': 1
       for i in range(1, 11)},
    'css/css-shadow/host-descendant-invalidation.html': 1,
    'css/css-shadow/host-functional-descendant-invalidation.html': 1,
    'css/css-shadow/part/all-hosts.html': 2,
    'css/css-shadow/part/both-part-and-exportparts.html': 1,
    'css/css-shadow/part/chaining-invalid-selector.html': 2,
    'css/css-shadow/part/complex-matching.html': 1,
    'css/css-shadow/part/complex-non-matching.html': 1,
    'css/css-shadow/part/different-host.html': 1,
    'css/css-shadow/part/double-forward.html': 1,
    'css/css-shadow/part/exportparts-multiple.html': 1,
    'css/css-shadow/part/grouping-with-checked.html': 4,
    'css/css-shadow/part/grouping-with-disabled.html': 4,
    'css/css-shadow/part/host-part-001.html': 1,
    'css/css-shadow/part/host-part-002.html': 1,
    'css/css-shadow/part/host-part-003.html': 1,
    'css/css-shadow/part/host-part-nesting.html': 1,
    'css/css-shadow/part/host-stylesheet.html': 1,
    'css/css-shadow/part/inner-host.html': 2,
    'css/css-shadow/part/invalidation-change-exportparts-forward.html': 1,
    'css/css-shadow/part/invalidation-change-part-name-forward.html': 1,
    'css/css-shadow/part/invalidation-change-part-name-idl-domtokenlist.html': 1,
    'css/css-shadow/part/invalidation-change-part-name-idl-setter.html': 1,
    'css/css-shadow/part/invalidation-change-part-name.html': 1,
    'css/css-shadow/part/invalidation-complex-selector-forward.html': 1,
    'css/css-shadow/part/invalidation-complex-selector.html': 1,
    'css/css-shadow/part/multiple-parts.html': 3,
    'css/css-shadow/part/part-mutation-pseudo.html': 1,
    'css/css-shadow/part/part-name-idl.html': 4,
    'css/selectors/invalidation/attribute.html': 6,
    'css/selectors/i18n/lang-pseudo-class-disconnected.html': 1,
    'html/infrastructure/urls/base-url/matches-about-blank-base-url.window.html': 1,
    'preload/avoid-delaying-onload-link-modulepreload-exec.html': 1,
    'html/links/manifest/link-relationship/link-rel-manifest.html': 1,
    'html/semantics/document-metadata/the-base-element/base_about_blank.html': 1,
    'html/semantics/document-metadata/the-base-element/base_srcdoc.html': 1,
    'html/semantics/document-metadata/the-link-element/attr-link-fetchpriority.html': 2,
    'html/semantics/document-metadata/the-link-element/link-rel-attribute-tokenization.html': 1,
    'html/semantics/document-metadata/the-meta-element/http-equiv-and-name-2.html': 1,
    'html/semantics/document-metadata/the-meta-element/pragma-directives/http-equiv-enumerated-ascii-case-insensitive.html': 1,
    'html/semantics/document-metadata/the-meta-element/the-lang-attribute-012.html': 1,
    'html/semantics/document-metadata/the-title-element/title-multiple-elements.html': 1,
    'html/semantics/document-metadata/the-title-element/title.text-01.html': 1,
    'html/semantics/document-metadata/the-title-element/title.text-02.xhtml': 1,
    'html/semantics/document-metadata/the-title-element/title.text-03.html': 11,
    'html/semantics/document-metadata/the-title-element/title.text-04.xhtml': 11,
    'html/scripting/the-script-element/attr-script-fetchpriority.html': 2,
    'html/embedded-content/the-img-element/attr-img-fetchpriority.html': 2,
    'html/semantics/embedded-content/the-img-element/Image-constructor.html': 5,
    'html/semantics/embedded-content/the-img-element/img.complete.html': 19,
    'html/semantics/embedded-content/the-img-element/already-loaded-image-sync-width.html': 1,
    'html/semantics/embedded-content/the-img-element/update-src-complete.html': 1,
    'html/semantics/embedded-content/the-img-element/not-rendered-dimension-getter.html': 1,
    'html/semantics/embedded-content/the-img-element/non-rendered-attribute-dimensions.html': 1,
    'html/semantics/embedded-content/the-audio-element/audio_constructor.html': 11,
    'html/obsolete/requirements-for-implementations/the-marquee-element-0/marquee-scrollamount.html': 3,
    'html/obsolete/requirements-for-implementations/the-marquee-element-0/marquee-scrolldelay.html': 4,
    'html/obsolete/requirements-for-implementations/other-elements-attributes-and-apis/document-color-01.html': 6,
    'html/obsolete/requirements-for-implementations/other-elements-attributes-and-apis/document-color-02.html': 7,
    'html/obsolete/requirements-for-implementations/other-elements-attributes-and-apis/document-color-03.html': 7,
    'html/obsolete/requirements-for-implementations/other-elements-attributes-and-apis/document-color-04.html': 6,
    'html/rendering/non-replaced-elements/the-page/body-link-color.html': 3,
    'html/rendering/the-details-element/summary-slot-order.html': 1,
    'html/semantics/interactive-elements/contextmenu-historical.html': 11,
    'html/semantics/interactive-elements/the-details-element/auto-expand-details-element-fragment.html': 1,
    'html/semantics/interactive-elements/the-details-element/details.html': 5,
    'html/semantics/interactive-elements/the-details-element/details-name-exclusivity-fragment-insertion.html': 1,
    'html/semantics/interactive-elements/the-details-element/name-attribute.html': 18,
    'html/semantics/interactive-elements/the-details-element/toggleEvent.html': 11,
    'html/semantics/interactive-elements/the-summary-element/activation-behavior.html': 9,
    'html/semantics/interactive-elements/the-summary-element/anchor-with-inline-element.html': 5,
    'html/semantics/interactive-elements/the-summary-element/anchor-without-link.html': 2,
    'html/semantics/interactive-elements/the-summary-element/summary-untrusted-key-event.html': 2,
    'html/semantics/edits/the-del-element/del_effect.html': 1,
    'html/semantics/edits/the-ins-element/ins_effect.html': 1,
    'html/semantics/grouping-content/the-dd-element/grouping-dd.html': 1,
    'html/semantics/grouping-content/the-div-element/grouping-div.html': 1,
    'html/semantics/grouping-content/the-dl-element/grouping-dl.html': 1,
    'html/semantics/grouping-content/the-dt-element/grouping-dt.html': 1,
    'html/semantics/grouping-content/the-figcaption-element/grouping-figcaption.html': 1,
    'html/semantics/grouping-content/the-figure-element/grouping-figure.html': 1,
    'html/semantics/grouping-content/the-hr-element/grouping-hr.html': 1,
    'html/semantics/grouping-content/the-li-element/grouping-li.html': 10,
    'html/semantics/grouping-content/the-ol-element/grouping-ol.html': 25,
    'html/semantics/grouping-content/the-ol-element/ol.start-reflection-1.html': 1,
    'html/semantics/grouping-content/the-ol-element/ol.start-reflection-2.html': 1,
    'html/semantics/grouping-content/the-p-element/grouping-p.html': 1,
    'html/semantics/grouping-content/the-pre-element/grouping-pre.html': 1,
    'html/semantics/grouping-content/the-ul-element/grouping-ul.html': 1,
    'html/semantics/text-level-semantics/the-a-element/a-stringifier.html': 11,
    'html/semantics/text-level-semantics/the-a-element/a.text-getter-01.html': 6,
    'html/semantics/text-level-semantics/the-a-element/a.text-setter-01.html': 5,
    'html/semantics/text-level-semantics/the-ruby-element/rt-without-ruby-crash.html': 1,
    'html/semantics/text-level-semantics/the-time-element/001.html': 8,
    'html/dom/documents/dom-tree-accessors/document.anchors.html': 1,
    'html/dom/documents/dom-tree-accessors/document.links.html': 1,
    'html/dom/documents/dom-tree-accessors/document.embeds-document.plugins-01.html': 5,
    'html/dom/documents/dom-tree-accessors/document.forms.html': 6,
    'html/dom/documents/dom-tree-accessors/document.images.html': 11,
    'html/dom/documents/dom-tree-accessors/document.scripts.html': 1,
    'html/dom/documents/dom-tree-accessors/document.head-01.html': 1,
    'html/dom/documents/dom-tree-accessors/document.head-02.html': 1,
    'html/dom/documents/dom-tree-accessors/Document.body.html': 26,
    'html/dom/documents/dom-tree-accessors/nameditem-01.html': 7,
    'html/dom/documents/dom-tree-accessors/nameditem-02.html': 12,
    'html/dom/documents/dom-tree-accessors/nameditem-03.html': 1,
    'html/dom/documents/dom-tree-accessors/nameditem-04.html': 12,
    'html/dom/documents/dom-tree-accessors/nameditem-05.html': 12,
    'html/dom/documents/dom-tree-accessors/nameditem-06.html': 9,
    'html/dom/documents/dom-tree-accessors/nameditem-07.html': 11,
    'html/dom/documents/dom-tree-accessors/nameditem-08.html': 2,
    'html/dom/documents/dom-tree-accessors/nameditem-mixed-collection.html': 1,
    'html/dom/documents/dom-tree-accessors/nameditem-no-shadowing.tentative.html': 8,
    'html/dom/documents/dom-tree-accessors/document-interface-factories.html': 5,
    'html/syntax/parsing/the-end.html': 4,
    'html/dom/documents/dom-tree-accessors/document.title-01.html': 4,
    'html/dom/documents/dom-tree-accessors/document.title-03.html': 11,
    'html/dom/documents/dom-tree-accessors/document.title-05.html': 21,
    'html/dom/documents/dom-tree-accessors/document.title-06.html': 1,
    'html/dom/documents/dom-tree-accessors/document.title-07.html': 9,
    'html/dom/documents/dom-tree-accessors/document.title-08.html': 2,
    'html/dom/documents/dom-tree-accessors/document.title-09.html': 5,
    'html/dom/documents/dom-tree-accessors/document.title-not-in-html-svg.html': 2,
    'html/dom/documents/dom-tree-accessors/document.title-mutations.html': 13,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-case.html': 1,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-id.html': 1,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-interface.html': 1,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-liveness.html': 1,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-mutations.html': 3,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-namespace.html': 1,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-newelements.html': 27,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-null-undef.html': 2,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-param.html': 1,
    'html/dom/documents/dom-tree-accessors/document.getElementsByName/document.getElementsByName-same.html': 1,
    'html/webappapis/dynamic-markup-insertion/html-unsafe-methods/Document-parseHTMLUnsafe.html': 9,
    'html/webappapis/dynamic-markup-insertion/html-unsafe-methods/Document-parseHTMLUnsafe-encoding.html': 3,
    'html/webappapis/dynamic-markup-insertion/html-unsafe-methods/Document-parseHTMLUnsafe-style-attribute.html': 4,
    'html/webappapis/dynamic-markup-insertion/html-unsafe-methods/Document-parseHTMLUnsafe-url.html': 6,
    'html/webappapis/dynamic-markup-insertion/html-unsafe-methods/Document-parseHTMLUnsafe-url-base.html': 6,
    'domparsing/createContextualFragment.html': 35,
    'domparsing/DOMParser-parseFromString-html.html': 10,
    'domparsing/DOMParser-parseFromString-encoding.html': 4,
    'domparsing/DOMParser-parseFromString-stylesheets.html': 6,
    'domparsing/DOMParser-parseFromString-url.html': 45,
    'domparsing/DOMParser-parseFromString-url-base.html': 45,
    'domparsing/DOMParser-parseFromString-url-base-about.window.html': 2,
    'domparsing/DOMParser-parseFromString-url-pushstate.html': 45,
    'domparsing/DOMParser-parseFromString-url-base-pushstate.html': 45,
    'domparsing/DOMParser-parseFromString-xml.html': 20,
    'domparsing/DOMParser-parseFromString-xml-doctype.html': 3,
    'domparsing/DOMParser-parseFromString-xml-internal-subset.html': 1,
    'domparsing/DOMParser-parseFromString-xml-parsererror.html': 21,
    'domparsing/DOMParser-parseFromString-xml-unclosed.html': 60,
    'domparsing/DOMParser-xml-nodes.html': 11,
    'domparsing/domparser-spurious-attributes.html': 2,
    'domparsing/xmldomparser.html': 1,
    'domparsing/xml-parse-serialize-roundtrip.html': 2,
    'domparsing/html-fragment-code-units.html': 7,
    'domparsing/XMLSerializer-native-traversal.html': 17,
    'domparsing/xml-serialization.xhtml': 17,
    'domparsing/innerhtml-03.xhtml': 8,
    'domparsing/innerhtml-04.html': 1,
    'domparsing/innerhtml-06.html': 1,
    'domparsing/innerhtml-07.html': 5,
    'domparsing/innerhtml-li-autoclosing.html': 7,
    'domparsing/outerhtml-01.html': 1,
    'domparsing/outerhtml-02.html': 5,
    'domparsing/style_attribute_html.html': 4,
    'domparsing/insert-adjacent.html': 4,
    'domparsing/insert_adjacent_html.html': 31,
    'domparsing/insert_adjacent_html-xhtml.xhtml': 30,
    'domparsing/xml-fragment-context.html': 8,
    'css/cssom-view/scrolling-no-browsing-context.html': 1,
    'html/browsers/the-window-object/Document-defaultView.html': 6,
    'html/dom/documents/resource-metadata-management/document-readyState.html': 7,
    'html/infrastructure/urls/base-url/document-base-uri-synthetic-document.html': 2,
    'html/syntax/serializing-html-fragments/serializing-cdata-in-html-document.html': 1,
    'html/syntax/serializing-html-fragments/template.html': 2,
    'html/syntax/serializing-xml-fragments/outerHTML.html': 112,
    'html/syntax/parsing-html-fragments/innerHTML-setter-default-namespace.xhtml': 2,
    'html/syntax/parsing/empty-doctype-ids.html': 1,
    'html/syntax/parsing/html-integration-point.html': 5,
    'html/syntax/parsing/html_content_in_foreign_context.html': 1,
    'html/syntax/parsing/html5lib_url.html?file=tests11': 13,
    'html/syntax/parsing/newline-normalization-cr-then-lf.html': 6,
    'html/syntax/parsing/no-doctype-name.html': 1,
    'domxpath/booleans.html': 7,
    'domxpath/document.tentative.html': 1,
    'domxpath/elements-are-parents-of-their-attributes.html': 2,
    'domxpath/evaluator-constructor.html': 2,
    'domxpath/evaluator-cross-realm.tentative.html': 4,
    'domxpath/evaluator-different-document.tentative.html': 8,
    'domxpath/expression-cross-realm.tentative.html': 4,
    'domxpath/expression-different-document.tentative.html': 8,
    'domxpath/fn-concat.html': 1,
    'domxpath/fn-contains.html': 1,
    'domxpath/fn-id.html': 8,
    'domxpath/fn-lang.html': 7,
    'domxpath/fn-normalize-space.html': 2,
    'domxpath/fn-starts-with.html': 1,
    'domxpath/fn-substring-after.html': 1,
    'domxpath/fn-substring-before.html': 1,
    'domxpath/fn-substring.html': 1,
    'domxpath/fn-translate.html': 1,
    'domxpath/lexical-structure.html': 2,
    'domxpath/node-set-tree-order.html': 1,
    'domxpath/node-sets.html': 1,
    'domxpath/numbers.html': 5,
    'domxpath/predicates.html': 1,
    'domxpath/resolver-callback-interface-cross-realm.tentative.html': 5,
    'domxpath/resolver-callback-interface.html': 10,
    'domxpath/resolver-non-string-result.html': 6,
    'domxpath/result-iterateNext.html': 7,
    'domxpath/rv8-attribute-axis.window.html': 1,
    'domxpath/rv8-checkedness.window.html': 2,
    'domxpath/rv8-name-functions.window.html': 3,
    'domxpath/rv8-node-set-comparisons.window.html': 32,
    'domxpath/rv8-node-set-merge.window.html': 4,
    'domxpath/text-html-attributes.html': 15,
    'domxpath/text-html-elements.html': 11,
    'domxpath/xpath-shadow-dom.html': 2,
    'domxpath/xpathevaluatorbase-creatensresolver.html': 4,
    'html/semantics/scripting-1/the-template-element/additions-to-parsing-xhtml-documents/node-document.html': 5,
    'html/semantics/scripting-1/the-template-element/additions-to-parsing-xhtml-documents/template-child-nodes.html': 4,
    'html/semantics/scripting-1/the-template-element/additions-to-parsing-xhtml-documents/tag-name.xhtml': 1,
    'html/semantics/scripting-1/the-template-element/reflect-html-for.tentative.html': 364,
    SCRIPT_ELEMENT + 'execution-timing/106-defer-import.html': 1,
    SCRIPT_ELEMENT + 'execution-timing/106-defer-noimport.html': 1,
    **{f'{SCRIPT_ELEMENT}execution-timing/{i}.html': 1 for i in range(131, 147)},
    SCRIPT_ELEMENT + 'execution-timing/146-href.html': 1,
    'html/syntax/parsing/unclosed-svg-script.html': 5,
    'html/semantics/forms/the-label-element/clicking-noninteractive-labelable-content.html': 9,
    'html/semantics/forms/the-label-element/label-attributes.sub.html': 20,
    'html/semantics/forms/the-label-element/labelable-elements.html': 26,
    'html/semantics/forms/the-label-element/control-tree-order.html': 6,
    'html/semantics/forms/the-option-element/option-element-constructor.html': 11,
    'html/semantics/forms/the-option-element/option-form.html': 1,
    'html/semantics/forms/the-option-element/option-index.html': 4,
    'html/semantics/forms/the-option-element/option-label.html': 12,
    'html/semantics/forms/the-option-element/option-selected.html': 3,
    'html/semantics/forms/the-option-element/option-text-backslash.html': 1,
    'html/semantics/forms/the-option-element/option-text-label.html': 2,
    'html/semantics/forms/the-option-element/option-text-recurse.html': 11,
    'html/semantics/forms/the-option-element/option-text-setter.html': 1,
    'html/semantics/forms/the-option-element/option-text-spaces.html': 50,
    'html/semantics/forms/the-option-element/option-value.html': 12,
    'html/semantics/forms/the-option-element/rv8-text-utf16.html': 8,
    'html/semantics/scripting-1/the-script-element/module/imports.html': 5,
    'html/semantics/scripting-1/the-script-element/module/duplicated-imports-1.html': 1,
    'html/semantics/scripting-1/the-script-element/module/compilation-error-1.html': 1,
    'html/semantics/scripting-1/the-script-element/module/import-subgraph-404.html': 1,
    'html/webappapis/scripting/events/compile-event-handler-lexical-scopes-form-owner.html': 4,
    'html/webappapis/scripting/events/event-handler-all-global-events.html': 375,
    'html/webappapis/scripting/events/event-handler-attributes-body-window.html': 140,
    'html/webappapis/scripting/events/event-handler-attributes-frameset-window.html': 140,
    'html/webappapis/scripting/events/event-handler-attributes-window.html': 118,
    'html/webappapis/scripting/events/event-handler-attributes-windowless-body.html': 236,
    'html/webappapis/scripting/events/event-handler-handleEvent-ignored.html': 2,
    'html/webappapis/scripting/events/event-handler-idl-attribute-realm.window.html': 2,
    'html/webappapis/scripting/events/event-handler-processing-algorithm.html': 7,
    'html/webappapis/scripting/events/event-handler-removal.window.html': 5,
    'html/webappapis/scripting/events/event-handler-sourcetext.html': 5,
    'html/webappapis/scripting/events/event-handler-spec-example.window.html': 9,
    'html/webappapis/scripting/events/onerroreventhandler.html': 3,
    'html/webappapis/scripting/events/compile-event-handler-symbol-unscopables.html': 3,
    'html/webappapis/scripting/events/invalid-uncompiled-raw-handler-compiled-late.window.html': 1,
    'html/webappapis/scripting/events/invalid-uncompiled-raw-handler-compiled-once.window.html': 1,
    'html/webappapis/scripting/events/invalid-uncompiled-raw-handler-keeps-position.window.html': 1,
    'html/browsers/the-window-object/window-prototype-chain.html': 5,
    'scroll-animations/scroll-timelines/cancel-animation.html': 10,
    'scroll-animations/scroll-timelines/constructor-no-document.html': 1,
    'scroll-animations/scroll-timelines/constructor.html': 10,
    'scroll-animations/scroll-timelines/current-time-nan.html': 4,
    'scroll-animations/scroll-timelines/current-time-root-scroller.html': 1,
    'scroll-animations/scroll-timelines/duration.html': 1,
    'scroll-animations/scroll-timelines/effect-updateTiming.html': 67,
    'scroll-animations/scroll-timelines/finish-animation.html': 21,
    'scroll-animations/scroll-timelines/idlharness.window.html': 29,
    'scroll-animations/scroll-timelines/intrinsic-iteration-duration.tentative.html': 6,
    'scroll-animations/scroll-timelines/null-scroll-source-crash.html': 1,
    'scroll-animations/scroll-timelines/pause-animation.html': 7,
    'scroll-animations/scroll-timelines/play-animation.html': 16,
    'scroll-animations/scroll-timelines/progress-at-end-of-multiple-iterations.html': 2,
    'scroll-animations/scroll-timelines/reverse-animation.html': 11,
    'scroll-animations/scroll-timelines/scroll-animation-effect-fill-modes.tentative.html': 26,
    'scroll-animations/scroll-timelines/scroll-animation-effect-phases.tentative.html': 30,
    'scroll-animations/scroll-timelines/scroll-animation-inactive-timeline.html': 4,
    'scroll-animations/scroll-timelines/scroll-animation.html': 4,
    'scroll-animations/scroll-timelines/scroll-timeline-invalidation.html': 3,
    'scroll-animations/scroll-timelines/scroll-timeline-range-with-zoom.html': 1,
    'scroll-animations/scroll-timelines/scroll-timeline-snapshotting.html': 1,
    'scroll-animations/scroll-timelines/setting-current-time.html': 11,
    'scroll-animations/scroll-timelines/setting-effect.html': 1,
    'scroll-animations/scroll-timelines/setting-playback-rate.html': 14,
    'scroll-animations/scroll-timelines/setting-start-time.html': 14,
    'scroll-animations/scroll-timelines/source-quirks-mode.html': 1,
    'scroll-animations/scroll-timelines/update-playback-rate.html': 9,
    'scroll-animations/scroll-timelines/updating-the-finished-state.html': 25,
    'scroll-animations/view-timelines/animation-events.html': 1,
    'scroll-animations/view-timelines/block-view-timeline-current-time.tentative.html': 3,
    'scroll-animations/view-timelines/block-view-timeline-nested-subject.tentative.html': 1,
    'scroll-animations/view-timelines/duration.html': 1,
    'scroll-animations/view-timelines/get-keyframes-with-timeline-offset.html': 6,
    'scroll-animations/view-timelines/inline-view-timeline-current-time.tentative.html': 4,
    'scroll-animations/view-timelines/timeline-offset-in-keyframe.html': 5,
    'scroll-animations/view-timelines/unattached-subject-inset.html': 1,
    'scroll-animations/view-timelines/view-timeline-get-current-time-range-name.tentative.html': 1,
    'scroll-animations/view-timelines/view-timeline-get-set-range.html': 1,
    'scroll-animations/view-timelines/view-timeline-missing-subject.html': 1,
    'scroll-animations/view-timelines/view-timeline-on-display-none-element.html': 1,
    'scroll-animations/view-timelines/view-timeline-range-large-subject.html': 1,
    'scroll-animations/view-timelines/view-timeline-range.html': 5,
    'scroll-animations/view-timelines/view-timeline-root-source.html': 1,
    'scroll-animations/view-timelines/view-timeline-snapport.html': 1,
    'scroll-animations/view-timelines/view-timeline-source.tentative.html': 3,
    'scroll-animations/view-timelines/view-timeline-sticky-block.html': 1,
    'scroll-animations/view-timelines/view-timeline-sticky-inline.html': 1,
    'scroll-animations/view-timelines/view-timeline-subject-size-changes.html': 1,
    'web-animations/interfaces/Animation/cancel.html': 4,
    'web-animations/interfaces/Animation/commitStyles.html': 32,
    'web-animations/interfaces/Animation/rv8-border-currentcolor.html': 2,
    'web-animations/interfaces/Animation/constructor-properties.html': 4,
    'web-animations/interfaces/Animation/constructor.html': 9,
    'web-animations/interfaces/Animation/effect.html': 2,
    'web-animations/interfaces/Animation/finished.html': 22,
    'web-animations/interfaces/Animation/id.html': 2,
    'web-animations/interfaces/Animation/oncancel.html': 1,
    'web-animations/interfaces/Animation/onfinish.html': 7,
    'web-animations/interfaces/Animation/onremove.html': 2,
    'web-animations/interfaces/Animation/overallProgress.html': 6,
    'web-animations/interfaces/Animation/pause.html': 5,
    'web-animations/interfaces/Animation/pending.html': 4,
    'web-animations/interfaces/Animation/persist.html': 2,
    'web-animations/interfaces/Animation/play.html': 1,
    'web-animations/interfaces/Animation/ready.html': 4,
    'web-animations/interfaces/Animation/startTime.html': 6,
    'web-animations/interfaces/AnimationEffect/getComputedTiming.html': 36,
    'web-animations/interfaces/AnimationEffect/updateTiming.html': 68,
    'web-animations/interfaces/AnimationPlaybackEvent/constructor-properties.html': 5,
    'web-animations/interfaces/AnimationPlaybackEvent/constructor.html': 2,
    'web-animations/interfaces/Document/timeline.html': 1,
    'web-animations/interfaces/DocumentOrShadowRoot/getAnimations.html': 11,
    'web-animations/interfaces/DocumentTimeline/constructor.html': 4,
    'web-animations/interfaces/DocumentTimeline/duration.tentative.html': 1,
    'web-animations/interfaces/KeyframeEffect/composite.html': 4,
    'web-animations/interfaces/KeyframeEffect/constructor.html': 175,
    'web-animations/interfaces/KeyframeEffect/copy-constructor.html': 5,
    'web-animations/interfaces/KeyframeEffect/getKeyframes.html': 1,
    'web-animations/interfaces/KeyframeEffect/iterationComposite.html': 1,
    'web-animations/interfaces/KeyframeEffect/processing-a-keyframes-argument-001.html': 73,
    'web-animations/interfaces/KeyframeEffect/processing-a-keyframes-argument-002.html': 7,
    'web-animations/interfaces/KeyframeEffect/rv8-composite-sequence.html': 4,
    'web-animations/interfaces/KeyframeEffect/rv8-percentage-offsets.html': 4,
    'web-animations/interfaces/KeyframeEffect/setKeyframes.html': 80,
    'web-animations/interfaces/KeyframeEffect/target.html': 24,
    'web-animations/timing-model/animation-effects/active-time.html': 14,
    'web-animations/timing-model/animation-effects/current-iteration.html': 51,
    'web-animations/timing-model/animation-effects/local-time.html': 2,
    'web-animations/timing-model/animation-effects/phases-and-states.html': 11,
    'web-animations/timing-model/animation-effects/simple-iteration-progress.html': 49,
    'web-animations/timing-model/animations/canceling-an-animation.html': 8,
    'web-animations/timing-model/animations/finishing-an-animation.html': 21,
    'web-animations/timing-model/animations/invalidating-animation-before-start-time-synced.html': 1,
    'web-animations/timing-model/animations/pausing-an-animation.html': 6,
    'web-animations/timing-model/animations/play-states.html': 16,
    'web-animations/timing-model/animations/playing-an-animation.html': 12,
    'web-animations/timing-model/animations/reversing-an-animation.html': 18,
    'web-animations/timing-model/animations/rv8-pending-rate.html': 2,
    'web-animations/timing-model/animations/rv8-zero-start.html': 1,
    'web-animations/timing-model/animations/seamlessly-updating-the-playback-rate-of-an-animation.html': 10,
    'web-animations/timing-model/animations/setting-the-current-time-of-an-animation.html': 10,
    'web-animations/timing-model/animations/setting-the-playback-rate-of-an-animation.html': 8,
    'web-animations/timing-model/animations/setting-the-start-time-of-an-animation.html': 13,
    'web-animations/timing-model/animations/setting-the-target-effect-of-an-animation.html': 7,
    'web-animations/timing-model/animations/setting-the-timeline-of-an-animation.html': 16,
    'web-animations/timing-model/animations/start-time-compat.html': 1,
    'web-animations/timing-model/animations/the-current-time-of-an-animation.html': 5,
    'web-animations/timing-model/animations/updating-the-finished-state.html': 27,
    'web-animations/timing-model/time-transformations/transformed-progress.html': 33,
    'web-animations/timing-model/timelines/document-timelines.html': 2,
    'web-animations/animation-model/animation-types/discrete.html': 5,
    'web-animations/animation-model/animation-types/display.tentative.html': 1,
    'web-animations/animation-model/animation-types/visibility.html': 2,
    'web-animations/animation-model/combining-effects/applying-interpolated-transform.html': 1,
    'web-animations/animation-model/combining-effects/clamping-001.html': 12,
    'web-animations/animation-model/combining-effects/effect-composition.html': 17,
    'web-animations/animation-model/keyframe-effects/background-shorthand.html': 1,
    'web-animations/animation-model/keyframe-effects/computed-keyframes-shorthands.html': 1,
    'web-animations/animation-model/keyframe-effects/effect-value-context.html': 5,
    'web-animations/animation-model/keyframe-effects/effect-value-context-filling.html': 14,
    'web-animations/animation-model/keyframe-effects/effect-value-overlapping-keyframes.html': 2,
    'web-animations/animation-model/keyframe-effects/effect-value-replaced-animations.html': 5,
    'web-animations/animation-model/keyframe-effects/keyframe-exceptions.html': 3,
    'web-animations/animation-model/rv8/accumulation.html': 2,
    'web-animations/animation-model/rv8/clip-path.html': 1,
    'web-animations/animation-model/rv8/commit.html': 2,
    'web-animations/animation-model/rv8/direction.html': 1,
    'web-animations/animation-model/rv8/document-ranges.html': 3,
    'web-animations/animation-model/rv8/typed-ranges.html': 8,
    'web-animations/animation-model/rv8/geometry.html': 2,
    'web-animations/animation-model/rv8/inherited-direction.html': 2,
    'web-animations/animation-model/rv8/lists.html': 2,
    'web-animations/animation-model/rv8/logical-track.html': 1,
    'web-animations/animation-model/rv8/opacity.html': 2,
    'web-animations/animation-model/rv8/relative-transforms.html': 2,
    'web-animations/animation-model/rv8/replacement.html': 2,
    'web-animations/animation-model/rv8/render.html': 4,
    'web-animations/animation-model/rv8/shadows.html': 1,
    'web-animations/animation-model/rv8/sparse.html': 1,
    'web-animations/animation-model/rv8/steps.html': 2,
    'web-animations/animation-model/rv8/underlying-style.html': 7,
    'web-animations/animation-model/rv8/variables.html': 2,
    'web-animations/animation-model/rv8/late-events.html': 2,
    'web-animations/animation-model/rv8/pseudo-cascade.html': 8,
    'web-animations/responsive/assorted-lengths.html': 10,
    'web-animations/responsive/background-position-responsive.html': 2,
    'web-animations/responsive/backgroundPosition.html': 1,
    'web-animations/responsive/backgroundSize.html': 1,
    'web-animations/responsive/borderImageWidth.html': 1,
    'web-animations/responsive/borderRadius.html': 2,
    'web-animations/responsive/minHeight.html': 2,
    'web-animations/responsive/to-style-change.html': 3,
    'webidl/ecmascript-binding/setter-argument.html': 17,
    **DOM_EXCEPTION_WORKERS,
    **{f'webidl/ecmascript-binding/es-exceptions/DOMException-{name}.any.html': n
       for name, n in DOM_EXCEPTION_TESTS.items()},
    'webidl/ecmascript-binding/es-exceptions/DOMException-stack-accessor.any.html': 9,
    'webidl/ecmascript-binding/es-exceptions/rv8-domexception-name.any.html': 1,
    'webidl/ecmascript-binding/es-exceptions/exceptions.html': 12,
    'webidl/ecmascript-binding/interface-object-set-receiver.html': 2,
    'webidl/ecmascript-binding/interface-prototype-constructor-set-receiver.html': 2,
    'webidl/ecmascript-binding/interface-prototype-object.html': 1,
    'webidl/ecmascript-binding/no-regexp-special-casing.any.html': 4,
    'webidl/ecmascript-binding/legacy-factor-function-subclass.window.html': 1,
    'webidl/ecmascript-binding/legacy-factory-function-builtin-properties.window.html': 1,
    'webidl/ecmascript-binding/class-string-named-properties-object.window.html': 2,
    'webidl/ecmascript-binding/sequence-conversion.html': 8,
    'webidl/ecmascript-binding/class-string-interface.any.html': 8,
    'css/cssom/CSS-namespace-object-class-string.html': 4,
    'console/console-namespace-object-class-string.any.html': 4,
    'console/idlharness.any.html': 28,
    'webidl/idlharness.any.html': 159,
    'hr-time/idlharness.any.html': 29,
    'hr-time/performance-tojson.html': 1,
    'performance-timeline/performanceentry-tojson.any.html': 1,
    'user-timing/idlharness.any.html': 36,
    'user-timing/mark-entry-constructor.any.html': 6,
    'user-timing/mark-measure-return-objects.any.html': 5,
    'user-timing/mark-l3.any.html': 1,
    'user-timing/measure-l3.any.html': 3,
    'user-timing/measure-with-dict.any.html': 2,
    'user-timing/user-timing-tojson.html': 2,
    'webidl/ecmascript-binding/namespace-prototypes.html': 4,
    'webidl/ecmascript-binding/attributes-accessors-unique-function-objects.html': 1,
    'webidl/ecmascript-binding/constructors.html': 15,
    'webidl/ecmascript-binding/default-toJSON-cross-realm.html': 2,
    'webidl/ecmascript-binding/global-object-implicit-this-value.any.html': 9,
    'webidl/ecmascript-binding/global-object-implicit-this-value-cross-realm.html': 6,
    'webidl/ecmascript-binding/has-instance.html': 3,
    'webidl/ecmascript-binding/invalid-this-value-cross-realm.html': 3,
    'webidl/ecmascript-binding/window-named-properties-object.html': 13,
    'webidl/ecmascript-binding/global-immutable-prototype.any.html': 2,
    'webidl/ecmascript-binding/replaceable-setter-throws-if-defineownproperty-fails.html': 8,
    'webidl/ecmascript-binding/builtin-function-properties.any.html': 3,
    'webidl/ecmascript-binding/class-string-iterator-prototype-object.any.html': 5,
    'webidl/ecmascript-binding/default-iterator-object.html': 3,
    'webidl/ecmascript-binding/rv8-foreach-identity.html': 3,
    'webidl/ecmascript-binding/rv8-live-iterator.html': 9,
    'webidl/ecmascript-binding/rv8-native-primitives.html': 11,
    'webidl/ecmascript-binding/rv8-string-arguments.html': 9,
    'webidl/ecmascript-binding/rv8-variadic.html': 4,
    'webidl/ecmascript-binding/rv8-nodelist-intrinsics.html': 2,
    'webidl/ecmascript-binding/interface-object.html': 4,
    'webidl/ecmascript-binding/iterator-invalidation-foreach.html': 3,
    'webidl/ecmascript-binding/iterator-prototype-object.html': 4,
    'webidl/ecmascript-binding/allow-resizable.html': 2,
    'webidl/ecmascript-binding/legacy-callback-interface-object.html': 8,
    'webmessaging/Channel_postMessage_ports_readonly_array.any.html': 1,
    'webmessaging/MessagePort_onmessage_start.any.html': 1,
    'webmessaging/rv8-detached-onmessage.any.html': 4,
    'webmessaging/rv8-detached-onmessage.any.worker.html': 4,
    **FORM_DATA_WORKERS,
    **{f'xhr/formdata/{name}.any.html': n for name, n in FORM_DATA_TESTS.items()},
    'xhr/formdata/append-formelement.html': 8,
    'xhr/formdata/constructor-formelement.html': 1,
    'xhr/formdata/constructor-submitter.html': 9,
    'xhr/formdata/constructor-submitter-coordinate.html': 1,
    'xhr/formdata/delete-formelement.html': 4,
    'xhr/formdata/get-formelement.html': 6,
    'xhr/formdata/has-formelement.html': 3,
    'xhr/formdata/set-formelement.html': 8,
    'xhr/getallresponseheaders-cookies.htm': 1,
    'xhr/getallresponseheaders-status.htm': 1,
    'xhr/getresponseheader-case-insensitive.htm': 1,
    'xhr/getresponseheader-cookies-and-more.htm': 1,
    'xhr/getresponseheader-server-date.htm': 1,
    'xhr/getresponseheader-special-characters.htm': 1,
    'xhr/getresponseheader-unsent-opened-state.htm': 1,
    'xhr/json.any.html': 2,
    'xhr/response-body-errors.any.html': 2,
    'xhr/response-invalid-responsetype.htm': 5,
    'xhr/responseText-status.html': 1,
    'xhr/responsexml-document-properties.htm': 24,
    'xhr/responsexml-get-twice.htm': 4,
    'xhr/responsexml-invalid-type.html': 1,
    'xhr/responsexml-non-document-types.htm': 5,
    'xhr/setrequestheader-before-open.htm': 1,
    'xhr/setrequestheader-bogus-name.htm': 71,
    'xhr/setrequestheader-bogus-value.htm': 5,
    'xhr/send-entity-body-get-head.htm': 2,
    'xhr/send-entity-body-get-head-async.htm': 2,
    'xhr/send-response-event-order.htm': 1,
    'xhr/send-response-upload-event-loadstart.htm': 1,
    'xhr/send-response-upload-event-progress.htm': 1,
    'xhr/send-response-upload-event-loadend.htm': 1,
    'xhr/send-usp.any.html': 129,
    'xhr/abort-during-headers-received.window.html': 1,
    'xhr/abort-during-loading.window.html': 1,
    'xhr/abort-with-error.any.html': 1,
    'xhr/abort-upload-event-abort.any.html': 1,
    'xhr/abort-upload-event-loadend.any.html': 1,
    'xhr/abort-event-listeners.any.html': 1,
    'xhr/open-during-abort-event.htm': 1,
    'xhr/open-during-abort-processing.htm': 1,
    'xhr/rv8-reopen-response.window.html': 3,
    'xhr/rv8-request-header-bytes.window.html': 3,
    'xhr/rv8-upload-listeners.window.html': 6,
    'xhr/xmlhttprequest-network-error.htm': 1,
    'xhr/xmlhttprequest-network-error-sync.htm': 1,
}
SEARCH_PARAMS_MINIMUMS = {
    **SMOKE_SEARCH_PARAMS,
    'url/urlsearchparams-delete.any.html': 8,
    'url/urlsearchparams-sort-updates.any.html': 3,
}
REFLECTION_MINIMUMS = {
    **SMOKE_REFLECTION,
    'html/dom/reflection-metadata.html': 3110,
    'html/dom/reflection-sections.html': 5604,
    'html/semantics/forms/the-form-element/form-action-reflection.html': 3,
    'html/semantics/forms/the-form-element/form-action-reflection-with-base-url.html': 3,
    'html/semantics/scripting-1/the-script-element/nomodule-reflect.html': 10,
}
URL_MINIMUMS = {
    'url/a-element.html': 889,
    'url/a-element-origin.html': 402,
    'url/a-element-origin-xhtml.xhtml': 402,
    'url/historical.any.html': 8,
    'url/idlharness.any.html': 77,
    'url/IdnaTestV2-removed.any.html': 21,
    'url/javascript-urls.window.html': 6,
    'url/toascii.window.html': 784,
    'url/urlencoded-parser.any.html': 105,
    'html/semantics/links/links-created-by-a-and-area-elements/non-parsable-url-getter-setter.window.html': 38,
    'url/url-constructor.any.html?include=file': 137,
    'url/url-constructor.any.html?include=javascript': 13,
    'url/url-constructor.any.html?include=mailto': 14,
    'url/url-constructor.any.html?exclude=(file|javascript|mailto)': 732,
    'url/url-origin.any.html': 403,
    'url/url-setters.any.html?include=file': 22,
    'url/url-setters.any.html?include=javascript': 7,
    'url/url-setters.any.html?include=mailto': 7,
    'url/url-setters.any.html?exclude=(file|javascript|mailto)': 246,
    'url/url-setters-a-area.window.html?include=file': 43,
    'url/url-setters-a-area.window.html?include=javascript': 13,
    'url/url-setters-a-area.window.html?include=mailto': 13,
    'url/url-setters-a-area.window.html?exclude=(file|javascript|mailto)': 491,
    'url/url-setters-stripping.any.html': 260,
    'url/url-statics-parse.any.html': 8,
    'url/url-statics-canparse.any.html': 8,
    'url/url-tojson.any.html': 1,
}
IMAGE_DECODE_MINIMUMS = {
    f'html/semantics/embedded-content/the-img-element/{page}.html': count
    for page, count in (
        ('decode/image-decode', 15),
        ('decode/image-decode-path-changes', 8),
        ('decode/image-decode-svg.tentative', 13),
        ('decode/image-decode-picture', 8),
        ('decode/image-decode-with-quick-attach', 9),
        ('decode/image-decode-image-document', 1),
        ('decode/rv8-request-replacement', 5),
        ('historical-progress-event.window', 2),
        ('already-loaded-image-sync-width', 1),
        ('available-images-onload', 1),
        ('update-src-complete', 1),
        ('currentSrc-blob-cache', 1),
        ('update-the-image-data/current-request-microtask', 1),
        ('img-picture-ancestor', 4),
        ('environment-changes/picture-cached-resize', 1),
        ('source-relevant-mutations', 1),
        ('srcset/avoid-reload-on-resize', 1),
        ('srcset/srcset-media-dynamic', 1),
        ('srcset/srcset-w-reselect-on-resize', 1),
        ('srcset/select-an-image-source', 13),
        ('srcset/parse-a-srcset-attribute', 236),
        ('update-the-source-set', 89),
        ('image-loading-lazy-available', 1),
        ('image-loading-lazy-use-list-of-available-images', 1),
        ('current-pixel-density/basic', 14),
        ('current-pixel-density/error', 7),
        ('image-base-url', 1),
        ('natural-size-orientation', 3),
        ('update-media', 1),
        ('update-the-image-data/not-broken-while-load-task-scheduled', 2),
        ('data-url', 1),
        ('invalid-src', 2),
        ('nonexistent-image', 1),
        ('not-rendered-dimension-getter', 1),
        ('img-src-in-synthetic-document', 1),
        ('image-loading-lazy-empty-src', 1),
        ('update-the-image-data/fail-to-resolve', 4),
        ('null-image-source', 3),
        ('relevant-mutations', 113),
        ('adoption', 8),
        ('non-active-document', 3),
        ('srcset-natural-size-in-dynamic-iframe', 1),
    )
}
LAZY_IMAGE_MINIMUMS = {
    f'html/semantics/embedded-content/the-img-element/{page}.html': count
    for page, count in (
        ('image-loading-lazy-multiple-times', 1),
        ('image-loading-lazy-to-eager', 1),
        ('image-loading-lazy-different-crossorigin', 1),
        ('image-loading-lazy-srcset', 1),
        ('image-loading-lazy-base-url', 1),
        ('not-rendered-image-loading-lazy', 1),
        ('disconnected-image-loading-lazy', 3),
        ('relevant-mutations-lazy', 8),
        ('update-the-image-data/lazy-out-of-band-load', 4),
        ('update-the-image-data/src-then-lazy-load', 8),
        ('empty-src-no-current-request', 2),
    )
}
SPECULATIVE_MINIMUMS = {
    f'{SPECULATIVE}generated/page-load/{case}.tentative.html': 1
    for case in (
        'img-src', 'img-srcset', 'img-src-loading-lazy', 'img-src-crossorigin',
        'img-src-referrerpolicy-no-referrer', 'img-data-src',
        'picture-source-br-img', 'picture-source-no-img',
        'picture-source-nomatch-media', 'picture-source-unsupported-type',
        'template-img-src', 'template-link-stylesheet', 'template-script-src',
        'template-shadowrootmode-img-src', 'template-shadowrootmode-link-stylesheet',
        'template-shadowrootmode-script-src',
    )
}
# Static testharness pages only; childnodes-messagechannel-crash.html has no reporter.
COLLECTION_MINIMUMS = {
    'dom/collections/HTMLCollection-as-prototype.html': 2,
    'dom/collections/HTMLCollection-attribute-invalidation.window.html': 7,
    'dom/collections/HTMLCollection-delete.html': 4,
    'dom/collections/HTMLCollection-empty-name.html': 7,
    'dom/collections/HTMLCollection-iterator.html': 6,
    'dom/collections/HTMLCollection-live-mutations.window.html': 5,
    'dom/collections/HTMLCollection-own-props.html': 8,
    'dom/collections/HTMLCollection-supported-property-indices.html': 7,
    'dom/collections/HTMLCollection-supported-property-names.html': 6,
    'dom/collections/domstringmap-supported-property-names.html': 5,
    'dom/collections/namednodemap-supported-property-names.html': 3,
    'dom/lists/DOMTokenList-Iterable.html': 6,
    'dom/lists/DOMTokenList-coverage-for-attributes.html': 175,
    'dom/lists/DOMTokenList-iteration.html': SMOKE_MINIMUMS['dom/lists/DOMTokenList-iteration.html'],
    'dom/lists/DOMTokenList-live-reflection.window.html': 3,
    'dom/lists/DOMTokenList-stringifier.html': 1,
    'dom/lists/DOMTokenList-value.html': 1,
    'dom/lists/rv8-token-list-units.html': 195,
    'dom/lists/toggle-token-lists.window.html': 13,
    'dom/nodes/Document-getElementsByClassName.html': 1,
    'dom/nodes/Element-getElementsByClassName.html': 3,
    'dom/nodes/getElementsByClassName-01.htm': 1,
    'dom/nodes/getElementsByClassName-02.htm': 1,
    'dom/nodes/getElementsByClassName-03.htm': 1,
    'dom/nodes/getElementsByClassName-04.htm': 1,
    'dom/nodes/getElementsByClassName-05.htm': 1,
    'dom/nodes/getElementsByClassName-06.htm': 1,
    'dom/nodes/getElementsByClassName-13.htm': 1,
    'dom/nodes/getElementsByClassName-24.htm': 1,
    'dom/nodes/getElementsByClassName-26.htm': 1,
    'dom/nodes/getElementsByClassName-27.htm': 1,
    'dom/nodes/getElementsByClassName-28.htm': 1,
    'dom/nodes/getElementsByClassName-31.htm': 1,
    'dom/nodes/getElementsByClassName-32.html': 4,
    'dom/nodes/Node-childNodes-cache.html': 1,
    'dom/nodes/Node-childNodes-cache-2.html': 1,
    'dom/nodes/NodeList-Iterable.html': 8,
    'dom/nodes/NodeList-live-mutations.window.html': 4,
    'dom/nodes/SameObject-collections.window.html': 7,
    'dom/nodes/rv8-child-nodes.window.html': 3,
    'dom/nodes/rv8-fieldset-upgrade.window.html': 1,
    'dom/nodes/rv8-getElementById-order.window.html': 2,
    'dom/nodes/rv8-getElementsByName-utf16.window.html': 4,
    'dom/historical-mutation-events.html': 10,
    'html/dom/documents/dom-tree-accessors/Document.getElementsByClassName-null-undef.html': 1,
    'html/dom/documents/dom-tree-accessors/Element.getElementsByClassName-null-undef.html': 1,
    'html/infrastructure/common-dom-interfaces/collections/htmloptionscollection.html': 24,
    'html/semantics/tabular-data/the-table-element/caption-methods.html': 18,
    'html/semantics/tabular-data/the-table-element/delete-caption.html': 6,
    'html/syntax/parsing/Document.getElementsByTagName-foreign-01.html': 37,
    'html/syntax/parsing/Document.getElementsByTagName-foreign-02.html': 2,
    'html/syntax/parsing/Element.getElementsByTagName-foreign-01.html': 2,
    'html/syntax/parsing/Element.getElementsByTagName-foreign-02.html': 2,
    'html/syntax/parsing/math-parse01.html': 9,
    'html/syntax/parsing/math-parse03.html': 19,
    'shadow-dom/leaktests/get-elements.html': 5,
    'shadow-dom/leaktests/html-collection.html': 9,
    'html/dom/historical.html': 13,
    'html/obsolete/requirements-for-implementations/other-elements-attributes-and-apis/document-applets.html': 1,
    'html/dom/elements/global-attributes/custom-attrs.html': 1,
    'svg/styling/css-selectors-case-sensitivity.html': 8,
    'mathml/relations/html5-tree/class-2.html': 1,
    'html/dom/elements/global-attributes/classlist-nonstring.html': 7,
    'html/dom/render-blocking/blocking-idl-attr.html': 6,
    'html/semantics/links/following-hyperlinks/activation-behavior.window.html': 4,
    'html/semantics/rellist-feature-detection.html': 4,
    'html/semantics/document-metadata/the-link-element/link-rellist.html': 1,
    'html/dom/elements/global-attributes/dataset.html': 8,
    'html/dom/elements/global-attributes/dataset-binding.window.html': 4,
    'html/dom/elements/global-attributes/dataset-delete.html': 9,
    'html/dom/elements/global-attributes/dataset-enumeration.html': 2,
    'html/dom/elements/global-attributes/dataset-get.html': 10,
    'html/dom/elements/global-attributes/dataset-hyphen-neighbors.html': 7,
    'html/dom/elements/global-attributes/dataset-prototype.html': 2,
    'html/dom/elements/global-attributes/dataset-set.html': 11,
    'html/infrastructure/common-dom-interfaces/collections/htmlallcollection.html': 41,
    'html/infrastructure/common-dom-interfaces/collections/htmlallcollection-names.window.html': 3,
    'html/infrastructure/common-dom-interfaces/collections/domstringlist.html': 4,
    'html/infrastructure/common-dom-interfaces/collections/historical.html': 3,
    'html/semantics/forms/the-optgroup-element/optgroup-removal.window.html': 1,
    'html/semantics/forms/the-select-element/inserted-or-removed.html': 5,
    'html/semantics/forms/the-select-element/option-selectedness-script-mutation.html': 5,
    'html/semantics/forms/the-select-element/select-add-optgroup.html': 1,
    'html/semantics/forms/the-select-element/select-add.html': 2,
    'html/semantics/forms/the-select-element/select-ask-for-reset.html': 3,
    'html/semantics/forms/the-select-element/select-multiple.html': 3,
    'html/semantics/forms/the-select-element/select-remove.html': 4,
    'html/semantics/forms/the-select-element/select-value.html': 4,
    'html/semantics/forms/the-select-element/select-selectedOptions-nesting.window.html': 11,
    'html/semantics/forms/the-select-element/common-HTMLOptionsCollection-add.html': 3,
    'html/semantics/forms/the-select-element/common-HTMLOptionsCollection-namedItem.html': 6,
    'html/semantics/forms/the-select-element/common-HTMLOptionsCollection.html': 8,
    'html/semantics/forms/the-select-element/customizable-select/option-list.html': 1,
    'html/semantics/forms/the-select-element/customizable-select/option-list-wrapped-optgroup.html': 2,
    'html/semantics/forms/the-select-element/customizable-select/option-form-ancestor-select.html': 2,
    'html/semantics/forms/the-select-element/customizable-select/option-disabled-invalid-nesting.html': 1,
    'html/semantics/forms/the-select-element/customizable-select/option-disabled-optgroup-wrapper.html': 3,
    'html/semantics/forms/the-select-element/customizable-select/option-tree-mutations.html': 8,
    'html/semantics/forms/the-select-element/select-named-getter.html': 4,
    'html/semantics/forms/the-select-element/rv8/selected-options.html': 2,
    'html/semantics/forms/the-select-element/select-selectedOptions.html': 8,
    'html/semantics/forms/the-select-element/selected-index.html': 13,
    'webidl/ecmascript-binding/legacy-platform-object/DefineOwnProperty.html': 4,
    'webidl/ecmascript-binding/legacy-platform-object/GetOwnProperty.html': 3,
    'webidl/ecmascript-binding/legacy-platform-object/OwnPropertyKeys.html': 5,
    'webidl/ecmascript-binding/legacy-platform-object/Set.html': 11,
    'webidl/ecmascript-binding/legacy-platform-object/rv8-collection-dedup.window.html': 1,
    'webidl/ecmascript-binding/legacy-platform-object/rv8-collection-ownkeys.window.html': 3,
    'webidl/ecmascript-binding/legacy-platform-object/rv8-collection-prototype.window.html': 6,
    'webidl/ecmascript-binding/legacy-platform-object/rv8-define-own-property.window.html': 4,
    'html/obsolete/requirements-for-implementations/other-elements-attributes-and-apis/document-all.html': 2,
    'svg/linking/scripted/a.hreflang-getter-01.svg': 2,
    'svg/linking/scripted/a.hreflang-setter-01.svg': 1,
    'svg/linking/scripted/a.rel-getter-01.svg': 2,
    'svg/linking/scripted/a.rel-noreferrer-policy.html': 1,
    'svg/linking/scripted/a.rel-setter-01.svg': 2,
    'svg/linking/scripted/a.type-getter-01.svg': 2,
    'svg/linking/scripted/a.type-getter-02.svg': 2,
    'svg/linking/scripted/a.type-setter-01.svg': 1,
    'svg/linking/scripted/href-script-element.html': 3,
    'svg/linking/scripted/href-script-element-markup.html': 1,
    'svg/linking/scripted/rellist-feature-detection.svg': 1,
    'svg/linking/scripted/xlink-href-compat.html': 12,
    'svg/scripted/script-invalid-script-type.html': 1,
    'svg/scripted/script-runs-in-shadow-tree.html': 1,
    'svg/interact/script-common.html': 1,
    'svg/interact/script-content.svg': 1,
    'svg/interact/script-load-error-events.html': 5,
    'svg/interact/scripted/async-01.svg': 1,
    'svg/interact/scripted/async-02.html': 1,
    'svg/interact/scripted/async-03.html': 1,
    'svg/interact/scripted/async-04.html': 1,
    'svg/interact/scripted/defer-01.svg': 1,
    'svg/interact/scripted/defer-02.html': 1,
    'svg/interact/scripted/module-01.svg': 1,
    'svg/interact/scripted/module-02.html': 1,
    'svg/types/scripted/SVGElement.className-01.svg': 1,
    'trusted-types/trusted-types-svg-script-set-href.html': 18,
}
STORAGE_PROPERTY_MINIMUMS = {
    'webstorage/defineProperty.window.html': 12,
    'webstorage/set.window.html': 20,
    'webstorage/storage_builtins.window.html': 2,
    'webstorage/storage_indexing.window.html': 8,
    'webstorage/storage_enumerate.window.html': 4,
    'webstorage/storage_supported_property_names.window.html': 4,
    'webstorage/symbol-props.window.html': 14,
}
TYPED_INPUT_MINIMUMS = {
    'css/selectors/invalidation/user-valid-user-invalid.html': 1,
    **{f'editing/other/insertparagraph-in-child-of-{tag}.tentative.html?designMode={mode}&white-space={space}': 9
       for tag in ('html', 'head') for mode in ('off', 'on')
       for space in ('normal', 'pre', 'pre-line', 'pre-wrap')},
    **{f'editing/other/insertparagraph-in-inline-editing-host.tentative.html?white-space={space}&display={display}&method=shift-enter': 22
       for space in ('normal', 'pre', 'pre-line', 'pre-wrap')
       for display in ('inline', 'inline-block', 'block', 'list-item', 'table-cell')},
    **{f'editing/other/insertlinebreak-with-white-space-style.tentative.html?{space}': 138
       for space in ('pre', 'pre-wrap', 'pre-line', 'nowrap')},
    'editing/other/shift-enter-default.html': 5,
    'editing/run/insertlinebreak.html?1-1000': 1000,
    # Body scripts still split. Include both execCommand calls before each innerHTML check.
    'editing/run/insertparagraph.html?1007-1010': 4,
    'editing/run/insertparagraph.html?1023-1026': 4,
    'editing/other/printable-key-default.html': 8,
    'editing/other/delete-key-default.html': 10,
    'editing/other/restyle-textcontrol-during-beforeinput.html': 2,
    **{f'editing/other/inserttext-last-mutation.html?whiteSpace={mode}': 16
       for mode in ('normal', 'pre', 'pre-wrap', 'pre-line')},
    'html/interaction/focus/sequential-focus-navigation-starting-point.html': 13,
    **{f'html/interaction/focus/tab-table-caption.html?caption-side={side}': 6
       for side in ('top', 'bottom')},
    'html/semantics/disabled-elements/disabled-checkbox-click.html': 1,
    'html/semantics/disabled-elements/disabled-event-dispatch.tentative.html': 20,
    'html/semantics/disabled-elements/event-propagate-disabled.tentative.html': 256,
    'html/semantics/disabled-elements/fieldset-event-propagation.tentative.html': 4,
    'html/semantics/disabled-elements/rv8-disabled-click.html': 5,
    'html/semantics/forms/constraints/form-validation-validity-textarea-defaultValue.html': 5,
    'html/semantics/forms/form-submission-0/implicit-submission.optional.html': 3,
    'html/semantics/forms/form-submission-0/rv8-implicit-owner.html': 6,
    'html/semantics/forms/the-input-element/radio-double-activate-pseudo.html': 1,
    'html/semantics/forms/the-input-element/radio-focus-navigation-checked.html': 5,
    'html/semantics/forms/the-input-element/radio-focus-navigation-disabled.html': 1,
    'html/semantics/forms/the-input-element/radio-focus-navigation-group-first-focus.html': 1,
    'html/semantics/forms/the-input-element/radio-focus-navigation-group-focusable-focus.html': 2,
    'html/semantics/forms/the-input-element/radio-keyboard-navigation-order.html': 1,
    'html/semantics/forms/the-input-element/rv8-radio-tab.html': 14,
    'html/semantics/forms/the-input-element/rv8-radio-trees.html': 4,
    'html/semantics/forms/the-textarea-element/change-to-empty-value.html': 1,
    'html/semantics/forms/textfieldselection/readonly-keyboard.html': 6,
    'html/semantics/forms/textfieldselection/selection-readonly-keyboard.tentative.html': 5,
    'html/semantics/forms/textfieldselection/textarea-line-join.html': 2,
    'html/semantics/selectors/pseudo-classes/invalid-after-clone.html': 1,
    'inert/inert-node-is-uneditable.html': 3,
    'pointerevents/pointer_boundary_events_after_removing_last_over_element_through_innerhtml.html': 2,
    'pointerevents/pointerevent_pointer_boundary_events_after_reappending_last_over_target.html': 3,
    'pointerevents/pointerevent_pointer_boundary_events_after_removing_last_over_element.html': 2,
    'pointerevents/pointerevent_pointerenter_does_not_bubble.html': 1,
    'pointerevents/rv8-hover-replacement.html': 1,
    'selection/fire-selectionchange-event-on-textcontrol-element-on-pressing-backspace.html': 1,
    'selection/selection-focused-element-becomes-nonfocusable.html': 2,
    'uievents/keyboard/keyboardevent-composed.html': 3,
    **{f'html/semantics/forms/the-input-element/{name}.html': count for name, count in (
        ('change-to-empty-value', 1),
        ('input-disabled-fieldset-dynamic', 1),
        ('input-whitespace', 1), ('maxlength-number', 1), ('change-set-value', 2),
        ('type-change-in-keypress-listener', 1), ('defaultValue-clobbering', 2),
    )},
}
USER_VALIDITY_MINIMUMS = {
    'css/selectors/user-invalid.html': 8,
    'css/selectors/user-valid.html': 5,
    'css/selectors/valid-invalid-form-fieldset.html': 1,
    'css/selectors/invalidation/user-valid-user-invalid.html': 1,
    'css/selectors/user-valid-user-invalid-multifield-inputs.tentative.html': 3,
}
# Static scripted controls only; no file picker or testdriver actions.
INPUT_MINIMUMS = {
    **{f'html/semantics/forms/{page}.html': count for page, count in (
        ('form-control-infrastructure/form', 17),
        ('the-input-element/checkable-active-space-key-untrusted-event', 2),
        ('the-input-element/type-change-state', 380),
        ('the-input-element/input-type-change-value', 2),
        ('the-input-element/text', 18),
        ('the-input-element/password', 5),
        ('the-input-element/datetime-local-valueasdate', 1),
        ('the-input-element/input-valueasdate', 30),
        ('the-input-element/input-valueasdate-invalidstateerr', 1),
        ('the-input-element/input-valueasdate-stepping', 4),
        ('the-input-element/input-valueasdate-typeerror', 4),
        ('the-input-element/pattern_attribute', 4),
        ('the-input-element/pattern_attribute_v_flag', 3),
        ('constraints/input-number-validity-dynamic-value-no-change', 1),
        ('the-textarea-element/value-defaultValue-textContent', 12),
        ('the-input-element/valueMode', 40),
        ('the-input-element/reset', 6),
        ('resetting-a-form/reset-form-2', 1),
        ('the-input-element/selection', 42),
        ('the-input-element/selection-weekmonth', 6),
        ('textfieldselection/defaultSelection', 6),
        ('textfieldselection/input-code-units', 7),
        ('textfieldselection/textarea-code-units', 3),
        ('textfieldselection/selection-after-content-change', 18),
        ('textfieldselection/selection-default-value', 5),
        ('textfieldselection/selection-not-application-textarea', 1),
        ('textfieldselection/selection-start-end', 45),
        ('textfieldselection/selection-value-interactions', 14),
        ('textfieldselection/selection-start-end-extra', 11),
        ('textfieldselection/setSelectionRange', 1),
        ('textfieldselection/textfieldselection-setSelectionRange', 49),
        ('textfieldselection/textfieldselection-setRangeText', 88),
    )},
    **{f'editing/other/setting-value-of-textcontrol-immediately-after-hidden.html?editor={editor}&hide-target={target}': 7
       for editor in ('input', 'textarea') for target in ('editor', 'parent')},
    'html/semantics/forms/textfieldselection/selection-not-application.html?default': 183,
    'html/semantics/forms/textfieldselection/selection-not-application.html?week,month': 79,
    'html/semantics/forms/textfieldselection/textarea-selection-while-parsing.xhtml': 1,
    'selection/textcontrols/selectionchange.html': 60,
    **{f'html/semantics/forms/constraints/form-validation-validity-{name}.html': count
       for name, count in {
           'badInput': 11, 'customError': 8, 'patternMismatch': 85,
           'rangeOverflow-weekmonth': 19, 'rangeOverflow': 49,
           'rangeUnderflow-weekmonth': 19, 'rangeUnderflow': 47,
           'stepMismatch': 28, 'tooLong': 63, 'tooShort': 63, 'typeMismatch': 11,
           'valid-weekmonth': 8, 'valid': 35, 'valueMissing-weekmonth': 19,
           'valueMissing': 78,
       }.items()},
    'html/semantics/forms/the-input-element/files.html':
        SMOKE_MINIMUMS['html/semantics/forms/the-input-element/files.html'],
    'FileAPI/filelist-section/filelist.html':
        SMOKE_MINIMUMS['FileAPI/filelist-section/filelist.html'],
}
WINDOW_DIR = 'html/browsers/the-window-object'
WINDOW_NAME_MINIMUMS = {
    **{f'{WINDOW_DIR}/named-access-on-the-window-object/{name}.html': count
       for name, count in {
           'basics': 6, 'changing': 5, 'cross-global-npo': 1, 'doc-no-window': 1,
           'existing-prop': 4, 'multi-match': 1, 'name-attribute-elements': 3,
           'named-objects': 6, 'nested-context': 2, 'prototype': 4, 'removing': 2,
           'strict-mode-redefine-readonly-property': 1, 'window-named-properties': 7,
           'window-null-names': 1,
       }.items()},
    f'{WINDOW_DIR}/window-indexed-access-vs-named-access.html': 10,
    f'{WINDOW_DIR}/window-indexed-properties-delete-no-cache.html': 2,
    f'{WINDOW_DIR}/window-indexed-properties-strict.html': 6,
    f'{WINDOW_DIR}/window-indexed-properties.html': 7,
    f'{WINDOW_DIR}/window-prototype-chain.html': 5,
}

RANGE_MINIMUMS = {
    **{name: count for name, count in SMOKE_MINIMUMS.items() if name.startswith('dom/ranges/')},
    **{f'dom/ranges/Range-{name}.html': count for name, count in {
        'adopt-test': 4, 'attribute-nodes': 26, 'attributes': 1, 'cloneContents': 187, 'cloneRange': 62,
        'collapse': 186, 'commonAncestorContainer-2': 6, 'commonAncestorContainer': 63,
        'compareBoundaryPoints': 9313, 'comparePoint-2': 3, 'comparePoint': 5580,
        'constructor': 1, 'deleteContents': 125, 'detach': 1, 'extractContents-dynamic-end': 1,
        'extractContents': 187, 'insertNode': 1840, 'intersectsNode-2': 1,
        'intersectsNode-binding': 1, 'intersectsNode-shadow': 1, 'intersectsNode': 2356,
        'isPointInRange': 5733, 'mutations-appendChild': 70, 'mutations-insertBefore': 76,
        'mutations-removeChild': 20, 'mutations-replaceChild': 60, 'selectNode': 292,
        'set': 10920, 'surroundContents': 1840,
    }.items()},
    'dom/ranges/rv8-attribute-boundaries.html': 12,
    'dom/ranges/rv8-insert-before-live-ranges.html': 5,
    'dom/ranges/StaticRange-constructor.html': 17,
    'dom/ranges/Range-in-shadow-after-the-shadow-removed.html?mode=closed': 2,
    'dom/ranges/Range-in-shadow-after-the-shadow-removed.html?mode=open': 2,
    'custom-elements/range-and-constructors.html': 2,
    'shadow-dom/Range-prototype-insertNode.html': 1,
}

SELECTION_MINIMUMS = {
    **{f'selection/addRange-{index:02}.html': count for index, count in {
        0: 1624, 4: 1624, 8: 232, 12: 928, 16: 1276, 20: 928, 24: 928, 28: 1624,
        32: 1276, 36: 1624, 40: 232, 44: 232, 48: 232, 52: 232, 56: 116,
    }.items()},
    'selection/addRange.tentative.html': 1,
    'selection/collapse-00.html': 2655,
    'selection/collapse-15.html': 2655,
    # collapse-30 runs to the end. collapse-45 repeats indices 30 through 44.
    'selection/collapse-30.html': 5133,
    'selection/deleteFromDocument-HTMLDetails.html': 30,
    'selection/stringifier.tentative.html': 1,
    'selection/toString-ff-bug-001.html': 1,
}

DIALOG_MINIMUMS = {
    DIALOG + 'dialog-close-event.html': 1,
    DIALOG + 'dialog-close-event-async.html': 1,
    DIALOG + 'dialog-close.html': 5,
    DIALOG + 'dialog-return-value.html': 1,
    DIALOG + 'dialog-open.html': 3,
    DIALOG + 'dialog-open-2.html': 1,
    DIALOG + 'dialog-open-selector.html': 1,
    DIALOG + 'dialog-no-throw-requested-state.html': 1,
    DIALOG + 'dialog-showModal-remove.html': 1,
    DIALOG + 'dialog-synthetic-keydown.html': 1,
    DIALOG + 'toggle-event-reentrancy.html': 3,
}

TEMPLATE_MINIMUMS = {
    f'html/semantics/scripting-1/the-template-element/{name}.html': count
    for name, count in {
        'additions-to-serializing-xhtml-documents/outerhtml': 3,
        'additions-to-the-steps-to-clone-a-node/template-clone-children': 3,
        'additions-to-the-steps-to-clone-a-node/templates-copy-document-owner': 5,
        'definitions/template-contents-owner-document-type': 4,
        'definitions/template-contents-owner-test-001': 2,
        'definitions/template-contents-owner-test-002': 3,
        'definitions/template-contents': 9,
        'innerhtml-on-templates/innerhtml': 4,
        'serializing-html-templates/outerhtml': 3,
        'template-element/content-attribute': 7,
        'template-element/node-document-changes': 6,
        'template-element/template-as-a-descendant': 12,
        'template-element/template-content-hierarcy': 2,
        'template-element/template-content-node-document': 3,
        'template-element/template-content': 216,
        'template-element/template-descendant-body': 1,
        'template-element/template-descendant-frameset': 3,
        'template-element/template-descendant-head': 1,
    }.items()
}

ANIMATION_TYPE_MINIMUMS = {
    f'web-animations/animation-model/animation-types/{operation}-per-property-{part:03}.html': count
    for operation, counts in [('interpolation', (275, 233)), ('addition', (221, 189)),
                              ('accumulation', (221, 193))]
    for part, count in enumerate(counts, 1)
}

PAGE_MINIMUMS = {
    'dom/nodes/Document-createEvent.https.html': 279,
    # --shadow-dom: each inline script registers a separate group of tests.
    'shadow-dom/capturing-and-bubbling-event-listeners-across-shadow-trees.html': 5,
    'shadow-dom/event-composed-path-after-dom-mutation.html': 2,
    'shadow-dom/event-composed-path-with-related-target.html': 13,
    'shadow-dom/event-composed-path.html': 11,
    'css/cssom/getComputedStyle-pseudo.html': 28,
    'css/css-animations/display-interpolation.html': 138,
    'css/css-display/animations/display-interpolation-none.html': 25,
    **ANIMATION_TYPE_MINIMUMS,
    **RANGE_MINIMUMS,
    **SELECTION_MINIMUMS,
    **DIALOG_MINIMUMS,
    **TEMPLATE_MINIMUMS,
    **WINDOW_NAME_MINIMUMS,
    **SMOKE_MINIMUMS,
    **ENCODING_STREAM_MINIMUMS,
    **STREAM_MINIMUMS,
    **SEARCH_PARAMS_MINIMUMS,
    **REFLECTION_MINIMUMS,
    **URL_MINIMUMS,
    **IMAGE_DECODE_MINIMUMS,
    **LAZY_IMAGE_MINIMUMS,
    **SPECULATIVE_MINIMUMS,
    **COLLECTION_MINIMUMS,
    **STORAGE_PROPERTY_MINIMUMS,
    **INPUT_MINIMUMS,
    **TYPED_INPUT_MINIMUMS,
    **USER_VALIDITY_MINIMUMS,
    **STRUCTURED_CLONE_MINIMUMS,
    **OFFSCREEN_MINIMUMS,
    **RESPONSE_MINIMUMS,
    **HEADER_MINIMUMS,
    **BLOB_URL_MINIMUMS,
    **WORKER_MINIMUMS,
    **WORKER_MICROTASK_MINIMUMS,
    **INDEXEDDB_MINIMUMS,
    **IMPORT_MINIMUMS,
    **MODULE_METADATA_MINIMUMS,
    **MODULE_GRAPH_MINIMUMS,
    **JSON_MODULE_MINIMUMS,
    **CSS_MODULE_MINIMUMS,
    **IMPORT_MAP_MINIMUMS,
    # --encoding discovers these outside smoke. Numeric ranges are checked
    # separately, but the open-ended last slices need explicit minimums.
    'encoding/api-invalid-label.any.html?3001-last': 421,
    'encoding/api-replacement-encodings.any.html': 6,
    'encoding/encodeInto.any.html': 111,
    'encoding/idlharness.any.html': 57,
    'encoding/iso-2022-jp-decoder.any.html': 34,
    'encoding/replacement-encodings.any.html': 12,
    'encoding/textdecoder-byte-order-marks.any.html': 3,
    'encoding/textdecoder-eof.any.html': 2,
    'encoding/textdecoder-fatal-single-byte.any.html?7001-last': 168,
    'encoding/textdecoder-ignorebom.any.html': 4,
    'encoding/textdecoder-labels.any.html': 222,
    'encoding/unsupported-encodings.any.html': 14,
}

# WPT checks hit testing and supplies the in-view center in viewport coordinates.
INPUT_DRIVER = rb'''
test_driver_internal.in_automation = true;
// A keydown listener can start the next action before the previous keyup.
window.__rv8_inputs = [];
function checkTarget(element) {
    if (!(element instanceof Element) || element.ownerDocument !== document || !element.isConnected)
        throw Error('Expected an input target in the current document');
}
function rv8Input(element, command) {
    checkTarget(element);
    if (window === top)
        return new Promise(resolve => window.__rv8_inputs.push({command, resolve}));
    // Keyboard input follows native focus. Child click coordinates are not top-level coordinates.
    function checkFrame() {
        if (parent !== top || !frameElement || frameElement.contentDocument !== document ||
            top.document.activeElement !== frameElement || !document.hasFocus() ||
            (command.startsWith('keys:') && document.activeElement !== element) ||
            !(command.startsWith('keys:') || command.startsWith('actions:')))
            throw Error('Expected keyboard input in the focused same-origin frame');
    }
    checkFrame();
    return new Promise(resolve => top.__rv8_inputs.push({
        get command() { checkFrame(); return command; }, resolve
    }));
}
test_driver_internal.click = async (element, {x, y}) => {
    if (!Number.isFinite(x) || !Number.isFinite(y)) throw Error('Invalid click coordinates');
    return rv8Input(element, 'click:' + JSON.stringify([x, y]));
};
test_driver_internal.send_keys = async (element, keys) => {
    checkTarget(element);
    if (typeof keys !== 'string' || !/^[ -~\uE003\uE004\uE007\uE017]+$/.test(keys)) throw Error('Expected printable ASCII, Tab, Enter, Backspace or Delete');
    element.focus();
    if (document.activeElement !== element) throw Error('Key target did not receive focus');
    return rv8Input(element, 'keys:' + keys);
};
// Validate all transitions before sending the first event to either engine.
test_driver_internal.action_sequence = async (sources, context) => {
    const ticks = sources.find(s => s.type === 'none');
    const device = sources.find(s => s.type === 'key' || s.type === 'pointer');
    if ((context != null && context !== window) || sources.length !== 2 || !ticks || !device ||
        !Array.isArray(ticks.actions) || !Array.isArray(device.actions) ||
        !device.actions.length || ticks.actions.length !== device.actions.length)
        throw Error('Expected one input device and its tick source in the current document');
    const durations = Array.from(ticks.actions, ({type, duration}) => {
        if (type !== 'pause' || !Number.isSafeInteger(duration) || duration < 0 || duration > 1000)
            throw Error('Unsupported action tick');
        return duration;
    });
    if (device.type === 'pointer') {
        if (window !== top || device.parameters?.pointerType !== 'mouse')
            throw Error('Expected a mouse in the top document');
        function destination({x, y, origin}) {
            if (origin !== 'viewport') {
                checkTarget(origin);
                const rect = origin.getClientRects()[0];
                if (!rect) throw Error('Mouse origin has no rectangle');
                x += Math.floor((Math.max(0, rect.left) + Math.min(innerWidth, rect.right)) / 2);
                y += Math.floor((Math.max(0, rect.top) + Math.min(innerHeight, rect.bottom)) / 2);
            }
            if (!(x >= 0 && x < innerWidth && y >= 0 && y < innerHeight))
                throw Error('Mouse destination outside viewport');
            return {x, y};
        }
        // Keep each press through its release in one command, even if a listener queues input.
        const steps = device.actions.map(action => ({...action}));
        const batches = [];
        let held = false;
        for (const [i, step] of steps.entries()) {
            if (step.type === 'pointerMove') {
                if ((step.duration !== undefined && step.duration !== 0) ||
                    !Number.isSafeInteger(step.x) || !Number.isSafeInteger(step.y) ||
                    Object.keys(step).some(k => !['type','origin','x','y','duration'].includes(k)))
                    throw Error('Expected an instantaneous mouse move');
                if (!held) batches.push([]);
                // An earlier click can reveal an element that has no rectangle yet.
                if (step.origin === 'viewport') destination(step);
                else checkTarget(step.origin);
            } else {
                const down = step.type === 'pointerDown';
                if ((!down && step.type !== 'pointerUp') || down === held ||
                    (down && steps[i - 1]?.type !== 'pointerMove') ||
                    step.button !== 0 || Object.keys(step).length !== 2)
                    throw Error('Expected a primary button press and release');
                held = down;
            }
            batches.at(-1).push([durations[i], step]);
        }
        if (held) throw Error('Mouse button must be released within a sequence');
        for (const batch of batches) {
            let point;
            const actions = batch.map(([duration, step]) => {
                if (step.type === 'pointerMove') {
                    point = destination(step);
                    return [duration, point];
                }
                return [duration, {...point, button: 0, down: step.type === 'pointerDown'}];
            });
            await rv8Input(document.documentElement, 'pointer:' + JSON.stringify(actions));
        }
        return;
    }
    const names = new Map([
        ['\uE003', 'Backspace'], ['\uE004', 'Tab'], ['\uE006', 'Enter'], ['\uE008', 'Shift'],
        ['\uE007', 'Enter'], ['\uE012', 'ArrowLeft'], ['\uE013', 'ArrowUp'], ['\uE014', 'ArrowRight'],
        ['\uE015', 'ArrowDown'], ['\uE017', 'Delete']
    ]);
    const pressed = new Set();
    const actions = device.actions.map(({type, value}, i) => {
        const down = type === 'keyDown';
        if ((!down && type !== 'keyUp') || down === pressed.has(value))
            throw Error('Expected balanced key transitions');
        if (down) pressed.add(value); else pressed.delete(value);
        const shift = pressed.has('\uE008');
        let key = names.get(value), code = key === 'Shift' ? 'ShiftLeft' : key;
        if (value === '\uE007') code = 'NumpadEnter';
        if (!key) {
            if (shift || typeof value !== 'string' || !/^[a-z0-9 ]$/.test(value))
                throw Error('Unsupported keyboard action');
            key = value;
            code = value === ' ' ? 'Space' : /[0-9]/.test(value) ? 'Digit' + value : 'Key' + value.toUpperCase();
        }
        return [durations[i], {key, code, down, shift}];
    });
    if (pressed.size) throw Error('Keys must be released within a sequence');
    return rv8Input(document.documentElement, 'actions:' + JSON.stringify(actions));
};
'''
# A test can navigate itself. The replacement parser may not have reached the reporter yet.
POLL = ("globalThis.__rv8_inputs?.[0]?.command || globalThis.__rv8_wpt || "
        "(document.readyState === 'loading' ? 'pending' : 'missing:' + JSON.stringify({"
        "url:location.href, state:document.readyState, title:document.title, "
        "harness:typeof globalThis.setup === 'function' && typeof globalThis.add_completion_callback === 'function', "
        "error:document.title === 'Error loading page' ? document.body?.textContent?.trim().slice(0,256) : null}))")
ACK = "(() => { globalThis.__rv8_inputs.shift().resolve(); return 'ok'; })()"

# WPT reserves testharnessreport.js for the browser vendor's reporter.
# The JSON reporter needs results, not the in-page table and a stack per assertion.
REPORT = b'''
globalThis.setup({output: false});
globalThis.__rv8_wpt = 'pending';
// A dependency can register passing tests even when the entry script fails.
// Ignore resource errors from scripts created by the test itself.
if (globalThis.document?.currentScript?.hasAttribute('data-rv8-wrapper')) {
    addEventListener('error', event => {
        if (event.target instanceof HTMLScriptElement && event.target.hasAttribute('data-rv8-required'))
            globalThis.__rv8_script_error = event.target.getAttribute('src');
    }, true);
}
globalThis.add_completion_callback(function(tests, harness) {
    globalThis.__rv8_wpt = JSON.stringify({
        status: harness.format_status(), message: harness.message, stack: harness.stack,
        scriptError: globalThis.__rv8_script_error,
        tests: tests.map(t => [t.format_status(), t.name, t.message])
    });
});
'''


def local_file(name):
    # Match the GET rewrite in WPT tools/serve/serve.py.
    if name == 'resources/WebIDLParser.js':
        name = 'resources/webidl2/lib/webidl2.js'
    path = (WPT / name).resolve()
    if path.is_relative_to(WPT) and path.is_file():
        return path


def script_dependency(script, value):
    """Resolve only static local scripts, not WPT pipelines or substitutions."""
    url = urlsplit(value)
    if (not value or url.scheme or url.netloc or '?' in value or '#' in value
            or '\\' in value or any(c.isspace() or ord(c) < 32 for c in value)):
        raise ValueError(f'{script}: unsupported META script={value}')
    name = unquote(url.path)
    name = name.lstrip('/') if name.startswith('/') else str(Path(script).parent / name)
    if not name.endswith('.js') or '.sub.' in name:
        raise ValueError(f'{script}: unsupported META script={value}')
    path = local_file(name)
    if not path:
        raise ValueError(f'{script}: missing or non-local META script={value}')
    return '/' + quote(str(path.relative_to(WPT)))


def static_headers(source):
    """wptserve loads the immediate directory's headers before the file's."""
    headers = []
    for stem in (str(Path(source).with_name('__dir__')), source):
        if local_file(stem + '.sub.headers'):
            raise ValueError(f'{stem}: unsupported substituted headers')
        path = local_file(stem + '.headers')
        if not path:
            continue
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            key, separator, value = line.partition(':')
            key, value = key.strip(), value.strip()
            if (not separator or key.lower() not in {
                    'cross-origin-opener-policy', 'cross-origin-embedder-policy',
                    'content-security-policy', 'content-type', 'content-language', 'cache-control',
                    'access-control-allow-origin', 'timing-allow-origin'}
                    or not value or '{{' in value
                    or any(ord(c) < 32 or ord(c) > 126 for c in value)):
                raise ValueError(f'{source}: unsupported header {line}')
            headers.append((key, value))
    return headers


def script_metadata(script):
    for line in local_file(script).read_text(encoding='utf-8-sig').splitlines():
        match = re.match(r'^//\s*META:\s*(\w*)=(.*)$', line)
        if not match:
            break
        yield match.groups()


def window_page(script):
    """Static subset of WPT's .any.js and .window.js HTML wrappers."""
    meta = []
    dependencies = []
    variants = []
    globals_seen = False
    for key, value in script_metadata(script):
        if key == 'global':
            if not globals_seen and value and 'window' not in map(str.strip, value.split(',')):
                raise ValueError(f'{script} does not target window')
            globals_seen = True
        elif key == 'title':
            meta.append(f'<title>{escape(value)}</title>')
        elif key == 'timeout' and value == 'long':
            meta.append('<meta name=timeout content=long>')
        elif key == 'script':
            dependencies.append(f'<script data-rv8-required src="{escape(script_dependency(script, value))}"></script>')
        elif key == 'variant' and re.fullmatch(
                r'\?(?:[1-9][0-9]*-(?:[1-9][0-9]*|last)|include=[a-z]+|exclude=\([a-z]+(?:\|[a-z]+)+\))', value):
            variants.append(value)
        else:
            raise ValueError(f'{script}: unsupported META {key}={value}')
    return f'''<!doctype html><meta charset=utf-8>{''.join(meta)}
<script>self.GLOBAL = {{isWindow: () => true, isWorker: () => false, isShadowRealm: () => false}};</script>
<script src="/resources/testharness.js"></script>
<script data-rv8-wrapper src="/resources/testharnessreport.js"></script>
{''.join(dependencies)}
<div id=log></div><script data-rv8-required src="/{quote(script)}"></script>'''.encode(), variants


class PageTimeout(HTMLParser):
    seconds = 20

    def handle_starttag(self, tag, attrs):
        if tag in ('meta', 'h:meta'):
            meta = dict(attrs)
            if meta.get('name') == 'timeout' and meta.get('content') == 'long':
                self.seconds = 120


def default_timeout(page, generated):
    name = page.partition('?')[0]
    html = generated[name] if name in generated else local_file(name).read_bytes()
    parser = PageTimeout()
    parser.feed(html.decode('utf-8', errors='replace'))
    return parser.seconds


class WPTServer(ThreadingHTTPServer):
    # Document-characterSet-normalization-2 starts 113 iframe loads in one task.
    request_queue_size = 256
    preload_log = None
    subgraph_log = None
    worker_log = None

    def check_subgraph(self):
        # The graph can fail before the 500 ms fixture responds. Any failed
        # import leaves loadSuccess undefined, even if the wrong request failed.
        actual = []
        try:
            for _ in SUBGRAPH_RESPONSES:
                actual.append(self.subgraph_log.get(timeout=2))
        except queue.Empty:
            pass
        if dict(actual) != SUBGRAPH_RESPONSES:
            raise RuntimeError(f'Incomplete or invalid module graph responses: {actual}')

    def check_preload(self, title):
        # An empty take alone also passes when an iframe failed to load.
        generated = '/' + SPECULATIVE + 'generated/'
        framed = generated + f'page-load/resources/{title}-framed.sub.html?uuid='
        control = generated + f'resources/{title}-nonspeculative.sub.html'
        stash = '/' + SPECULATIVE + 'resources/stash.py?action='
        requests = list(self.preload_log)
        key = requests[0][1].removeprefix(framed) if requests else ''
        if not re.fullmatch(UUID_PATTERN, key):
            raise RuntimeError(f'Missing or invalid speculative frame: {requests[:1]}')
        slow = '/common/slow.py?delay=1500'
        take = stash + 'take&uuid=' + key
        expected = [framed + key, slow, take]
        if local_file(control[1:]):
            expected.extend([control + '?uuid=' + key, slow, take])
        put = stash + 'put&uuid=' + key + '&encodingcheck='
        actual = []
        for status, path in requests:
            if status == 200 and path.startswith(put):
                continue
            # The scanner and parser can both fetch the same blocker in one phase.
            if (status, path) == (200, slow) and actual and actual[-1] == (200, slow):
                print(f'Duplicate speculative parsing blocker: {title}')
                continue
            actual.append((status, path))
        if actual != [(200, path) for path in expected] or key in self.speculative_requests:
            raise RuntimeError(f'Incomplete or invalid speculative fixture sequence: {requests}')


class FixtureQuery(dict):
    # The pinned fixture uses the first value, including blank query parameters.
    def first(self, key, default=...):
        return self[key] if default is ... else self.get(key, default)


class FixtureHeaders:
    def __init__(self, headers):
        self.headers = headers

    def __iter__(self):
        return iter(dict.fromkeys(name.lower().encode('latin-1') for name in self.headers))

    def __contains__(self, name):
        return name.decode('latin-1') in self.headers

    def get(self, name, default=None):
        values = self.headers.get_all(name.decode('latin-1'))
        return b', '.join(value.encode('latin-1') for value in values) if values else default


SUBGRAPH_RESPONSES = {
    '/' + SCRIPT_ELEMENT + 'module/404.js': 404,
    '/' + SCRIPT_ELEMENT + 'module/resources/delayed-modulescript.py': 200,
}

# A missing worker entry script fires the same error event as a parse or import failure.
WORKER_RESPONSES = {
    'workers/dedicated-worker-parse-error-failure.html': {
        'syntax-error.js': 200, 'static-import-worker.js': 200},
    'workers/dedicated-worker-runtime-error-is-not-parse-error.html': {'syntax-error.js': 200},
    'workers/modules/dedicated-worker-parse-error-failure.html': {
        'syntax-error.js': 200, 'static-import-syntax-error.js': 200},
    'workers/modules/dedicated-worker-import-failure.html': {
        'static-import-non-existent-script-worker.js': 200, 'non-existent-script.js': 404,
        'non-existent-worker.js': 404},
}


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code='-', size='-'):
        if getattr(self, 'worker_log', None) is not None and self.path.startswith('/workers/modules/resources/'):
            self.worker_log.append((self.path.removeprefix('/workers/modules/resources/'), code))
        if getattr(self, 'subgraph_log', None) is not None and self.path in SUBGRAPH_RESPONSES:
            self.subgraph_log.put((self.path, code))
        log = getattr(self, 'preload_log', None)
        if log is not None and self.command == 'GET' and (
                self.path.startswith(('/common/slow.py', '/' + SPECULATIVE + 'resources/stash.py'))
                or self.path.partition('?')[0].endswith(('-framed.sub.html', '-nonspeculative.sub.html'))):
            log.append((code, self.path))

    def inspect_headers(self):
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, encoding='latin-1')
        if 'headers' not in query:
            self.send_error(400)
            return
        request = SimpleNamespace(
            GET=FixtureQuery((key.encode('latin-1'), values[0].encode('latin-1'))
                             for key, values in query.items()),
            headers=FixtureHeaders(self.headers))
        # Use a fixed fixture path, never a filename supplied by the request.
        fixture = runpy.run_path(str(WPT / 'fetch/api/resources/inspect-headers.py'))
        self.send_fixture(*fixture['main'](request, None))

    def send_fixture(self, headers, body, status=200, reason=None):
        if any(b'\r' in field or b'\n' in field for pair in headers for field in pair):
            self.send_error(400)
            return
        self.send_response(status, reason)
        for key, value in headers:
            self.send_header(key.decode('latin-1'), value.decode('latin-1'))
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def echo_content(self):
        # The queryless XHR and Fetch fixtures distinguish no length from zero.
        headers = FixtureHeaders(self.headers)
        length = headers.get(b'Content-Length')
        if length is None and self.command != 'POST':
            body = b''
        elif not length or not length.isdigit() or len(length) > 8 or int(length) > 16 * 1024 * 1024:
            self.send_error(400)
            return
        else:
            body = self.rfile.read(int(length))
        response_headers = [
            (b'Content-Type', b'text/plain'),
            (b'X-Request-Method', self.command.encode('ascii')),
            (b'X-Request-Content-Length', length or b'NO'),
            (b'X-Request-Content-Type', headers.get(b'Content-Type', b'NO')),
        ]
        if self.path == '/xhr/resources/content.py':
            response_headers.append((b'X-Request-Query', b'NO'))
        self.send_fixture(response_headers, body)

    def do_POST(self):
        if ((self.command in ('POST', 'HEAD') and self.path == '/xhr/resources/content.py')
                or (self.command == 'POST' and self.path == '/fetch/api/resources/echo-content.py')):
            self.echo_content()
            return
        if urlsplit(self.path).path != '/fetch/api/resources/inspect-headers.py':
            self.send_error(501)
            return
        self.inspect_headers()

    do_HEAD = do_POST
    do_OPTIONS = do_POST

    def serve_directory(self, url, directory):
        if not directory.is_relative_to(WPT) or not directory.is_dir():
            self.send_error(404)
            return
        if not url.path.endswith('/'):
            self.send_response(301)
            self.send_header('Location', url.path + '/' + ('?' + url.query if url.query else ''))
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        items = '\n'.join(
            '<li><a href="' + quote(child.name) + ('/' if child.is_dir() else '')
            + '">' + escape(child.name) + '</a></li>'
            for child in sorted(directory.iterdir()))
        body = ('<!doctype html><title>Directory listing for ' + escape(url.path)
                + '</title><ul>' + items + '</ul>').encode()
        self.send_fixture([(b'Content-Type', b'text/html')], body)

    def do_GET(self):
        self.preload_log = self.server.preload_log
        self.subgraph_log = self.server.subgraph_log
        self.worker_log = self.server.worker_log
        if self.path == '/xhr/resources/content.py':
            self.echo_content()
            return
        if self.path == '/xhr/resources/last-modified.py':
            # The pinned fixture returns well-formed.xml with its own file timestamp.
            source = WPT / 'xhr/resources/well-formed.xml'
            modified = formatdate(source.stat().st_mtime, usegmt=True).encode('ascii')
            self.send_fixture([(b'Last-Modified', modified), (b'Content-Type', b'application/xml')],
                              source.read_bytes())
            return
        if self.path in ('/xhr/resources/redirect.py?location=well-formed.xml',
                         '/xhr/resources/redirect.py?location=base.xml'):
            # Only the two relative redirects used by responsexml-document-properties.htm.
            location = self.path.partition('=')[2].encode('ascii')
            self.send_fixture([(b'Location', location)], b'TEST', 302, 'WEBSRT MARKETING')
            return
        if self.path == '/xhr/resources/headers.py':
            # The pinned fixture sets each name once, then appends a duplicate.
            headers = []

            def add(name, value):
                headers.append((name, value))

            response = SimpleNamespace(headers=SimpleNamespace(set=add, append=add))
            fixture = runpy.run_path(str(WPT / 'xhr/resources/headers.py'))
            body = fixture['main'](None, response)
            self.send_fixture(headers, body)
            return
        url = urlsplit(self.path)
        if self.path == '/fetch/content-length/resources/content-length.py?length=Content-Length%3A%2050':
            # Only allow the pinned too-long test, never reflect arbitrary header bytes.
            fixture = runpy.run_path(str(WPT / 'fetch/content-length/resources/content-length.py'))
            request = SimpleNamespace(GET=FixtureQuery({b'length': b'Content-Length: 50'}))
            fixture['main'](request, SimpleNamespace(writer=self.wfile))
            self.close_connection = True
            return
        if self.path == '/fetch/content-encoding/gzip/resources/bad-gzip-body.py':
            fixture = runpy.run_path(str(WPT / 'fetch/content-encoding/gzip/resources/bad-gzip-body.py'))
            self.send_fixture(*fixture['main'](None, None))
            return
        if url.path == '/fetch/api/resources/bad-chunk-encoding.py' and url.query in ('count=1', 'ms=1&count=2'):
            query = FixtureQuery((k.encode(), v[0].encode()) for k, v in parse_qs(url.query).items())
            fixture = runpy.run_path(str(WPT / 'fetch/api/resources/bad-chunk-encoding.py'))
            self.protocol_version = 'HTTP/1.1'
            self.close_connection = True
            self.send_response(200)
            response = SimpleNamespace(
                headers=SimpleNamespace(set=lambda k, v: self.send_header(k.decode(), v.decode())),
                write_status_headers=self.end_headers, writer=SimpleNamespace(write_content=self.wfile.write))
            fixture['main'](SimpleNamespace(GET=query), response)
            return
        if url.path == '/xhr/resources/infinite-redirects.py':
            host = self.headers.get('Host')
            port = self.server.server_port
            if host not in (f'localhost:{port}', f'127.0.0.1:{port}'):
                self.send_error(400)
                return
            params = parse_qs(url.query, keep_blank_values=True)
            page = 'default' if params.get('page', [''])[0] == 'alternate' else 'alternate'
            code = 301 if params.get('type', [''])[0] == '301' else 302
            mix = int(params.get('mix', [''])[0] == '1')
            if mix:
                code = 302 if code == 301 else 301
            location = f'http://{host}{url.path}?page={page}&type={code}&mix={mix}'.encode()
            # The pinned fixture varies the query but always responds with 301.
            self.send_fixture([(b'Cache-Control', b'no-cache'), (b'Pragma', b'no-cache'),
                               (b'Location', location)],
                              b'Hello guest. You have been redirected to ' + location, 301)
            return
        if url.path == '/fetch/api/resources/inspect-headers.py':
            self.inspect_headers()
            return
        name = unquote(url.path).lstrip('/')
        body = self.server.generated.get(name)
        path = None
        # Match wptserve: Python alone gives XHTML no type and XML text/xml.
        if name.endswith(('.xht', '.xhtm', '.xhtml')):
            content_type = 'application/xhtml+xml'
        elif name.endswith('.xml'):
            content_type = 'application/xml'
        else:
            content_type = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        replace_type = False
        delay = 0
        if name == 'common/slow.py' and url.query == 'delay=1500':
            time.sleep(1.5)
            self.send_fixture([], b'')
            return
        if name == SPECULATIVE + 'resources/stash.py':
            params = parse_qs(url.query, keep_blank_values=True)
            key = params.get('uuid', [''])[0]
            put = params.get('action') == ['put']
            if (not re.fullmatch(UUID_PATTERN, key) or params.get('uuid') != [key]
                    or (not put and params.get('action') != ['take'])
                    or (put and '&encodingcheck=' not in url.query)):
                self.send_error(400)
                return
            values = self.server.speculative_requests
            stash = SimpleNamespace(put=values.__setitem__, take=lambda k: values.pop(k, ''))
            request = SimpleNamespace(GET={b'uuid': key, b'action': params['action'][0].encode()},
                                      url_parts=url, raw_headers=self.headers,
                                      server=SimpleNamespace(stash=stash))
            fixture = runpy.run_path(str(WPT / SPECULATIVE / 'resources/stash.py'))
            with self.server.stash_lock:
                if put and key in values:
                    self.send_error(500, 'Duplicate stash put')
                    return
                result = fixture['main'](request, None)
            self.send_fixture([], result.encode())
            return
        if name in ('import-maps/resources/log.js', 'import-maps/resources/log.sub.js'):
            params = parse_qs(url.query, keep_blank_values=True)
            expected = {'pipe', 'name'} if name.endswith('/log.js') else {'name'}
            if (set(params) != expected or any(len(values) != 1 for values in params.values())
                    or params.get('pipe', ['sub']) != ['sub']
                    or not re.fullmatch(r'[A-Za-z0-9_-]+', params.get('name', [''])[0])):
                self.send_error(400)
                return
            # Preserve the original bytes (including the newline) for SRI tests.
            path = local_file(name)
            body = path.read_bytes().replace(b'{{GET[name]}}', params['name'][0].encode('ascii'))
        elif name == 'import-maps/resources/importer.sub.js':
            params = parse_qs(url.query, keep_blank_values=True)
            delays = {(): 0, ('trickle(d0.5)',): 0.5, ('trickle(d1)',): 1}
            pipe = tuple(params.pop('pipe', []))
            if (set(params) != {'name'} or pipe not in delays or
                    params['name'] not in (['a'], ['foo/bar'], ['../resources/log.sub.js?name=A'])):
                self.send_error(400)
                return
            delay = delays[pipe]
            path = local_file(name)
            body = path.read_bytes().replace(b'{{GET[name]}}', params['name'][0].encode('ascii'))
        elif name.startswith('import-maps/') and ('.sub.' in name or 'pipe' in parse_qs(url.query, keep_blank_values=True)):
            # Unsupported substitutions and delays must fail, not silently serve
            # an unexpanded fixture or turn a timing assertion into a false pass.
            self.send_error(400)
            return
        elif name in (SCRIPT_ELEMENT + 'execution-timing/css/background.css',
                      SCRIPT_ELEMENT + 'execution-timing/scripts/include-2.js',
                      SCRIPT_ELEMENT + 'execution-timing/css/import.css') and url.query:
            if parse_qs(url.query, keep_blank_values=True) != {'pipe': ['trickle(d2)']}:
                self.send_error(400)
                return
            delay = 2
        elif name == SCRIPT_ELEMENT + 'module/resources/slow-module.js' and url.query:
            params = parse_qs(url.query, keep_blank_values=True)
            if params.pop('unique', []) not in ([], ['1'], ['2']) or params != {'pipe': ['trickle(d2)']}:
                self.send_error(400)
                return
            delay = 2
        elif name == 'html/semantics/embedded-content/media-elements/loading-the-media-resource/resources/delayed-broken-video.py':
            headers, source = runpy.run_path(str(WPT / name))['main'](None, None)
            self.send_fixture(headers, source.encode())
            return
        elif name == SCRIPT_ELEMENT + 'module/resources/delayed-modulescript.py' and not url.query:
            # These graph tests request only the fixture's default delay.
            fixture = runpy.run_path(str(WPT / SCRIPT_ELEMENT / 'module/resources/delayed-modulescript.py'))
            headers, source = fixture['main'](SimpleNamespace(GET=FixtureQuery()), None)
            content_type = dict(headers)[b'Content-type'].decode('ascii')
            body = source.encode()
        elif name == SCRIPT_ELEMENT + 'serve-with-content-type.py':
            # Only serve pinned module fixtures. Never open an arbitrary query path.
            params = parse_qs(url.query, encoding='latin-1')
            filename = params.get('fn', [''])[0]
            if filename not in ('json-module/module.json', 'json-module/utf-8.json',
                                'json-module/windows-1250.json', 'css-module/resources/basic.css',
                                'css-module/resources/utf-8.css',
                                'css-module/resources/windows-1250.css') or 'ct' not in params:
                self.send_error(400)
                return
            body = (WPT / SCRIPT_ELEMENT / filename).read_bytes()
            content_type = params['ct'][0]
        elif name == SCRIPT_ELEMENT + 'json-module/module.json' and url.query.startswith('pipe='):
            # WPT treats unescaped commas as pipe argument separators. Only
            # support a single Content-Type replacement, never arbitrary pipes.
            pipes = parse_qs(url.query, keep_blank_values=True, encoding='latin-1')['pipe']
            if len(pipes) != 1 or not pipes[0].endswith(')'):
                self.send_error(400)
                return
            pipe = pipes[0]
            tokens = list(self.server.pipe_tokenizer().tokenize(pipe))
            # The pinned tokenizer emits None for the empty final function and EOF.
            if (tokens[3:] != [None, None] or tokens[:2] != [('function', 'header'), ('argument', 'Content-Type')]
                    or not tokens[2] or tokens[2][0] != 'argument'):
                self.send_error(400)
                return
            content_type = tokens[2][1]
            replace_type = True
        elif name in (SCRIPT_ELEMENT + 'css-module/resources/worker.sub.js',
                      SCRIPT_ELEMENT + 'css-module/resources/worker-dynamic-import.sub.js',
                      SCRIPT_ELEMENT + 'css-module/resources/record-fetch.py'):
            params = parse_qs(url.query)
            key = params.get('key', [''])[0]
            if not re.fullmatch(r'[a-fA-F0-9-]{36}', key):
                self.send_error(400)
                return
            if name.endswith('.js'):
                path = WPT / name
                body = path.read_bytes().replace(b'{{GET[key]}}', key.encode())
                content_type = 'application/javascript'
            elif params.get('action') == ['incCount']:
                with self.server.stash_lock:
                    self.server.css_fetches[key] += 1
                content_type, body = 'text/css', b'#test { background-color: #FF0000; }'
            elif params.get('action') == ['getCount']:
                with self.server.stash_lock:
                    count = self.server.css_fetches.pop(key, 0)
                content_type, body = 'text/json', json.dumps({'count': count}).encode()
            else:
                self.send_error(400)
                return
        elif name == SCRIPT_ELEMENT + 'serve-json-then-js.py':
            key = parse_qs(url.query).get('key', [''])[0]
            if not key:
                self.send_error(400)
                return
            with self.server.stash_lock:
                first = key not in self.server.module_keys
                self.server.module_keys.add(key)
            if first:
                content_type, body = 'text/json', b'{"hello": "world"}'
            else:
                content_type, body = 'application/javascript', b"export default 'hello';"
        elif name == 'svg/interact/scripted/log.py':
            params = parse_qs(url.query, keep_blank_values=True)
            if not re.fullmatch(r'[0-9]{1,6}', params.get('id', [''])[0]) or params.get('sec') not in (['0'], ['1'], ['2'], ['3']):
                self.send_error(400)
                return
            query = FixtureQuery({b'id': params['id'][0].encode(), b'sec': params['sec'][0].encode()})
            headers = []
            response = SimpleNamespace(headers=SimpleNamespace(append=lambda k, v: headers.append((k, v))))
            fixture = runpy.run_path(str(WPT / name))
            body = fixture['main'](SimpleNamespace(GET=query), response)
            self.send_fixture(headers, body.encode())
            return
        elif name == 'svg/interact/resources/load-error-events.py':
            params = parse_qs(url.query, keep_blank_values=True)
            test = params.get('test', [''])[0]
            delay = params.get('delay', ['0'])[0]
            if not re.fullmatch(r'[a-zA-Z0-9_]+', test) or delay not in ('0', '1'):
                self.send_error(400)
                return
            fixture = runpy.run_path(str(WPT / name))
            request = SimpleNamespace(GET=FixtureQuery({b'test': test.encode(), b'delay': delay.encode()}))
            status, headers, body = fixture['main'](request, None)
            self.send_fixture(headers, body, status)
            return
        elif name in (SCRIPT_ELEMENT + 'json-module/load-error-events.py',
                      SCRIPT_ELEMENT + 'css-module/resources/load-error-events.py'):
            test = parse_qs(url.query).get('test', [''])[0]
            if not re.fullmatch(r'[a-zA-Z0-9_]+', test):
                self.send_error(400)
                return
            fixture = runpy.run_path(str(WPT / name))
            request = SimpleNamespace(GET=FixtureQuery({b'test': test.encode()}))
            _, headers, body = fixture['main'](request, None)
            content_type = dict(headers)[b'Content-Type'].decode('ascii')
        elif name == 'dom/nodes/encoding.py':
            params = parse_qs(url.query, keep_blank_values=True, encoding='latin-1')
            if set(params) != {'label'}:
                self.send_error(400)
                return
            label = escape(params['label'][0])
            body = f'<!doctype html><meta charset="{label}">'.encode()
            content_type = 'text/html'
        elif name in ('common/redirect.py', 'workers/modules/resources/redirect.py'):
            params = parse_qs(url.query, keep_blank_values=True)
            target = params.get('location', [''])[0]
            if (set(params) != {'location'} or not re.fullmatch(r'/[\w.-]+(?:/[\w.-]+)*', target, re.ASCII)
                    or not local_file(target[1:])):
                self.send_error(400)
                return
            self.send_response(302)
            self.send_header('Location', target)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if '\r' in content_type or '\n' in content_type:
            self.send_error(400)
            return
        if body is None:
            path = local_file(name)
            if not path:
                self.serve_directory(url, (WPT / name).resolve())
                return
            body = path.read_bytes()
        if '.sub.' in Path(name).name:
            if name.startswith(SPECULATIVE + 'generated/') and b'{{GET[uuid]}}' in body:
                key = parse_qs(url.query).get('uuid', [''])[0]
                if not re.fullmatch(UUID_PATTERN, key):
                    self.send_error(400)
                    return
                body = body.replace(b'{{GET[uuid]}}', key.encode())
            # Keep the www subdomain distinct from the primary loopback host.
            # Unsupported HTTPS, alternate domains and secondary ports stay unexpanded.
            body = body.replace(b'{{host}}', b'localhost').replace(
                b'{{domains[]}}', b'localhost').replace(
                b'{{domains[www]}}', b'www.localhost').replace(
                b'{{ports[http][0]}}', str(self.server.server_port).encode('ascii'))
        headers = self.server.generated_headers.get(name, [])
        if path is not None and name not in self.server.generated_headers:
            try:
                headers = static_headers(str(path.relative_to(WPT)))
            except ValueError as error:
                self.send_error(400, explain=str(error))
                return
        if replace_type:
            # The supported JSON header pipe runs after file headers.
            headers = [(k, v) for k, v in headers if k.lower() != 'content-type']
        self.send_response(200)
        if not any(key.lower() == 'content-type' for key, _ in headers):
            self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        try:
            self.end_headers()
            if delay:
                time.sleep(delay)
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # A failed sibling import can cancel the delayed response.
            if self.subgraph_log is None or self.path not in SUBGRAPH_RESPONSES:
                raise

    def log_message(self, *args):
        pass


def request(child, **command):
    print(json.dumps(command), file=child.stdin, flush=True)
    for line in child.stdout:
        if line.startswith('RV8:'):
            reply = json.loads(line[4:])
            if 'Err' in reply:
                reason = reply['Err']
                if reason.startswith(('JavaScript evaluation timed out', 'load did not finish within',
                                      'no frame arrived within')):
                    raise TimeoutError(reason)
                raise RuntimeError(reason)
            return reply['Ok']
    raise RuntimeError('renderer exited without a reply')


def decode_report(result):
    if result.startswith('missing:'):
        details = result.removeprefix('missing:')
        page = json.loads(details)
        if (page.get('error') or '').startswith('Could not load the requested page:'):
            raise RuntimeError(f'navigation: {details}')
        stage = 'testharness reporter' if page['harness'] else 'testharness API'
        raise RuntimeError(f'{stage} missing: {details}')
    return json.loads(result)


def input_wait(seconds):
    # macOS can coalesce a 16 ms sleep into 150 ms in a background runner.
    # Limit precise timers to action ticks and the brief wait for follow-up input.
    if sys.platform != 'darwin':
        time.sleep(seconds)
        return
    # Darwin sys/event.h: Python exposes KQ_FILTER_TIMER but not its NOTE flags.
    note_nseconds, note_critical = 0x04, 0x20
    timer = select.kevent(1, filter=select.KQ_FILTER_TIMER,
                          flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                          fflags=note_nseconds | note_critical, data=math.ceil(seconds * 1e9))
    with closing(select.kqueue()) as events:
        event, = events.control([timer], 1, None)
        if event.flags & select.KQ_EV_ERROR:
            raise OSError(event.data, os.strerror(event.data))


def input_actions(command, deadline):
    for duration, action in json.loads(command.partition(':')[2]):
        tick_end = time.monotonic() + duration / 1000
        if tick_end > deadline:
            raise TimeoutError('input actions exceeded page budget')
        yield action
        remaining = tick_end - time.monotonic()
        if remaining > 0:
            input_wait(remaining)


def run(url, timeout, renderer, max_rss_mib, hosts):
    with subprocess.Popen([renderer], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env={**os.environ, 'HOST_FILE': str(hosts), 'RV8_LOAD_TIMEOUT_SECS': str(timeout)},
                          text=True, encoding='utf-8', bufsize=0) as child:
        # Bound even a blocked Navigate or Evaluate, not just the polling loop.
        deadline = time.monotonic() + timeout
        timer = threading.Timer(timeout, child.kill)
        finished = threading.Event()
        memory_error = None

        def watch_memory():
            nonlocal memory_error
            while not finished.wait(0.2):
                try:
                    rss = subprocess.check_output(['ps', '-o', 'rss=', '-p', str(child.pid)],
                                                  timeout=1, stderr=subprocess.DEVNULL)
                    kib = int(rss)
                except (OSError, subprocess.SubprocessError, ValueError) as error:
                    if finished.is_set() or child.poll() is not None:
                        return
                    memory_error = f'cannot sample renderer RSS: {error}'
                else:
                    if kib <= max_rss_mib * 1024:
                        continue
                    memory_error = f'renderer RSS {kib / 1024:.1f} MiB exceeded {max_rss_mib} MiB'
                child.kill()
                return

        watcher = threading.Thread(target=watch_memory)
        timer.start()
        watcher.start()
        stage = 'navigation'
        try:
            request(child, Navigate=url)
            stage = 'testharness completion'
            active_until = 0.0
            while True:
                try:
                    result = request(child, Evaluate=POLL)
                except RuntimeError as error:
                    # A self-navigation can retire the original document before
                    # the replacement accepts scripts. Never replay input or ACK.
                    if str(error) != 'a load is pending' or time.monotonic() >= deadline:
                        raise
                    result = 'pending'
                if result.startswith('click:'):
                    request(child, Click=json.loads(result[6:]))
                elif result.startswith('pointer:'):
                    for action in input_actions(result, deadline):
                        if 'button' in action:
                            request(child, MouseButton=action)
                        else:
                            request(child, MouseMove=[action['x'], action['y']])
                elif result.startswith('actions:'):
                    for action in input_actions(result, deadline):
                        request(child, Key=action)
                elif result.startswith('keys:'):
                    for keys in re.findall(r'[ -~]+|[\ue003\ue004\ue007\ue017]', result[5:]):
                        if keys in ('\ue003', '\ue017'):
                            request(child, Delete={'backward': keys == '\ue003'})
                        elif keys == '\ue004':
                            request(child, Tab=None)
                        elif keys == '\ue007':
                            for down in (True, False):
                                request(child, Key=dict(key='Enter', code='NumpadEnter', down=down, shift=False))
                        else:
                            request(child, Type=keys)
                elif result == 'pending':
                    if time.monotonic() < active_until:
                        input_wait(1 / 60)
                    else:
                        time.sleep(0.1)
                    continue
                else:
                    return decode_report(result)
                request(child, Evaluate=ACK)
                active_until = time.monotonic() + 0.25
        except (RuntimeError, BrokenPipeError):
            if memory_error:
                raise RuntimeError(f'{stage}: {memory_error}') from None
            if time.monotonic() >= deadline:
                raise TimeoutError(f'{stage} exceeded {timeout}s page budget') from None
            raise
        finally:
            finished.set()
            timer.cancel()
            child.kill()
            watcher.join()


def run_reference(url, timeout, browser):
    from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout

    with browser.new_context(viewport={'width': 800, 'height': 600}) as context:
        page = context.new_page()
        deadline = time.monotonic() + timeout
        try:
            page.goto(url, timeout=timeout * 1000)
            while time.monotonic() < deadline:
                result = page.wait_for_function(
                    f"() => {{ const result = {POLL}; return result === 'pending' ? false : result; }}",
                    timeout=max(1, (deadline - time.monotonic()) * 1000)).json_value()
                if result.startswith('click:'):
                    page.mouse.click(*json.loads(result[6:]))
                elif result.startswith('pointer:'):
                    for action in input_actions(result, deadline):
                        if 'button' in action:
                            send = page.mouse.down if action['down'] else page.mouse.up
                            send()
                        else:
                            page.mouse.move(action['x'], action['y'])
                elif result.startswith('actions:'):
                    for action in input_actions(result, deadline):
                        send = page.keyboard.down if action['down'] else page.keyboard.up
                        send(action['code'])
                elif not result.startswith('keys:'):
                    return decode_report(result)
                else:
                    for keys in re.findall(r'[ -~]+|[\ue003\ue004\ue007\ue017]', result[5:]):
                        if keys in ('\ue003', '\ue017'):
                            page.keyboard.press('Backspace' if keys == '\ue003' else 'Delete')
                        elif keys == '\ue004':
                            page.keyboard.press('Tab')
                        elif keys == '\ue007':
                            page.keyboard.press('NumpadEnter')
                        else:
                            page.keyboard.type(keys)
                page.evaluate(ACK)
            raise TimeoutError('testharness completion exceeded page budget')
        except PlaywrightTimeout as error:
            raise TimeoutError(str(error)) from error
        except Error as error:
            raise RuntimeError(str(error)) from error


def report(name, result):
    counts = Counter(status for status, _, _ in result['tests'])
    harness = result['status']
    minimum = PAGE_MINIMUMS.get(name, 1)
    subset = re.search(r'\?(\d+)-(\d+)$', name)
    if harness == 'Timeout' or counts['Timeout']:
        outcome = 'TIMEOUT'
    elif harness != 'OK' or not counts:
        outcome = 'ERROR'
    elif result.get('scriptError'):
        result['message'] = f"Failed to load required script: {result['scriptError']}"
        outcome = 'ERROR'
    elif subset and len(result['tests']) != int(subset[2]) - int(subset[1]) + 1:
        print(f'Unexpected subtest count for range: {name}')
        outcome = 'ERROR'
    elif len(result['tests']) < minimum:
        outcome = 'ERROR'
        print(f'Incomplete report: expected at least {minimum} subtests for {name}')
    elif set(counts) - {'Pass'} == {'Optional Feature Unsupported'}:
        outcome = 'OPTIONAL'
    elif set(counts) != {'Pass'}:
        outcome = 'FAIL'
    else:
        outcome = 'PASS'
    print(outcome, name, f'harness={harness}', dict(counts), result.get('message') or '')
    if result.get('stack'):
        print(result['stack'])
    for status, title, message in result['tests']:
        if status != 'Pass':
            print(' ', status, title, message or '')
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    engines = parser.add_mutually_exclusive_group()
    engines.add_argument('--renderer', type=Path, default=RENDERER)
    engines.add_argument('--reference', choices=['chromium', 'webkit', 'firefox'],
                         help='run the same pages in a Playwright reference browser instead of RV8')
    parser.add_argument('pages', nargs='*', help='paths relative to WPT tests/')
    suites = parser.add_mutually_exclusive_group()
    suites.add_argument('--dom-nodes', action='store_true',
                        help='run dom/nodes HTML, XHTML, XML and SVG reporter pages and window scripts')
    suites.add_argument('--ranges', action='store_const', dest='selection', const=RANGE_MINIMUMS,
                        help='run pinned DOM Range and StaticRange pages, including both shadow modes')
    suites.add_argument('--selection', action='store_const', dest='selection', const=SELECTION_MINIMUMS,
                        help='run Selection range insertion, collapse, deletion and stringification pages')
    suites.add_argument('--dialogs', action='store_const', dest='selection', const=DIALOG_MINIMUMS,
                        help='run dialog open, close event, return value and synthetic Escape pages')
    suites.add_argument('--dialog-request-close', action='store_const', dest='selection', const=DIALOG_REQUEST_CLOSE_MINIMUMS,
                        help='run dialog requestClose cancel and close event pages')
    suites.add_argument('--templates', action='store_const', dest='selection', const=TEMPLATE_MINIMUMS,
                        help='run template cloning, content ownership, adoption and serialization pages')
    suites.add_argument('--cssom', action='store_const', dest='static_directory', const='css/cssom',
                        help='run top-level static HTTP css/cssom testharness pages and window scripts')
    suites.add_argument('--cssom-view', action='store_const', dest='static_directory', const='css/cssom-view',
                        help='run top-level static HTTP CSSOM View testharness pages and window scripts')
    suites.add_argument('--animation-types', action='store_const', dest='selection',
                        const=ANIMATION_TYPE_MINIMUMS,
                        help='run per-property interpolation, addition and accumulation tests')
    suites.add_argument('--scroll-timelines', action='store_const', dest='static_directory',
                        const='scroll-animations/scroll-timelines',
                        help='run static HTTP scroll timeline testharness pages and window scripts')
    suites.add_argument('--view-timelines', action='store_const', dest='static_directory',
                        const='scroll-animations/view-timelines',
                        help='run static HTTP view timeline testharness pages and window scripts')
    suites.add_argument('--custom-elements', action='store_const', dest='static_directory', const='custom-elements',
                        help='run top-level static HTTP custom element testharness pages and window scripts')
    suites.add_argument('--registries', action='store_const', dest='static_directory', const='custom-elements/registries',
                        help='run static HTTP scoped custom element registry pages and window scripts')
    suites.add_argument('--shadow-dom', action='store_const', dest='static_directory', const='shadow-dom',
                        help='run top-level static HTTP shadow DOM testharness pages and window scripts')
    suites.add_argument('--events', action='store_const', dest='static_directory', const='dom/events',
                        help='run static HTTP DOM event testharness pages and window scripts')
    suites.add_argument('--handlers', action='store_const', dest='static_directory',
                        const='html/webappapis/scripting/events',
                        help='run static HTTP HTML event handler pages and window scripts')
    suites.add_argument('--webidl', action='store_true',
                        help='run static HTTP WebIDL ECMAScript binding pages and window .any.js tests')
    suites.add_argument('--window-names', action='store_const', dest='selection',
                        const=WINDOW_NAME_MINIMUMS,
                        help='run static HTML named and indexed Window access tests')
    suites.add_argument('--encoding', action='store_true',
                        help='run top-level encoding window .any.js tests including numeric subsets')
    suites.add_argument('--encoding-streams', action='store_const', dest='selection',
                        const=ENCODING_STREAM_MINIMUMS,
                        help='run encoding stream window tests for chunk conversion, errors and backpressure')
    suites.add_argument('--streams', action='store_const', dest='selection', const=STREAM_MINIMUMS,
                        help='run readable, byte, writable, transform and piping stream window tests')
    suites.add_argument('--structured-clone', action='store_const', dest='selection',
                        const=STRUCTURED_CLONE_MINIMUMS,
                        help='run static window structured clone, transfer, and failure-ordering tests')
    suites.add_argument('--offscreen', action='store_const', dest='selection', const=OFFSCREEN_MINIMUMS,
                        help='run OffscreenCanvas construction, contexts, resize and transfers')
    suites.add_argument('--messaging', action='store_true',
                        help='run webmessaging and message-channels window .any.js tests')
    suites.add_argument('--response', action='store_const', dest='selection', const=RESPONSE_MINIMUMS,
                        help='run Fetch Response window tests with static fixtures')
    suites.add_argument('--headers', action='store_const', dest='selection', const=HEADER_MINIMUMS,
                        help='run all Fetch Headers window tests with the pinned header echo fixture')
    suites.add_argument('--blob-urls', action='store_const', dest='selection', const=BLOB_URL_MINIMUMS,
                        help='run Blob URL formatting, Fetch ranges, and Fetch and XHR lifetime tests')
    suites.add_argument('--workers', action='store_const', dest='selection', const=WORKER_MINIMUMS,
                        help='run dedicated worker FormData, Blob URL, messaging, imports, structured clone and close tests')
    suites.add_argument('--worker-microtasks', action='store_const', dest='selection',
                        const=WORKER_MICROTASK_MINIMUMS,
                        help='run queueMicrotask ordering and exception tests in dedicated workers')
    suites.add_argument('--timers', action='store_const', dest='selection', const=TIMER_MINIMUMS,
                        help='run timeout and interval cancellation tests in windows and dedicated workers')
    suites.add_argument('--indexeddb', action='store_const', dest='selection', const=INDEXEDDB_MINIMUMS,
                        help='run key conversion, transaction timing and cloning with --features experimental-indexeddb')
    suites.add_argument('--imports', action='store_const', dest='selection', const=IMPORT_MINIMUMS,
                        help='run dynamic module resolution, timing, failure and worker tests')
    suites.add_argument('--module-metadata', action='store_const', dest='selection', const=MODULE_METADATA_MINIMUMS,
                        help='run import.meta and top-level await tests in documents and workers')
    suites.add_argument('--module-graphs', action='store_const', dest='selection', const=MODULE_GRAPH_MINIMUMS,
                        help='run cyclic module, single evaluation and graph error tests')
    suites.add_argument('--json-modules', action='store_const', dest='selection', const=JSON_MODULE_MINIMUMS,
                        help='run JSON module parsing, MIME, encoding and module map tests')
    suites.add_argument('--css-modules', action='store_const', dest='selection', const=CSS_MODULE_MINIMUMS,
                        help='run CSS module parsing, adoption, MIME, encoding, integrity and URL tests')
    suites.add_argument('--import-maps', action='store_const', dest='selection', const=IMPORT_MAP_MINIMUMS,
                        help='run pinned static import map, merging, module map key, integrity and CSP tests')
    suites.add_argument('--search-params', action='store_const', dest='selection', const=SEARCH_PARAMS_MINIMUMS,
                        help='run URLSearchParams window tests and URL integration')
    suites.add_argument('--urls', action='store_const', dest='selection', const=URL_MINIMUMS,
                        help='run URL parsing, origin, setter and serialization tests')
    suites.add_argument('--reflection', action='store_const', dest='selection', const=REFLECTION_MINIMUMS,
                        help='run the split HTML attribute reflection suites')
    suites.add_argument('--image-decode', action='store_const', dest='selection', const=IMAGE_DECODE_MINIMUMS,
                        help='run HTML image decode, source changes, picture and attachment tests')
    suites.add_argument('--lazy-images', action='store_const', dest='selection', const=LAZY_IMAGE_MINIMUMS,
                        help='run static image loading, deferral and resumption tests')
    suites.add_argument('--speculative', action='store_const', dest='selection', const=SPECULATIVE_MINIMUMS,
                        help='check speculative fetches during parser-blocking scripts')
    suites.add_argument('--collections', action='store_const', dest='selection', const=COLLECTION_MINIMUMS,
                        help='run static DOM collection, NodeList and dataset window testharness pages')
    suites.add_argument('--storage-properties', action='store_const', dest='selection', const=STORAGE_PROPERTY_MINIMUMS,
                        help='run Web Storage property access tests for localStorage and sessionStorage')
    suites.add_argument('--inputs', action='store_const', dest='selection', const=INPUT_MINIMUMS,
                        help='run input type, date, validity, reset, selection and FileList tests')
    suites.add_argument('--typed-inputs', action='store_const', dest='selection', const=TYPED_INPUT_MINIMUMS,
                        help='run form and editing tests that send text, Tab, Enter, Backspace or Delete')
    suites.add_argument('--user-validity', action='store_const', dest='selection', const=USER_VALIDITY_MINIMUMS,
                        help='run :user-valid and :user-invalid tests with real clicks and keys')
    parser.add_argument('--timeout', type=int, help='override page budget (default 20s, 120s for long WPT pages)')
    parser.add_argument('--max-rss-mib', type=int, help='sampled RV8 renderer RSS budget (default 768 MiB)')
    parser.add_argument('--report', type=Path, help='write JSON for compare_wpt.py, including passing subtests')
    args = parser.parse_args()
    if args.timeout is not None and args.timeout <= 0:
        parser.error('timeout must be positive')
    if args.max_rss_mib is not None and (args.reference or args.max_rss_mib <= 0):
        parser.error('--max-rss-mib requires RV8 and a positive budget')
    discover = args.dom_nodes or args.webidl or args.encoding or args.static_directory
    if args.pages and (args.selection or args.messaging or discover):
        parser.error('choose a suite or individual pages')
    if not args.pages and args.selection is None and not args.messaging and not discover:
        args.selection = SMOKE_MINIMUMS
    if args.selection is not None:
        if not args.selection:
            parser.error('empty pinned WPT suite')
        # Only generated JS wrappers expand variants below. Static pages need
        # each pinned query string, even when several share the same file.
        for page in args.selection:
            path = page.partition('?')[0]
            if path.endswith(('.any.html', '.window.html')) and not local_file(path):
                page = path
            args.pages.append(page)
        args.pages = list(dict.fromkeys(args.pages))
    elif args.messaging:
        for directory in ('webmessaging', 'webmessaging/message-channels'):
            scripts = sorted(p for p in (WPT / directory).glob('*.any.js') if '.https.' not in p.name)
            if not scripts:
                parser.error(f'no {directory} tests found; check the Servo submodule')
            args.pages.extend(str(p.relative_to(WPT).with_suffix('.html')) for p in scripts)
    elif discover:
        directory = 'dom/nodes' if args.dom_nodes else 'webidl/ecmascript-binding'
        if args.encoding:
            directory = 'encoding'
        elif args.static_directory:
            directory = args.static_directory
        scripts = ('.any.js', '.window.js') if args.static_directory or args.dom_nodes else ('.any.js',)
        documents = DOCUMENT_SUFFIXES if args.dom_nodes else ('.html',)
        for path in sorted((WPT / directory).glob('*')):
            if not args.dom_nodes and '.https.' in path.name:
                continue
            if args.static_directory and ('.sub.' in path.name or '-manual.' in path.name):
                continue
            if path.name.endswith(scripts):
                args.pages.append(str(path.relative_to(WPT).with_suffix('.html')))
            elif not args.encoding and path.suffix in documents and b'testharnessreport.js' in path.read_bytes():
                args.pages.append(str(path.relative_to(WPT)))
        if not args.pages:
            parser.error(f'no {directory} tests found; check the Servo submodule')
    generated = {'resources/testharnessreport.js': REPORT, 'resources/testdriver-vendor.js': INPUT_DRIVER}
    generated_headers = {}
    pages = []
    for page in args.pages:
        if page.endswith('.worker.html') and page in PAGE_MINIMUMS:
            # Only pinned classic workers with static local scripts.
            worker = page.removesuffix('.html') + '.js'
            script = page.removesuffix('.worker.html') + '.js' if page.endswith('.any.worker.html') else worker
            if not local_file(script):
                parser.error(f'missing worker test: {script}')
            title = ''
            imports = []
            for key, value in script_metadata(script):
                if key == 'title':
                    title = f'<title>{escape(value)}</title>'
                    continue
                if script == worker:
                    parser.error(f'{script}: unsupported worker META {key}={value}')
                if key == 'script':
                    try:
                        dependency = script_dependency(script, value)
                    except ValueError as error:
                        parser.error(str(error))
                    imports.append(f'importScripts({json.dumps(dependency)});')
                    continue
                if key != 'global':
                    parser.error(f'{script}: unsupported worker META {key}={value}')
                if value and {'worker', 'dedicatedworker'}.isdisjoint(map(str.strip, value.split(','))):
                    parser.error(f'{script} does not target dedicated workers')
            generated[page] = f'''<!doctype html><meta charset=utf-8>{title}
<script src="/resources/testharness.js"></script>
<script src="/resources/testharnessreport.js"></script>
<div id=log></div><script>fetch_tests_from_worker(new Worker("/{worker}"));</script>'''.encode()
            # Standalone .worker.js scripts import the harness and call done themselves.
            if script != worker:
                generated[worker] = f'''self.GLOBAL = {{isWindow: () => false, isWorker: () => true, isShadowRealm: () => false}};
importScripts("/resources/testharness.js");
{''.join(imports)}
importScripts("/{script}");
done();'''.encode()
            pages.append(page)
            continue
        if page.endswith(('.any.html', '.window.html')) and not local_file(page):
            script = page.removesuffix('.html') + '.js'
            if not Path(page).is_absolute() and local_file(script):
                try:
                    generated[page], variants = window_page(script)
                    # WrapperHandler sets fields; FileHandler appends them.
                    generated_headers[page] = list({key.lower(): (key, value)
                                                    for key, value in static_headers(script)}.values())
                    pages.extend(page + variant for variant in variants or [''])
                except ValueError as error:
                    parser.error(str(error))
                continue
        path = page.partition('?')[0]
        if Path(path).is_absolute() or not path.endswith(DOCUMENT_SUFFIXES) or not local_file(path):
            parser.error(f'expected a local WPT HTML, XHTML, XML or SVG file or .any.html/.window.html URL: {page}')
        try:
            generated_headers[path] = static_headers(path)
        except ValueError as error:
            parser.error(str(error))
        pages.append(page)
    if args.selection is not None and sorted(pages) != sorted(args.selection):
        parser.error('URL variants differ from the pinned WPT suite')
    totals = Counter()
    subtests = Counter()
    records = []
    with ExitStack() as stack, WPTServer(('127.0.0.1', 0), Handler) as server:
        if args.reference:
            from playwright.sync_api import sync_playwright

            driver = stack.enter_context(sync_playwright())
            browser = stack.enter_context(getattr(driver, args.reference).launch(headless=True))
            print(args.reference, browser.version)
        else:
            # Keep the localhost origin but connect to the fixture's actual listener.
            # An IPv6 attempt can connect to itself when ephemeral ports coincide.
            hosts = Path(stack.enter_context(TemporaryDirectory())) / 'hosts'
            hosts.write_text(f'{server.server_address[0]} localhost\n', encoding='ascii')
        server.generated = generated
        server.generated_headers = generated_headers
        server.module_keys = set()
        server.css_fetches = Counter()
        server.speculative_requests = {}
        server.stash_lock = threading.Lock()
        server.pipe_tokenizer = runpy.run_path(str(WPT / 'tools/wptserve/wptserve/pipes.py'))['PipeTokenizer']
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for page in pages:
            try:
                # Preserve query separators and literal commas used by variant scripts.
                url = f'http://localhost:{server.server_port}/{quote(page, safe="/?=()|,&")}'
                preload = re.fullmatch(SPECULATIVE + r'generated/page-load/([^/]+)\.tentative\.html', urlsplit(page).path)
                server.preload_log = [] if preload else None
                subgraph = page == SCRIPT_ELEMENT + 'module/import-subgraph-404.html'
                server.subgraph_log = queue.Queue() if subgraph else None
                expected = WORKER_RESPONSES.get(page)
                server.worker_log = [] if expected else None
                if preload:
                    with server.stash_lock:
                        server.speculative_requests.clear()
                timeout = args.timeout or default_timeout(page, generated)
                if args.reference:
                    result = run_reference(url, timeout, browser)
                else:
                    result = run(url, timeout, args.renderer, args.max_rss_mib or 768, hosts)
                if (preload or subgraph or expected) and result['status'] == 'OK' and result['tests'] and all(
                        status == 'Pass' for status, _, _ in result['tests']):
                    if preload:
                        server.check_preload(preload[1])
                    elif subgraph:
                        server.check_subgraph()
                    else:
                        actual = {(path, code) for path, code in server.worker_log if path in expected}
                        if actual != set(expected.items()):
                            raise RuntimeError(f'Incomplete or invalid worker responses: {server.worker_log}')
                outcome = report(page, result)
                subtests.update(status for status, _, _ in result['tests'])
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
                outcome = 'TIMEOUT' if isinstance(error, TimeoutError) else 'ERROR'
                result = {'status': None, 'message': str(error), 'tests': []}
                print(outcome, page, error)
            if args.report:
                records.append(dict(page=page, outcome=outcome, harness=result['status'],
                                    message=result.get('message'),
                                    tests=[[title, status] for status, title, _ in result['tests']]))
            totals[outcome] += 1
        server.shutdown()
    print('Reported subtests:', dict(subtests))
    print('Pages:', dict(totals))
    if args.report:
        args.report.write_text(json.dumps(records) + '\n', encoding='utf-8')
    return int(totals['PASS'] != len(pages))


if __name__ == '__main__':
    raise SystemExit(main())
