from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from shelfside.model import (
    MAX_TEXT_CHARS,
    AppState,
    Item,
    Shelf,
    Store,
    StoreError,
    StoreTooNew,
    StoreUnavailable,
    ValidationError,
    export_text,
)


def make_file_item(path: Path, name: str | None = None) -> Item:
    from shelfside.dnd import make_file_item as make

    return make(str(path), name=name)


def test_store_round_trip_and_modes(tmp_path):
    path = tmp_path / "data" / "shelfside.json"
    store = Store(path)
    store.load()
    shelf = store.create_shelf("Work", color="green", pinned=True)
    source = tmp_path / "a file.txt"
    source.write_text("hello")
    file_item = make_file_item(source)
    uri_item = Item.create("uri", name="Example", uri="https://example.com/x")
    text_item = Item.create("text", name="Note", text="remember this")
    assert store.add_item(shelf.id, file_item)[1] is True
    assert store.add_item(shelf.id, uri_item)[1] is True
    assert store.add_item(shelf.id, text_item)[1] is True
    store.save()

    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    loaded = Store(path).load()
    assert [s.name for s in loaded.shelves] == ["Work"]
    loaded_shelf = loaded.shelves[0]
    assert loaded_shelf.color == "green"
    assert loaded_shelf.pinned is True
    assert [item.kind for item in loaded_shelf.items] == ["file", "uri", "text"]
    assert loaded_shelf.items[0].path == str(source)
    assert loaded_shelf.items[2].text == "remember this"


def test_atomic_write_failure_preserves_old_store_and_cleans_temp(
    tmp_path, monkeypatch
):
    path = tmp_path / "shelfside.json"
    store = Store(path)
    store.create_shelf("One")
    store.save()
    before = path.read_bytes()
    store.create_shelf("Two")

    def fail_replace(*_args, **_kwargs):
        raise OSError("simulated rename failure")

    monkeypatch.setattr("shelfside.model.os.replace", fail_replace)
    with pytest.raises(StoreError):
        store.save()
    assert path.read_bytes() == before
    assert list(path.parent.glob("*.tmp")) == []


def test_corrupt_json_is_quarantined_with_collision_free_names(tmp_path):
    path = tmp_path / "shelfside.json"
    path.write_text("{not json", encoding="utf-8")
    store = Store(path).load()
    assert store.recovery_message is not None
    assert not path.exists()
    backups = sorted(path.parent.glob("shelfside.json.corrupt-*"))
    assert len(backups) == 1

    path.write_text('{"schema_version": 1, "shelves": "bad"}', encoding="utf-8")
    store2 = Store(path).load()
    assert store2.recovery_message is not None
    backups2 = sorted(path.parent.glob("shelfside.json.corrupt-*"))
    assert len(backups2) == 2
    assert len({p.name for p in backups2}) == 2


def test_too_new_store_is_preserved_and_read_only(tmp_path):
    path = tmp_path / "shelfside.json"
    original = json.dumps({"schema_version": 999, "shelves": []})
    path.write_text(original, encoding="utf-8")
    store = Store(path)
    with pytest.raises(StoreTooNew):
        store.load()
    assert store.read_only is True
    assert path.read_text(encoding="utf-8") == original
    with pytest.raises(StoreUnavailable):
        store.save()
    assert list(path.parent.glob("*.corrupt-*")) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file mode checks")
def test_unreadable_store_is_not_quarantined_or_overwritten(tmp_path):
    path = tmp_path / "shelfside.json"
    original = '{"schema_version": 1, "shelves": []}'
    path.write_text(original, encoding="utf-8")
    path.chmod(0)
    try:
        store = Store(path)
        with pytest.raises(StoreUnavailable):
            store.load()
        assert store.read_only is True
        with pytest.raises(StoreUnavailable):
            store.save()
        assert list(path.parent.glob("*.corrupt-*")) == []
    finally:
        path.chmod(0o600)
    assert path.read_text(encoding="utf-8") == original


