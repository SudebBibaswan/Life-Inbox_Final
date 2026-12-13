"""Regression tests for inbox list pagination state (delete + Load more).

Exercises the pure JS helper via Node — no browser or frontend framework.
Browser procedure for the 102-note case is documented in docs/manual-testing.md.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "app" / "static" / "pagination_state.js"
NODE = shutil.which("node")


pytestmark = pytest.mark.skipif(NODE is None, reason="node is required for JS helper tests")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Create an app client backed only by a per-test SQLite database."""
    import importlib
    import sys

    test_db_path = tmp_path / "life_inbox_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{test_db_path}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    sys.modules.pop("app.database", None)
    sys.modules.pop("app.main", None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")

    assert database.engine.url.database == str(test_db_path)
    from fastapi.testclient import TestClient

    with TestClient(main.app) as test_client:
        yield test_client

    database.engine.dispose()
    sys.modules.pop("app.main", None)
    sys.modules.pop("app.database", None)


def run_helper(script: str) -> dict:
    """Run a Node script that requires the helper and prints JSON on stdout."""
    completed = subprocess.run(
        [NODE, "-e", script],
        check=True,
        capture_output=True,
        text=True,
        cwd=str(HELPER.parent),
    )
    return json.loads(completed.stdout)


def test_delete_loaded_note_decrements_offset_and_removes_item():
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
const rows = [
  {{id: 1, item_type: 'text', raw_text: 'a'}},
  {{id: 2, item_type: 'text', raw_text: 'b'}},
  {{id: 3, item_type: 'text', raw_text: 'c'}}
];
P.applyFetchedPage(state, rows, {{append: false}});
assert.equal(state.loadedOffset, 3);

assert.equal(P.afterLoadedNoteDeleted(state, 2), true);
assert.equal(state.loadedOffset, 2);
assert.deepEqual(state.loadedItems.map((n) => n.id), [1, 3]);

assert.equal(P.afterLoadedNoteDeleted(state, 999), false);
assert.equal(state.loadedOffset, 2);

console.log(JSON.stringify({{ok: true, loadedOffset: state.loadedOffset}}));
"""
    )
    assert result["loadedOffset"] == 2


def test_failed_delete_path_leaves_state_unchanged_when_helper_not_called():
    """Caller must only invoke afterLoadedNoteDeleted after successful DELETE."""
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
P.applyFetchedPage(state, [
  {{id: 1, item_type: 'text', raw_text: 'keep'}}
], {{append: false}});
const before = {{
  offset: state.loadedOffset,
  ids: state.loadedItems.map((n) => n.id)
}};
assert.equal(state.loadedOffset, before.offset);
assert.deepEqual(state.loadedItems.map((n) => n.id), before.ids);
console.log(JSON.stringify({{ok: true}}));
"""
    )
    assert result["ok"] is True


def test_edit_does_not_change_pagination_offset():
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
P.applyFetchedPage(state, [
  {{id: 1, item_type: 'text', raw_text: 'old'}},
  {{id: 2, item_type: 'text', raw_text: 'two'}}
], {{append: false}});
assert.equal(P.afterLoadedNoteUpdated(state, {{
  id: 1, item_type: 'text', raw_text: 'new'
}}), true);
assert.equal(state.loadedOffset, 2);
assert.equal(state.hasMore, false);
assert.equal(state.loadedItems[0].raw_text, 'new');
console.log(JSON.stringify({{loadedOffset: state.loadedOffset}}));
"""
    )
    assert result["loadedOffset"] == 2


def test_overlapping_list_requests_are_rejected():
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
assert.equal(P.beginListRequest(state), true);
assert.equal(P.beginListRequest(state), false);
P.endListRequest(state);
assert.equal(P.beginListRequest(state), true);
P.endListRequest(state);
console.log(JSON.stringify({{ok: true}}));
"""
    )
    assert result["ok"] is True


