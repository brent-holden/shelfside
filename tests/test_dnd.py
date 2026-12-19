from __future__ import annotations

from pathlib import Path

import pytest

from shelfside.dnd import (
    build_content_provider,
    build_drag_payload,
    escape_uri_for_uri_list,
    items_from_uri_list,
    make_file_item,
    make_text_item,
    make_uri_item,
    normalize_local_path,
    parse_drop_payload,
    provider_for_items,
)
from shelfside.model import Item, ValidationError


def test_normalize_local_path_rejects_control_characters(tmp_path):
    assert normalize_local_path(str(tmp_path / "a")) == str(tmp_path / "a")
    with pytest.raises(ValidationError):
        normalize_local_path("bad\x00path")
    with pytest.raises(ValidationError):
        normalize_local_path("bad\npath")
    with pytest.raises(ValidationError):
        normalize_local_path("")


def test_file_item_uri_escaping_round_trip(tmp_path):
    path = tmp_path / "a b#c?.txt"
    path.write_text("x")
    item = make_file_item(str(path))
    assert item.kind == "file"
    assert item.uri.startswith("file://")
    assert " " not in item.uri
    assert item.path == str(path)


def test_uri_items_only_allow_web_urls():
    item = make_uri_item("https://example.com/a?b=c")
    assert item.kind == "uri"
    assert item.uri == "https://example.com/a?b=c"
    with pytest.raises(ValidationError):
        make_uri_item("javascript:alert(1)")
    with pytest.raises(ValidationError):
        make_uri_item("data:text/plain,hello")
    with pytest.raises(ValidationError):
        make_uri_item("not a uri")


def test_file_uri_is_converted_to_file_item(tmp_path):
    path = tmp_path / "x.txt"
    path.write_text("x")
    item = make_uri_item(path.as_uri())
    assert item.kind == "file"
    assert item.path == str(path)


def test_uri_list_parsing_with_comments_and_unsafe_schemes(tmp_path):
    path = tmp_path / "a b.txt"
    path.write_text("x")
    uri = path.as_uri()
    text = f"# comment\r\n{uri}\r\nhttps://example.com/page\r\njavascript:alert(1)\r\n"
    result = items_from_uri_list(text)
    assert [item.kind for item in result.items] == ["file", "uri", "text"]
    assert result.items[0].path == str(path)
    assert result.items[1].uri == "https://example.com/page"
    assert result.items[2].text == "javascript:alert(1)"
    assert result.warnings


def test_text_drop_parsing_and_bounds():
    result = parse_drop_payload("text/plain;charset=utf-8", "héllo".encode())
    assert result.items[0].kind == "text"
    assert result.items[0].text == "héllo"
    with pytest.raises(ValidationError):
        parse_drop_payload("text/plain", b"   ")
    with pytest.raises(ValidationError):
        parse_drop_payload("image/png", b"\x89PNG")


def test_drag_payload_mixed_precedence(tmp_path):
    source = tmp_path / "file.txt"
    source.write_text("data")
    file_item = make_file_item(str(source))
    uri_item = make_uri_item("https://example.com/a")
    text_item = make_text_item("some text")
    payload = build_drag_payload([file_item, uri_item, text_item])
    assert len(payload.files) == 1
    assert payload.uris == [file_item.uri, "https://example.com/a"]
    # Text and web URIs take precedence; the file URI is only a fallback
    # when there is no text/URL content.
    assert payload.text == "https://example.com/a\nsome text"


def test_drag_payload_file_only_falls_back_to_uri_text(tmp_path):
    source = tmp_path / "file.txt"
    source.write_text("data")
    file_item = make_file_item(str(source))
    payload = build_drag_payload([file_item])
    assert payload.text == file_item.uri


def test_missing_files_are_omitted_from_drag_payload(tmp_path):
    missing = Item.create(
        "file", name="gone", uri=(tmp_path / "gone").as_uri()
    )
    payload = build_drag_payload([missing])
    assert payload.is_empty
    assert payload.skipped == ["gone"]
    assert provider_for_items([missing]) is None


def test_drag_provider_offers_filelist_and_explicit_uri_list(tmp_path):
    source = tmp_path / "a b.txt"
    source.write_text("data")
    items = [make_file_item(str(source)), make_uri_item("https://example.com")]
    provider = provider_for_items(items)
    assert provider is not None
    formats = provider.ref_formats().to_string()
    assert "GdkFileList" in formats
    assert "text/uri-list" in formats
    assert "text/plain" in formats


def test_text_only_provider_has_no_filelist():
    provider = build_content_provider(build_drag_payload([make_text_item("hello")]))
    assert provider is not None
    formats = provider.ref_formats().to_string()
    assert "GdkFileList" not in formats
    assert "text/plain" in formats


def test_uri_list_escaping():
    assert escape_uri_for_uri_list("https://example.com/a b") == (
        "https://example.com/a%20b"
    )
    assert escape_uri_for_uri_list("https://example.com/ü") == (
        "https://example.com/%C3%BC"
    )
    assert escape_uri_for_uri_list("https://example.com/a%20b") == (
        "https://example.com/a%20b"
    )