def test_unversioned_store_migrates_to_current_schema(tmp_path):
    path = tmp_path / "shelfside.json"
    path.write_text(
        json.dumps(
            {
                "shelves": [
                    {
                        "id": "old-shelf",
                        "name": "Old",
                        "items": [
                            {
                                "id": "old-item",
                                "kind": "text",
                                "name": "Note",
                                "text": "from v0",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    store = Store(path).load()
    assert store.shelves[0].name == "Old"
    assert store.shelves[0].items[0].text == "from v0"
    store.save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == 1


def test_bare_list_store_migrates(tmp_path):
    path = tmp_path / "shelfside.json"
    path.write_text("[]", encoding="utf-8")
    store = Store(path).load()
    assert store.shelves == []
    assert store.recovery_message is None


def test_text_and_item_bounds(tmp_path, monkeypatch):
    store = Store(tmp_path / "shelfside.json")
    shelf = store.create_shelf("Bounded")
    with pytest.raises(ValidationError):
        store.add_item(
            shelf.id,
            Item.create("text", name="huge", text="x" * (MAX_TEXT_CHARS + 1)),
        )
    monkeypatch.setattr("shelfside.model.MAX_ITEMS_PER_SHELF", 2)
    store.add_item(shelf.id, Item.create("text", name="a", text="a"))
    store.add_item(shelf.id, Item.create("text", name="b", text="b"))
    with pytest.raises(ValidationError):
        store.add_item(shelf.id, Item.create("text", name="c", text="c"))


def test_dedupe_remove_and_clear_missing(tmp_path):
    store = Store(tmp_path / "shelfside.json")
    shelf = store.create_shelf("Shelf")
    source = tmp_path / "source.txt"
    source.write_text("data")
    item = make_file_item(source)
    assert store.add_item(shelf.id, item)[1] is True
    assert store.add_item(shelf.id, make_file_item(source))[1] is False
    text = Item.create("text", name="t", text="same")
    assert store.add_item(shelf.id, text)[1] is True
    assert store.add_item(shelf.id, Item.create("text", name="t2", text="same"))[1] is False
    assert len(shelf.items) == 2

    source.unlink()
    assert [i.id for i in store.missing_items(shelf.id)] == [item.id]
    assert store.clear_missing(shelf.id) == 1
    assert [i.id for i in shelf.items] == [text.id]
    assert store.remove_items(shelf.id, [text.id]) == 1
    assert shelf.items == []


def test_duplicate_shelf_names_are_ambiguous_for_cli(tmp_path):
    store = Store(tmp_path / "shelfside.json")
    first = Shelf.create("Duplicate")
    second = Shelf.create("Duplicate")
    store.shelves.extend([first, second])
    assert store.resolve_shelf(first.id) is first
    with pytest.raises(Exception) as excinfo:
        store.resolve_shelf("Duplicate")
    assert "ambiguous" in str(excinfo.value)


def test_export_text_format():
    file_item = Item.create(
        "file", name="a", uri="file:///tmp/a%20b.txt"
    )
    uri_item = Item.create("uri", name="u", uri="https://example.com/x")
    text_item = Item.create("text", name="t", text="hello\nworld")
    assert export_text([file_item, uri_item, text_item]) == (
        "file:///tmp/a%20b.txt\nhttps://example.com/x\nhello\nworld\n"
    )
    assert export_text([]) == ""


def test_state_round_trip_and_corrupt_fallback(tmp_path):
    path = tmp_path / "state.json"
    state = AppState.load(path)
    assert state.width == 940
    state.last_shelf_id = "abc"
    state.width = 800
    state.height = 500
    state.maximized = True
    state.save()
    loaded = AppState.load(path)
    assert loaded.last_shelf_id == "abc"
    assert (loaded.width, loaded.height, loaded.maximized) == (800, 500, True)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    path.write_text("not json", encoding="utf-8")
    fallback = AppState.load(path)
    assert fallback.last_shelf_id is None
    assert fallback.width == 940


def test_store_load_missing_file_is_empty(tmp_path):
    store = Store(tmp_path / "does-not-exist.json").load()
    assert store.shelves == []
    assert store.recovery_message is None
    assert store.read_only is False