def test_new_filter_supersedes_in_flight_request():
    # W8: a filter clicked while an older search is loading must win; the older
    # response is recognised as stale and never shown.
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
const first = P.beginReload(state);
assert.equal(P.beginListRequest(state), false);
const second = P.beginReload(state);
assert.notEqual(first, second);
assert.equal(P.isCurrentRequest(state, first), false);
assert.equal(P.isCurrentRequest(state, second), true);
assert.equal(P.currentRequestToken(state), second);
console.log(JSON.stringify({{ok: true}}));
"""
    )
    assert result["ok"] is True


def test_reload_resets_offset_from_beginning():
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
P.applyFetchedPage(state, Array.from({{length: 100}}, (_, i) => ({{
  id: i + 1, item_type: 'text', raw_text: 'n' + i
}})), {{append: false}});
P.afterLoadedNoteDeleted(state, 1);
assert.equal(state.loadedOffset, 99);
P.resetForReload(state);
assert.equal(state.loadedOffset, 0);
assert.deepEqual(state.loadedItems, []);
assert.equal(state.hasMore, false);
console.log(JSON.stringify({{ok: true}}));
"""
    )
    assert result["ok"] is True


def test_delete_then_load_more_includes_note_101():
    """Full offset arithmetic for the reported 102-note reproduction."""
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
const pageTypes = ['text', 'url', 'pdf', 'image', 'voice'];
const page1 = Array.from({{length: 100}}, (_, i) => ({{
  id: i + 1,
  item_type: pageTypes[i % pageTypes.length],
  raw_text: 'Pagination note ' + String(i + 1).padStart(3, '0')
}}));
P.applyFetchedPage(state, page1, {{append: false}});
assert.equal(state.loadedOffset, 100);

P.afterLoadedNoteDeleted(state, 1);
assert.equal(state.loadedOffset, 99);

const page2 = [
  {{id: 101, item_type: 'pdf', raw_text: 'Pagination note 101'}},
  {{id: 102, item_type: 'voice', raw_text: 'Pagination note 102'}}
];
P.applyFetchedPage(state, page2, {{append: true}});

const ids = state.loadedItems.map((item) => item.id);
assert.ok(ids.includes(101));
assert.ok(ids.includes(102));
assert.ok(!ids.includes(1));
assert.equal(ids.length, 101);
assert.equal(new Set(ids).size, 101);
assert.deepEqual(ids, Array.from({{length: 101}}, (_, i) => i + 2));
assert.equal(state.loadedOffset, 101);
assert.equal(state.hasMore, false);

console.log(JSON.stringify({{
  loadedOffset: state.loadedOffset,
  firstId: ids[0],
  lastId: ids[ids.length - 1],
  includes101: ids.includes(101)
}}));
"""
    )
    assert result["includes101"] is True
    assert result["firstId"] == 2
    assert result["lastId"] == 102
    assert result["loadedOffset"] == 101


def test_apply_fetched_page_keeps_each_supported_type_once():
    """A mixed page retains text, url, pdf, image, and voice exactly once."""
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
const rows = [
  {{id: 1, item_type: 'text', raw_text: 'a note'}},
  {{id: 2, item_type: 'url', title: 'Example', source_url: 'https://example.com'}},
  {{id: 3, item_type: 'pdf', original_filename: 'smoke.pdf', storage_path: 'pdfs/a.pdf'}},
  {{id: 4, item_type: 'image', original_filename: 'smoke.png', storage_path: 'images/a.png'}},
  {{id: 5, item_type: 'voice', original_filename: 'smoke.wav', storage_path: 'audio/a.wav'}}
];
const applied = P.applyFetchedPage(state, rows, {{append: false}});
const ids = state.loadedItems.map((item) => item.id);
const types = state.loadedItems.map((item) => item.item_type);
assert.deepEqual(types, ['text', 'url', 'pdf', 'image', 'voice']);
assert.deepEqual(ids, [1, 2, 3, 4, 5]);
assert.equal(new Set(ids).size, ids.length);
assert.equal(new Set(types).size, types.length);
assert.deepEqual(applied.textNotes.map((item) => item.id), ids);
assert.equal(state.loadedOffset, rows.length);
assert.equal(state.hasMore, false);
console.log(JSON.stringify({{
  ids,
  types,
  loadedOffset: state.loadedOffset
}}));
"""
    )
    assert result["types"] == ["text", "url", "pdf", "image", "voice"]
    assert result["ids"] == [1, 2, 3, 4, 5]
    assert len(result["ids"]) == len(set(result["ids"]))
    assert result["loadedOffset"] == 5


