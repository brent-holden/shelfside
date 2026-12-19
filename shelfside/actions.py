"""Safe item actions: open, reveal, copy, and ZIP export.

No action deletes or modifies a source file.  ZIP output is written to a new
file by default, never follows symlinks, skips special/unreadable files, and
is published atomically.  Worker threads only call GLib.idle_add(); they never
touch GTK widgets.
"""

from __future__ import annotations

import os
import posixpath
import re
import stat
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from .model import Item, atomic_write_bytes, fsync_directory

MAX_ZIP_FILES = 10_000
MAX_ZIP_TOTAL_BYTES = 8 * 1024 * 1024 * 1024  # 8 GiB
COPY_CHUNK = 1024 * 1024


class ActionError(Exception):
    pass


class ZipError(ActionError):
    pass


class DestinationExists(ZipError):
    pass


class ZipCancelled(ZipError):
    pass


@dataclass
class ZipEntry:
    source: str
    archive_name: str
    size: int


@dataclass
class ZipPlan:
    entries: list[ZipEntry] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    total_bytes: int = 0


@dataclass
class ZipReport:
    output: str
    added: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def open_item(item: Item) -> None:
    """Open an item after an explicit user action."""
    if item.kind == "text":
        raise ActionError("text items cannot be opened; copy the text instead")
    if item.kind == "uri":
        open_uri(item.uri)
        return
    path = item.path
    if path is None or not os.path.exists(path):
        raise ActionError(f"cannot open missing file: {item.name}")
    try:
        Gio.AppInfo.launch_default_for_uri(item.uri, None)
    except GLib.Error as exc:
        raise ActionError(f"could not open {item.name}: {exc.message}") from exc


def open_uri(uri: str) -> None:
    """Open a web URI.  Only http/https are ever launched automatically."""
    scheme = uri.split(":", 1)[0].lower() if ":" in uri else ""
    if scheme not in ("http", "https"):
        raise ActionError("only http and https URLs can be opened")
    try:
        Gio.AppInfo.launch_default_for_uri(uri, None)
    except GLib.Error as exc:
        raise ActionError(f"could not open URL: {exc.message}") from exc


def copy_payload(item: Item) -> str:
    return item.text if item.kind == "text" else item.uri


