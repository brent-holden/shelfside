from __future__ import annotations

import os
import stat
import zipfile
from pathlib import Path

import pytest

from shelfside.actions import (
    ActionError,
    DestinationExists,
    ZipCancelled,
    ZipError,
    create_zip,
    export_text_file,
    open_uri,
    plan_zip,
    reveal_item,
    unique_archive_name,
    validate_archive_name,
)
from shelfside.dnd import make_file_item
from shelfside.model import Item


def make_file(path: Path, content: str = "data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def test_validate_archive_name_rejects_unsafe_names():
    for bad in (
        "",
        "/absolute",
        "../parent",
        "a/../../b",
        "a//b",
        "./a",
        "C:/drive",
        "c:drive",
        "\\\\server\\share",
        "a\\b",
    ):
        with pytest.raises(ZipError):
            validate_archive_name(bad)
    assert validate_archive_name("folder/a.txt") == "folder/a.txt"
    assert validate_archive_name("a (2).txt") == "a (2).txt"


def test_unique_archive_name_handles_duplicates_case_insensitively():
    used: set[str] = set()
    assert unique_archive_name("a.txt", used) == "a.txt"
    assert unique_archive_name("a.txt", used) == "a (2).txt"
    assert unique_archive_name("A.TXT", used) == "A (3).TXT"
    assert unique_archive_name("dir/a.txt", used) == "dir/a.txt"


def test_zip_selected_files_and_duplicate_basenames(tmp_path):
    first = make_file(tmp_path / "one" / "a.txt", "first")
    second = make_file(tmp_path / "two" / "a.txt", "second")
    output = tmp_path / "out.zip"
    report = create_zip(
        [make_file_item(str(first)), make_file_item(str(second))], str(output)
    )
    assert report.added == ["a.txt", "a (2).txt"]
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ["a.txt", "a (2).txt"]
        assert archive.read("a.txt") == b"first"
        assert archive.read("a (2).txt") == b"second"
    assert first.read_text() == "first"
    assert second.read_text() == "second"


def test_zip_directory_requires_recursive_opt_in(tmp_path):
    folder = tmp_path / "folder"
    make_file(folder / "a.txt", "a")
    make_file(folder / "sub" / "b.txt", "b")
    item = make_file_item(str(folder))
    with pytest.raises(ZipError):
        create_zip([item], str(tmp_path / "no.zip"), recursive=False)
    output = tmp_path / "yes.zip"
    report = create_zip([item], str(output), recursive=True)
    assert sorted(report.added) == ["folder/a.txt", "folder/sub/b.txt"]
    with zipfile.ZipFile(output) as archive:
        assert sorted(archive.namelist()) == ["folder/a.txt", "folder/sub/b.txt"]


def test_zip_does_not_follow_symlinks(tmp_path):
    real = make_file(tmp_path / "real" / "a.txt", "a")
    other = make_file(tmp_path / "other" / "b.txt", "b")
    os.symlink(real, tmp_path / "real" / "link.txt")
    os.symlink(other.parent, tmp_path / "real" / "linkdir")
    output = tmp_path / "out.zip"
    report = create_zip(
        [make_file_item(str(tmp_path / "real"))], str(output), recursive=True
    )
    assert report.added == ["real/a.txt"]
    reasons = " ".join(reason for _path, reason in report.skipped)
    assert "symbolic link" in reasons
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ["real/a.txt"]


def test_zip_skips_special_files(tmp_path):
    folder = tmp_path / "folder"
    make_file(folder / "a.txt", "a")
    os.mkfifo(folder / "pipe")
    output = tmp_path / "out.zip"
    report = create_zip(
        [make_file_item(str(folder))], str(output), recursive=True
    )
    assert report.added == ["folder/a.txt"]
    assert any("special file" in reason for _p, reason in report.skipped)


def test_zip_never_includes_output_inside_source_tree(tmp_path):
    folder = tmp_path / "folder"
    make_file(folder / "a.txt", "a")
    output = folder / "out.zip"
    item = make_file_item(str(folder))
    create_zip([item], str(output), recursive=True)
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ["folder/a.txt"]
    # Re-running with overwrite must still exclude the output itself.
    create_zip([item], str(output), recursive=True, overwrite=True)
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ["folder/a.txt"]


def test_zip_overwrite_refusal_and_explicit_replacement(tmp_path):
    source = make_file(tmp_path / "a.txt", "new")
    output = tmp_path / "out.zip"
    output.write_text("old")
    with pytest.raises(DestinationExists):
        create_zip([make_file_item(str(source))], str(output), overwrite=False)
    assert output.read_text() == "old"
    create_zip([make_file_item(str(source))], str(output), overwrite=True)
    with zipfile.ZipFile(output) as archive:
        assert archive.read("a.txt") == b"new"


def test_zip_cancellation_cleans_temp_and_output(tmp_path):
    source = make_file(tmp_path / "a.txt", "a")
    output = tmp_path / "out.zip"
    cancel = __import__("threading").Event()
    cancel.set()
    with pytest.raises(ZipCancelled):
        create_zip(
            [make_file_item(str(source))],
            str(output),
            cancel_event=cancel,
        )
    assert not output.exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_zip_failure_cleans_partial_output(tmp_path, monkeypatch):
    source = make_file(tmp_path / "a.txt", "a")
    output = tmp_path / "out.zip"

    def fail_open(self, *args, **kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(zipfile.ZipFile, "open", fail_open)
    with pytest.raises(OSError):
        create_zip([make_file_item(str(source))], str(output))
    assert not output.exists()
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file mode checks")
def test_zip_skips_unreadable_files(tmp_path):
    source = make_file(tmp_path / "secret.txt", "secret")
    source.chmod(0)
    try:
        plan = plan_zip([make_file_item(str(source))])
        assert plan.entries == []
        assert any("unreadable" in reason for _p, reason in plan.skipped)
        with pytest.raises(ZipError):
            create_zip([make_file_item(str(source))], str(tmp_path / "out.zip"))
    finally:
        source.chmod(0o600)


def test_zip_missing_file_is_reported_not_created(tmp_path):
    missing = Item.create(
        "file", name="gone", uri=(tmp_path / "gone").as_uri()
    )
    plan = plan_zip([missing])
    assert plan.entries == []
    assert plan.skipped[0][1] == "missing"
    with pytest.raises(ZipError):
        create_zip([missing], str(tmp_path / "out.zip"))


def test_export_text_file_is_atomic_and_does_not_chmod_parent(tmp_path):
    parent = tmp_path / "exports"
    parent.mkdir()
    parent.chmod(0o755)
    destination = parent / "shelf.txt"
    export_text_file(str(destination), "hello\n")
    assert destination.read_text() == "hello\n"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o644
    assert stat.S_IMODE(parent.stat().st_mode) == 0o755


def test_open_uri_rejects_non_web_schemes():
    with pytest.raises(ActionError):
        open_uri("javascript:alert(1)")
    with pytest.raises(ActionError):
        open_uri("file:///etc/passwd")


def test_reveal_missing_file_is_an_error(tmp_path):
    missing = Item.create(
        "file", name="gone", uri=(tmp_path / "gone").as_uri()
    )
    with pytest.raises(ActionError):
        reveal_item(missing)