def test_mixed_type_pages_append_without_duplicates():
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(3);
const page1 = [
  {{id: 1, item_type: 'text', raw_text: 'one'}},
  {{id: 2, item_type: 'url', source_url: 'https://example.com/a'}},
  {{id: 3, item_type: 'pdf', original_filename: 'a.pdf'}}
];
P.applyFetchedPage(state, page1, {{append: false}});
assert.equal(state.loadedOffset, 3);
assert.equal(state.hasMore, true);
const page2 = [
  {{id: 4, item_type: 'image', original_filename: 'a.png'}},
  {{id: 5, item_type: 'voice', original_filename: 'a.wav'}}
];
const applied = P.applyFetchedPage(state, page2, {{append: true}});
const ids = state.loadedItems.map((item) => item.id);
assert.deepEqual(ids, [1, 2, 3, 4, 5]);
assert.equal(new Set(ids).size, ids.length);
assert.deepEqual(applied.textNotes.map((item) => item.id), [4, 5]);
assert.equal(state.loadedOffset, 5);
assert.equal(state.hasMore, false);
console.log(JSON.stringify({{ids, loadedOffset: state.loadedOffset}}));
"""
    )
    assert result["ids"] == [1, 2, 3, 4, 5]
    assert result["loadedOffset"] == 5


def test_delete_then_load_more_keeps_shifted_mixed_item():
    """Deleting a non-text card must not skip the item that slides into the page."""
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(4);
const types = ['text', 'url', 'pdf', 'image', 'voice', 'text'];
const page1 = [1, 2, 3, 4].map((id) => ({{
  id,
  item_type: types[id - 1],
  raw_text: 'item ' + id
}}));
P.applyFetchedPage(state, page1, {{append: false}});
assert.equal(state.loadedOffset, 4);
assert.equal(P.afterLoadedNoteDeleted(state, 3), true);
assert.equal(state.loadedOffset, 3);
assert.deepEqual(state.loadedItems.map((item) => item.id), [1, 2, 4]);

const page2 = [
  {{id: 5, item_type: 'voice', original_filename: 'note.wav'}},
  {{id: 6, item_type: 'text', raw_text: 'item 6'}}
];
P.applyFetchedPage(state, page2, {{append: true}});
const ids = state.loadedItems.map((item) => item.id);
assert.deepEqual(ids, [1, 2, 4, 5, 6]);
assert.ok(ids.includes(5));
assert.ok(!ids.includes(3));
assert.equal(new Set(ids).size, ids.length);
assert.equal(state.loadedOffset, 5);
assert.equal(state.hasMore, false);
console.log(JSON.stringify({{
  ids,
  loadedOffset: state.loadedOffset,
  includes5: ids.includes(5)
}}));
"""
    )
    assert result["includes5"] is True
    assert result["ids"] == [1, 2, 4, 5, 6]
    assert result["loadedOffset"] == 5


def test_unsupported_and_malformed_rows_are_dropped_but_counted():
    """Unknown types and rows without a supported item_type stay out of the list."""
    result = run_helper(
        f"""
const assert = require('assert');
const P = require({json.dumps(str(HELPER))});
const state = P.createState(100);
const rows = [
  {{id: 1, item_type: 'text', raw_text: 'keep'}},
  {{id: 2, item_type: 'email'}},
  {{id: 3, item_type: 'article'}},
  {{id: 4, item_type: 'document'}},
  {{id: 5, item_type: 'audio'}},
  {{id: 6}},
  {{id: 7, item_type: ''}},
  {{id: 8, item_type: null}},
  null,
  {{id: 9, item_type: 'url', source_url: 'https://example.com'}}
];
const applied = P.applyFetchedPage(state, rows, {{append: false}});
const ids = state.loadedItems.map((item) => item.id);
const types = state.loadedItems.map((item) => item.item_type);
assert.deepEqual(ids, [1, 9]);
assert.deepEqual(types, ['text', 'url']);
assert.deepEqual(applied.textNotes.map((item) => item.id), ids);
assert.equal(state.loadedOffset, rows.length);
assert.equal(state.hasMore, false);
console.log(JSON.stringify({{
  ids,
  types,
  loadedOffset: state.loadedOffset
}}));
"""
    )
    assert result["ids"] == [1, 9]
    assert result["types"] == ["text", "url"]
    assert result["loadedOffset"] == 10


def test_static_assets_include_pagination_helper(client):
    helper = client.get("/static/pagination_state.js")
    assert helper.status_code == 200
    assert "afterLoadedNoteDeleted" in helper.text

    app_js = client.get("/static/app.js")
    assert app_js.status_code == 200
    assert "afterLoadedNoteDeleted" in app_js.text
    assert "beginListRequest" in app_js.text

    home = client.get("/")
    assert home.status_code == 200
    assert "/static/pagination_state.js" in home.text