def reveal_item(item: Item) -> None:
    """Reveal a local file through FileManager1, with a parent-folder fallback."""
    if item.kind != "file":
        raise ActionError("only local files can be revealed in a file manager")
    path = item.path
    if path is None or not os.path.lexists(path):
        raise ActionError(f"cannot reveal missing file: {item.name}")
    parent = os.path.dirname(path)
    if not parent or not os.path.isdir(parent):
        raise ActionError("the containing folder is not available")
    try:
        proxy = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES,
            None,
            "org.freedesktop.FileManager1",
            "/org/freedesktop/FileManager1",
            "org.freedesktop.FileManager1",
            None,
        )
        proxy.call_sync(
            "ShowItems",
            GLib.Variant("(ass)", ([item.uri], "")),
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        return
    except GLib.Error:
        pass
    parent_uri = Gio.File.new_for_path(parent).get_uri()
    try:
        Gio.AppInfo.launch_default_for_uri(parent_uri, None)
    except GLib.Error as exc:
        raise ActionError(
            f"could not open containing folder: {exc.message}"
        ) from exc


def validate_archive_name(name: str) -> str:
    """Reject absolute, parent-relative, drive, and UNC-like archive names."""
    if not isinstance(name, str) or not name:
        raise ZipError("archive name is empty")
    if "\x00" in name or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ZipError(f"unsafe archive name: {name!r}")
    if name.startswith(("/", "\\")):
        raise ZipError(f"absolute archive name rejected: {name!r}")
    if name.startswith(("//", "\\\\")):
        raise ZipError(f"UNC-like archive name rejected: {name!r}")
    if re.match(r"^[A-Za-z]:", name):
        raise ZipError(f"drive-qualified archive name rejected: {name!r}")
    if "\\" in name:
        raise ZipError(f"backslash archive name rejected: {name!r}")
    parts = name.split("/")
    if any(part in ("", "..") for part in parts):
        raise ZipError(f"unsafe archive path rejected: {name!r}")
    if any(part == "." for part in parts):
        raise ZipError(f"non-canonical archive path rejected: {name!r}")
    return name


def unique_archive_name(name: str, used: set[str]) -> str:
    """Deterministic duplicate-basename handling: "a.txt", "a (2).txt", ..."""
    name = validate_archive_name(name)
    folded = name.casefold()
    if folded not in used:
        used.add(folded)
        return name
    stem, ext = posixpath.splitext(name)
    counter = 2
    while True:
        candidate = f"{stem} ({counter}){ext}"
        if candidate.casefold() not in used:
            used.add(candidate.casefold())
            return candidate
        counter += 1


def _same_file(path_a: str, path_b: str) -> bool:
    try:
        return os.path.samefile(path_a, path_b)
    except (OSError, ValueError):
        return False


def _is_output(path: str, output: str, temp_output: str | None) -> bool:
    absolute = os.path.abspath(path)
    if absolute in (os.path.abspath(output), temp_output):
        return True
    if os.path.lexists(output) and _same_file(path, output):
        return True
    if temp_output and os.path.lexists(temp_output) and _same_file(path, temp_output):
        return True
    return False


def plan_zip(
    items: Iterable[Item],
    *,
    recursive: bool = False,
    output_path: str | None = None,
) -> ZipPlan:
    """Build an explicit, validated archive plan from selected shelf items."""
    plan = ZipPlan()
    used_names: set[str] = set()
    output_abs = os.path.abspath(output_path) if output_path else None

    def add_file(path: str, archive_name: str) -> None:
        if len(plan.entries) >= MAX_ZIP_FILES:
            plan.skipped.append((path, "archive file limit reached"))
            return
        if output_abs and _is_output(path, output_abs, None):
            plan.skipped.append((path, "output archive is never included"))
            return
        try:
            info = os.lstat(path)
        except OSError as exc:
            plan.skipped.append((path, f"unreadable: {exc.strerror or exc}"))
            return
        if stat.S_ISLNK(info.st_mode):
            plan.skipped.append((path, "symbolic link (not followed)"))
            return
        if not stat.S_ISREG(info.st_mode):
            plan.skipped.append((path, "not a regular file"))
            return
        if not os.access(path, os.R_OK):
            plan.skipped.append((path, "unreadable"))
            return
        try:
            archive_name = unique_archive_name(archive_name, used_names)
        except ZipError as exc:
            plan.skipped.append((path, str(exc)))
            return
        if plan.total_bytes + info.st_size > MAX_ZIP_TOTAL_BYTES:
            plan.skipped.append((path, "archive size limit reached"))
            return
        plan.entries.append(ZipEntry(path, archive_name, info.st_size))
        plan.total_bytes += info.st_size

    def walk_directory(root: str, archive_root: str) -> None:
        try:
            entries = sorted(os.scandir(root), key=lambda e: e.name)
        except OSError as exc:
            plan.skipped.append((root, f"unreadable directory: {exc.strerror or exc}"))
            return
        for entry in entries:
            path = entry.path
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                plan.skipped.append((path, f"unreadable: {exc.strerror or exc}"))
                continue
            child_name = f"{archive_root}/{entry.name}"
            if stat.S_ISLNK(info.st_mode):
                plan.skipped.append((path, "symbolic link (not followed)"))
            elif stat.S_ISDIR(info.st_mode):
                walk_directory(path, child_name)
            elif stat.S_ISREG(info.st_mode):
                add_file(path, child_name)
            else:
                plan.skipped.append((path, "special file (not a regular file)"))

    for item in items:
        if item.kind != "file":
            plan.skipped.append((item.name, "not a local file"))
            continue
        path = item.path
        if path is None or not os.path.lexists(path):
            plan.skipped.append((item.name, "missing"))
            continue
        try:
            info = os.lstat(path)
        except OSError as exc:
            plan.skipped.append((path, f"unreadable: {exc.strerror or exc}"))
            continue
        if stat.S_ISLNK(info.st_mode):
            plan.skipped.append((path, "symbolic link (not followed)"))
            continue
        if stat.S_ISDIR(info.st_mode):
            if not recursive:
                plan.skipped.append(
                    (path, "directory (recursive inclusion not selected)")
                )
                continue
            base = os.path.basename(os.path.normpath(path))
            if not base:
                plan.skipped.append((path, "filesystem root is not exported"))
                continue
            walk_directory(path, base)
        elif stat.S_ISREG(info.st_mode):
            base = os.path.basename(os.path.normpath(path))
            if not base:
                plan.skipped.append((path, "invalid file name"))
                continue
            add_file(path, base)
        else:
            plan.skipped.append((path, "special file (not a regular file)"))
    return plan


def atomic_publish(temp_path: Path, destination: Path, overwrite: bool) -> None:
    """Publish a completed temporary file without a check/rename race.

    With overwrite=False, a hard link is used as an atomic no-replace rename
    (and unlinked afterwards).  Filesystems without hard-link support fall
    back to an existence check plus os.replace().
    """
    destination = Path(destination)
    if overwrite:
        os.replace(temp_path, destination)
    else:
        try:
            os.link(temp_path, destination)
        except FileExistsError as exc:
            raise DestinationExists(
                f"destination already exists: {destination}"
            ) from exc
        except OSError:
            if os.path.lexists(destination):
                raise DestinationExists(
                    f"destination already exists: {destination}"
                )
            os.replace(temp_path, destination)
        else:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    fsync_directory(destination.parent)


def create_zip(
    items: Iterable[Item],
    output_path: str,
    *,
    recursive: bool = False,
    overwrite: bool = False,
    cancel_event: threading.Event | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> ZipReport:
    """Create a ZIP from shelf items.  Safe to call from a worker thread."""
    output = Path(output_path).expanduser()
    if not output.is_absolute():
        output = Path(os.path.abspath(output))
    if output.exists() and not overwrite:
        raise DestinationExists(f"destination already exists: {output}")
    parent = output.parent
    if not parent.is_dir():
        raise ZipError(f"destination folder does not exist: {parent}")

    plan = plan_zip(items, recursive=recursive, output_path=str(output))
    if not plan.entries:
        raise ZipError("no exportable local files were selected")

    fd, temp_name = tempfile.mkstemp(
        dir=parent, prefix=f".{output.name}.", suffix=".tmp"
    )
    os.close(fd)
    temp_path = Path(temp_name)
    report = ZipReport(output=str(output), skipped=list(plan.skipped))
    written_bytes = 0
    try:
        with zipfile.ZipFile(
            temp_path, mode="w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as archive:
            for entry in plan.entries:
                if cancel_event is not None and cancel_event.is_set():
                    raise ZipCancelled("ZIP export cancelled")
                if _is_output(entry.source, str(output), str(temp_path)):
                    report.skipped.append(
                        (entry.source, "output archive is never included")
                    )
                    continue
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                try:
                    source_fd = os.open(entry.source, flags)
                except OSError as exc:
                    report.skipped.append(
                        (entry.source, f"unreadable: {exc.strerror or exc}")
                    )
                    continue
                with os.fdopen(source_fd, "rb") as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        report.skipped.append(
                            (entry.source, "special file (not a regular file)")
                        )
                        continue
                    zip_info = zipfile.ZipInfo(
                        entry.archive_name,
                        date_time=time.localtime(info.st_mtime)[:6],
                    )
                    zip_info.compress_type = zipfile.ZIP_DEFLATED
                    zip_info.external_attr = (info.st_mode & 0xFFFF) << 16
                    with archive.open(zip_info, mode="w", force_zip64=True) as dest:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise ZipCancelled("ZIP export cancelled")
                            chunk = source.read(COPY_CHUNK)
                            if not chunk:
                                break
                            dest.write(chunk)
                            written_bytes += len(chunk)
                            if progress is not None:
                                fraction = (
                                    written_bytes / plan.total_bytes
                                    if plan.total_bytes
                                    else 1.0
                                )
                                progress(
                                    min(fraction, 1.0),
                                    f"Adding {entry.archive_name}",
                                )
                report.added.append(entry.archive_name)
        with open(temp_path, "rb") as handle:
            os.fsync(handle.fileno())
        if cancel_event is not None and cancel_event.is_set():
            raise ZipCancelled("ZIP export cancelled")
        atomic_publish(temp_path, output, overwrite)
    except BaseException:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        raise
    if progress is not None:
        progress(1.0, f"Created {output.name}")
    return report


def start_zip_async(
    items: Iterable[Item],
    output_path: str,
    *,
    recursive: bool = False,
    overwrite: bool = False,
    progress: Callable[[float, str], None] | None = None,
    done: Callable[[ZipReport | None, Exception | None], None],
) -> threading.Event:
    """Run create_zip() on a worker thread; marshal callbacks to GTK's thread."""
    cancel_event = threading.Event()
    item_list = list(items)

    def emit_progress(fraction: float, message: str) -> None:
        if progress is not None:
            GLib.idle_add(progress, fraction, message)

    def worker() -> None:
        try:
            report = create_zip(
                item_list,
                output_path,
                recursive=recursive,
                overwrite=overwrite,
                cancel_event=cancel_event,
                progress=emit_progress,
            )
        except BaseException as exc:  # noqa: BLE001 - reported to UI
            GLib.idle_add(done, None, exc)
        else:
            GLib.idle_add(done, report, None)

    threading.Thread(target=worker, name="shelfside-zip", daemon=True).start()
    return cancel_event


def export_text_file(path: str, text: str) -> None:
    """Write a UTF-8 text export atomically (mode 0644)."""
    destination = Path(path).expanduser()
    if not destination.parent.is_dir():
        raise ActionError(
            f"destination folder does not exist: {destination.parent}"
        )
    try:
        atomic_write_bytes(destination, text.encode("utf-8"), mode=0o644)
    except OSError as exc:
        raise ActionError(
            f"could not write export: {exc.strerror or exc}"
        ) from exc