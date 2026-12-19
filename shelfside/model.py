"""Durable shelf model and versioned JSON persistence.

The store keeps *references* to local files (never copies).  Writes are atomic
and private: a unique temporary file in the destination directory is fsynced,
renamed with os.replace(), and the directory is fsynced afterwards.

Loading distinguishes three situations:

* malformed JSON/schema -> quarantine as .corrupt-<timestamp> and start fresh;
* a store written by a newer version -> preserve it and refuse to write;
* an unreadable store (EACCES/EIO/...) -> preserve it and refuse to write.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

APP_ID = "io.github.shelfside.Shelfside"
SCHEMA_VERSION = 1

MAX_SHELVES = 200
MAX_ITEMS_PER_SHELF = 2000
MAX_TEXT_CHARS = 262_144
MAX_NAME_CHARS = 512
MAX_URI_CHARS = 8192
MAX_STORE_BYTES = 64 * 1024 * 1024

COLORS = ("blue", "green", "yellow", "orange", "red", "purple", "brown", "gray")
ITEM_KINDS = ("file", "uri", "text")

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class StoreError(Exception):
    """Base class for store failures."""


class StoreUnavailable(StoreError):
    """The store exists but cannot safely be read."""


class StoreTooNew(StoreError):
    """The store schema is newer than this build understands."""


class SchemaError(StoreError):
    """The store JSON does not match the expected schema."""


class ValidationError(StoreError):
    """An item/shelf value is invalid or exceeds a documented bound."""


class ShelfNotFound(StoreError):
    pass


class AmbiguousShelf(StoreError):
    pass


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _home() -> Path:
    return Path(os.environ.get("HOME") or GLib.get_home_dir() or "~")


def data_dir() -> Path:
    """Shelfside data directory, honouring XDG_DATA_HOME."""
    override = os.environ.get("SHELFSIDE_DATA_DIR")
    if override:
        return Path(override)
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else _home() / ".local" / "share") / "shelfside"


def config_dir() -> Path:
    """Shelfside config directory, honouring XDG_CONFIG_HOME."""
    override = os.environ.get("SHELFSIDE_CONFIG_DIR")
    if override:
        return Path(override)
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else _home() / ".config") / "shelfside"


def store_path() -> Path:
    return data_dir() / "shelfside.json"


def state_path() -> Path:
    return config_dir() / "state.json"


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        # A caller may have intentionally supplied a directory it cannot
        # chmod; the write itself will still be checked.
        pass


def fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path, payload: bytes, mode: int = 0o600) -> None:
    """Write *payload* atomically and durably to *path*.

    A unique temporary file in the same directory is used, so concurrent
    writers cannot observe a partial file and a failed write leaves the old
    file untouched.  Temporary files are removed on every failure path.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        fsync_directory(path.parent)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        raise


def _validate_text(value: Any, field_name: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string")
    if not allow_empty and not value.strip():
        raise ValidationError(f"{field_name} must not be empty")
    if len(value) > MAX_TEXT_CHARS:
        raise ValidationError(
            f"{field_name} exceeds {MAX_TEXT_CHARS} characters"
        )
    if "\x00" in value:
        raise ValidationError(f"{field_name} contains a NUL character")
    return value


def _validate_name(value: Any, field_name: str = "name") -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string")
    value = value.strip()
    if not value:
        raise ValidationError(f"{field_name} must not be empty")
    if len(value) > MAX_NAME_CHARS:
        raise ValidationError(f"{field_name} exceeds {MAX_NAME_CHARS} characters")
    if _CONTROL_RE.search(value):
        raise ValidationError(f"{field_name} contains control characters")
    return value


def _validate_uri(value: Any, field_name: str = "uri") -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string")
    value = value.strip()
    if not value:
        raise ValidationError(f"{field_name} must not be empty")
    if len(value) > MAX_URI_CHARS:
        raise ValidationError(f"{field_name} exceeds {MAX_URI_CHARS} characters")
    if _CONTROL_RE.search(value) or any(ch.isspace() for ch in value):
        raise ValidationError(f"{field_name} contains whitespace/control characters")
    return value


def file_path_for_uri(uri: str) -> str | None:
    try:
        return Gio.File.new_for_uri(uri).get_path()
    except (GLib.Error, TypeError, ValueError):
        return None


@dataclass
class Item:
    id: str
    kind: str
    name: str
    uri: str = ""
    text: str = ""
    added_at: str = ""
    is_dir: bool = False
    size: int | None = None
    content_type: str | None = None

    @classmethod
    def create(
        cls,
        kind: str,
        *,
        name: str,
        uri: str = "",
        text: str = "",
        is_dir: bool = False,
        size: int | None = None,
        content_type: str | None = None,
    ) -> "Item":
        if kind not in ITEM_KINDS:
            raise ValidationError(f"unknown item kind: {kind!r}")
        item = cls(
            id=uuid.uuid4().hex,
            kind=kind,
            name=_validate_name(name),
            uri=uri,
            text=text,
            added_at=utc_now_iso(),
            is_dir=bool(is_dir),
            size=size,
            content_type=content_type,
        )
        item.validate()
        return item

    @classmethod
    def from_dict(cls, raw: Any) -> "Item":
        if not isinstance(raw, dict):
            raise SchemaError("item must be an object")
        item_id = raw.get("id")
        if not isinstance(item_id, str) or not item_id:
            raise SchemaError("item id must be a non-empty string")
        kind = raw.get("kind")
        if kind not in ITEM_KINDS:
            raise SchemaError(f"invalid item kind: {kind!r}")
        try:
            name = _validate_name(raw.get("name", ""))
            uri = raw.get("uri", "")
            text = raw.get("text", "")
            if not isinstance(uri, str) or not isinstance(text, str):
                raise SchemaError("item uri/text must be strings")
            if len(uri) > MAX_URI_CHARS:
                raise ValidationError("uri too long")
            if len(text) > MAX_TEXT_CHARS:
                raise ValidationError("text too long")
            if "\x00" in text:
                raise ValidationError("text contains NUL")
            if kind in ("file", "uri"):
                if not uri:
                    raise SchemaError(f"{kind} item requires uri")
                if any(ch.isspace() for ch in uri) or _CONTROL_RE.search(uri):
                    raise SchemaError("item uri contains whitespace/control")
            if kind == "file":
                if not uri.startswith("file://") or file_path_for_uri(uri) is None:
                    raise SchemaError("file item has invalid file URI")
            elif kind == "uri":
                scheme = uri.split(":", 1)[0].lower() if ":" in uri else ""
                if scheme not in ("http", "https"):
                    raise SchemaError("URI item must use http or https")
                if not re.match(r"^https?://[^/]+", uri, re.IGNORECASE):
                    raise SchemaError("URI item is malformed")
            elif kind == "text":
                if not text:
                    raise SchemaError("text item requires text")
                if uri:
                    raise SchemaError("text item must not carry uri")
            added_at = raw.get("added_at", "")
            if not isinstance(added_at, str):
                raise SchemaError("added_at must be a string")
            is_dir = raw.get("is_dir", False)
            if not isinstance(is_dir, bool):
                raise SchemaError("is_dir must be boolean")
            size = raw.get("size")
            if size is not None and (
                not isinstance(size, int) or isinstance(size, bool) or size < 0
            ):
                raise SchemaError("size must be a non-negative integer")
            content_type = raw.get("content_type")
            if content_type is not None and not isinstance(content_type, str):
                raise SchemaError("content_type must be a string")
            return cls(
                id=item_id,
                kind=kind,
                name=name,
                uri=uri,
                text=text,
                added_at=added_at,
                is_dir=is_dir,
                size=size,
                content_type=content_type,
            )
        except ValidationError as exc:
            raise SchemaError(str(exc)) from exc

    def validate(self) -> None:
        self.name = _validate_name(self.name)
        if self.kind in ("file", "uri"):
            self.uri = _validate_uri(self.uri)
            if self.kind == "file":
                if not self.uri.startswith("file://") or file_path_for_uri(self.uri) is None:
                    raise ValidationError("invalid local file URI")
            else:
                scheme = self.uri.split(":", 1)[0].lower() if ":" in self.uri else ""
                if scheme not in ("http", "https"):
                    raise ValidationError("only http(s) URIs are supported")
        elif self.kind == "text":
            _validate_text(self.text, "text", allow_empty=False)
            if self.uri:
                raise ValidationError("text item must not carry a URI")
        if len(self.uri) > MAX_URI_CHARS:
            raise ValidationError("uri too long")
        if len(self.text) > MAX_TEXT_CHARS:
            raise ValidationError("text too long")

    @property
    def path(self) -> str | None:
        if self.kind != "file":
            return None
        return file_path_for_uri(self.uri)

    @property
    def dedupe_key(self) -> tuple[str, str]:
        return (self.kind, self.text if self.kind == "text" else self.uri)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "uri": self.uri,
            "text": self.text,
            "added_at": self.added_at,
            "is_dir": self.is_dir,
        }
        if self.size is not None:
            data["size"] = self.size
        if self.content_type is not None:
            data["content_type"] = self.content_type
        return data


@dataclass
class Shelf:
    id: str
    name: str
    color: str = "blue"
    pinned: bool = False
    created_at: str = ""
    items: list[Item] = field(default_factory=list)

    @classmethod
    def create(cls, name: str, color: str = "blue", pinned: bool = False) -> "Shelf":
        if color not in COLORS:
            raise ValidationError(f"unknown color: {color!r}")
        return cls(
            id=uuid.uuid4().hex,
            name=_validate_name(name),
            color=color,
            pinned=bool(pinned),
            created_at=utc_now_iso(),
            items=[],
        )

    @classmethod
    def from_dict(cls, raw: Any, index: int = 0) -> "Shelf":
        if not isinstance(raw, dict):
            raise SchemaError("shelf must be an object")
        shelf_id = raw.get("id")
        if not isinstance(shelf_id, str) or not shelf_id:
            raise SchemaError("shelf id must be a non-empty string")
        try:
            name = _validate_name(raw.get("name") or f"Shelf {index + 1}")
        except ValidationError as exc:
            raise SchemaError(str(exc)) from exc
        color = raw.get("color", "blue")
        if color not in COLORS:
            raise SchemaError(f"invalid shelf color: {color!r}")
        pinned = raw.get("pinned", False)
        if not isinstance(pinned, bool):
            raise SchemaError("pinned must be boolean")
        created_at = raw.get("created_at", "")
        if not isinstance(created_at, str):
            raise SchemaError("created_at must be a string")
        raw_items = raw.get("items", [])
        if not isinstance(raw_items, list):
            raise SchemaError("shelf items must be a list")
        if len(raw_items) > MAX_ITEMS_PER_SHELF:
            raise SchemaError("too many items in shelf")
        items = [Item.from_dict(entry) for entry in raw_items]
        return cls(
            id=shelf_id,
            name=name,
            color=color,
            pinned=pinned,
            created_at=created_at,
            items=items,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "color": self.color,
            "pinned": self.pinned,
            "created_at": self.created_at,
            "items": [item.to_dict() for item in self.items],
        }


def _migrate(raw: Any) -> dict[str, Any]:
    """Migrate released schema versions to SCHEMA_VERSION.

    Version 0 was the unversioned development format: either a bare list of
    shelves or an object without schema_version.  Version 1 is current.
    """
    if isinstance(raw, list):
        raw = {"shelves": raw}
    if not isinstance(raw, dict):
        raise SchemaError("store root must be an object")
    version = raw.get("schema_version", 0)
    if isinstance(version, bool) or not isinstance(version, int):
        raise SchemaError("schema_version must be an integer")
    if version > SCHEMA_VERSION:
        raise StoreTooNew(
            f"store schema version {version} is newer than supported "
            f"version {SCHEMA_VERSION}"
        )
    if version < 0:
        raise SchemaError("negative schema_version")
    data = dict(raw)
    if version == 0:
        data["schema_version"] = 1
        data.setdefault("shelves", [])
    return data


def _parse_store(data: dict[str, Any]) -> list[Shelf]:
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SchemaError("unsupported schema_version")
    raw_shelves = data.get("shelves", [])
    if not isinstance(raw_shelves, list):
        raise SchemaError("shelves must be a list")
    if len(raw_shelves) > MAX_SHELVES:
        raise SchemaError("too many shelves")
    shelves = [Shelf.from_dict(raw, i) for i, raw in enumerate(raw_shelves)]
    shelf_ids: set[str] = set()
    item_ids: set[str] = set()
    for shelf in shelves:
        if shelf.id in shelf_ids:
            raise SchemaError(f"duplicate shelf id: {shelf.id}")
        shelf_ids.add(shelf.id)
        for item in shelf.items:
            if item.id in item_ids:
                raise SchemaError(f"duplicate item id: {item.id}")
            item_ids.add(item.id)
    return shelves


class Store:
    """The single in-memory shelf store used by the primary application."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else store_path()
        self.shelves: list[Shelf] = []
        self.read_only = False
        self.load_error: StoreError | None = None
        self.recovery_message: str | None = None
        self._dirty = False

    # -- persistence -----------------------------------------------------
    def load(self) -> "Store":
        self.shelves = []
        self.read_only = False
        self.load_error = None
        self.recovery_message = None
        self._dirty = False
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return self
        except OSError as exc:
            self.read_only = True
            self.load_error = StoreUnavailable(
                f"cannot stat store {self.path}: {exc.strerror or exc}"
            )
            raise self.load_error
        if not stat.S_ISREG(info.st_mode):
            self.read_only = True
            self.load_error = StoreUnavailable(
                f"store path is not a regular file: {self.path}"
            )
            raise self.load_error
        if info.st_size > MAX_STORE_BYTES:
            self.read_only = True
            self.load_error = StoreUnavailable(
                f"store is too large ({info.st_size} bytes); refusing to replace it"
            )
            raise self.load_error
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            self.read_only = True
            self.load_error = StoreUnavailable(
                f"cannot read store {self.path}: {exc.strerror or exc}"
            )
            raise self.load_error
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            self._quarantine(exc)
            return self
        try:
            migrated = _migrate(decoded)
            self.shelves = _parse_store(migrated)
        except StoreTooNew as exc:
            self.read_only = True
            self.load_error = exc
            raise
        except SchemaError as exc:
            self._quarantine(exc)
            return self
        self._dirty = False
        return self

    def _quarantine(self, reason: Exception) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        candidate = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        counter = 1
        while candidate.exists():
            candidate = self.path.with_name(
                f"{self.path.name}.corrupt-{stamp}-{counter}"
            )
            counter += 1
        try:
            os.replace(self.path, candidate)
            fsync_directory(self.path.parent)
        except OSError as exc:
            self.read_only = True
            self.load_error = StoreUnavailable(
                f"cannot quarantine malformed store {self.path}: "
                f"{exc.strerror or exc}"
            )
            raise self.load_error
        self.shelves = []
        self._dirty = False
        self.recovery_message = (
            f"Malformed store was moved to {candidate.name}; a fresh store was started"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "shelves": [shelf.to_dict() for shelf in self.shelves],
        }

    def save(self) -> None:
        if self.read_only:
            raise StoreUnavailable(
                f"store is read-only: {self.load_error or 'load failed'}"
            )
        payload = (
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        try:
            ensure_private_dir(self.path.parent)
            atomic_write_bytes(self.path, payload, mode=0o600)
        except OSError as exc:
            raise StoreError(
                f"cannot save store {self.path}: {exc.strerror or exc}"
            ) from exc
        self._dirty = False

    def flush(self) -> None:
        if self._dirty:
            self.save()

    @property
    def dirty(self) -> bool:
        return self._dirty

    def _touch(self) -> None:
        self._dirty = True

    # -- shelf operations ------------------------------------------------
    def get_shelf(self, shelf_id: str) -> Shelf:
        for shelf in self.shelves:
            if shelf.id == shelf_id:
                return shelf
        raise ShelfNotFound(f"shelf not found: {shelf_id}")

    def unique_shelf_name(self, base: str, exclude_id: str | None = None) -> str:
        base = _validate_name(base)
        existing = {
            shelf.name.casefold()
            for shelf in self.shelves
            if shelf.id != exclude_id
        }
        if base.casefold() not in existing:
            return base
        counter = 2
        while f"{base} {counter}".casefold() in existing:
            counter += 1
        return f"{base} {counter}"

    def resolve_shelf(self, identifier: str | None = None) -> Shelf | None:
        if identifier is None or identifier == "":
            return self.shelves[0] if self.shelves else None
        for shelf in self.shelves:
            if shelf.id == identifier:
                return shelf
        matches = [s for s in self.shelves if s.name == identifier]
        if not matches:
            folded = [s for s in self.shelves if s.name.casefold() == identifier.casefold()]
            matches = folded
        if not matches:
            raise ShelfNotFound(f"no shelf named {identifier!r}")
        if len(matches) > 1:
            raise AmbiguousShelf(
                f"shelf name {identifier!r} is ambiguous; use a shelf id"
            )
        return matches[0]

    def create_shelf(
        self, name: str = "Shelf", color: str = "blue", pinned: bool = False
    ) -> Shelf:
        if len(self.shelves) >= MAX_SHELVES:
            raise ValidationError(f"cannot create more than {MAX_SHELVES} shelves")
        shelf = Shelf.create(self.unique_shelf_name(name), color=color, pinned=pinned)
        self.shelves.append(shelf)
        self._touch()
        return shelf

    def rename_shelf(self, shelf_id: str, name: str) -> Shelf:
        shelf = self.get_shelf(shelf_id)
        shelf.name = self.unique_shelf_name(name, exclude_id=shelf_id)
        self._touch()
        return shelf

    def set_shelf_color(self, shelf_id: str, color: str) -> Shelf:
        if color not in COLORS:
            raise ValidationError(f"unknown color: {color!r}")
        shelf = self.get_shelf(shelf_id)
        shelf.color = color
        self._touch()
        return shelf

    def set_shelf_pinned(self, shelf_id: str, pinned: bool) -> Shelf:
        shelf = self.get_shelf(shelf_id)
        shelf.pinned = bool(pinned)
        self._touch()
        return shelf

    def delete_shelf(self, shelf_id: str) -> Shelf:
        shelf = self.get_shelf(shelf_id)
        self.shelves.remove(shelf)
        self._touch()
        return shelf

    # -- item operations -------------------------------------------------
    def add_item(self, shelf_id: str, item: Item) -> tuple[Item, bool]:
        shelf = self.get_shelf(shelf_id)
        for existing in shelf.items:
            if existing.dedupe_key == item.dedupe_key:
                return existing, False
        if len(shelf.items) >= MAX_ITEMS_PER_SHELF:
            raise ValidationError(
                f"shelf {shelf.name!r} already has {MAX_ITEMS_PER_SHELF} items"
            )
        item.validate()
        shelf.items.append(item)
        self._touch()
        return item, True

    def add_items(self, shelf_id: str, items: Iterable[Item]) -> tuple[int, int]:
        added = 0
        duplicates = 0
        for item in items:
            _, is_new = self.add_item(shelf_id, item)
            if is_new:
                added += 1
            else:
                duplicates += 1
        return added, duplicates

    def remove_items(self, shelf_id: str, item_ids: Iterable[str]) -> int:
        shelf = self.get_shelf(shelf_id)
        wanted = set(item_ids)
        before = len(shelf.items)
        shelf.items = [item for item in shelf.items if item.id not in wanted]
        removed = before - len(shelf.items)
        if removed:
            self._touch()
        return removed

    def copy_items(
        self, source_id: str, target_id: str, item_ids: Iterable[str]
    ) -> tuple[int, int]:
        source = self.get_shelf(source_id)
        wanted = set(item_ids)
        selected = [item for item in source.items if item.id in wanted]
        return self.add_items(target_id, selected)

    def missing_items(self, shelf_id: str) -> list[Item]:
        shelf = self.get_shelf(shelf_id)
        missing = []
        for item in shelf.items:
            if item.kind == "file":
                path = item.path
                if path is None or not os.path.exists(path):
                    missing.append(item)
        return missing

    def clear_missing(self, shelf_id: str) -> int:
        missing_ids = {item.id for item in self.missing_items(shelf_id)}
        if not missing_ids:
            return 0
        return self.remove_items(shelf_id, missing_ids)


@dataclass
class AppState:
    """Small UI state file (last shelf and window geometry)."""

    last_shelf_id: str | None = None
    width: int = 940
    height: int = 640
    maximized: bool = False
    path: Path = field(default_factory=state_path)

    @classmethod
    def load(cls, path: Path | str | None = None) -> "AppState":
        state = cls(path=Path(path) if path is not None else state_path())
        try:
            raw = json.loads(state.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return state
        if not isinstance(raw, dict):
            return state
        last = raw.get("last_shelf_id")
        if isinstance(last, str) and last:
            state.last_shelf_id = last
        width = raw.get("width")
        height = raw.get("height")
        if isinstance(width, int) and not isinstance(width, bool) and 320 <= width <= 8192:
            state.width = width
        if (
            isinstance(height, int)
            and not isinstance(height, bool)
            and 240 <= height <= 8192
        ):
            state.height = height
        maximized = raw.get("maximized")
        if isinstance(maximized, bool):
            state.maximized = maximized
        return state

    def save(self) -> None:
        payload = (
            json.dumps(
                {
                    "last_shelf_id": self.last_shelf_id,
                    "width": self.width,
                    "height": self.height,
                    "maximized": self.maximized,
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8")
        try:
            ensure_private_dir(self.path.parent)
            atomic_write_bytes(self.path, payload, mode=0o600)
        except OSError:
            # UI state is best-effort; losing it must not break shelf data.
            pass


def shelf_for_cli(store: Store, identifier: str | None) -> Shelf | None:
    """Resolve --shelf for CLI commands, with clear errors."""
    return store.resolve_shelf(identifier)


def item_is_missing(item: Item) -> bool:
    if item.kind != "file":
        return False
    path = item.path
    return path is None or not os.path.exists(path)


def export_text(items: Iterable[Item]) -> str:
    """Text export: one URI/text payload per item, newline separated."""
    parts = [item.text if item.kind == "text" else item.uri for item in items]
    if not parts:
        return ""
    return "\n".join(parts) + "\n"


def missing_count(shelf: Shelf) -> int:
    return sum(1 for item in shelf.items if item_is_missing(item))


def shelf_display_items(shelf: Shelf) -> list[Item]:
    return list(shelf.items)


def validate_store_file_mode(path: Path) -> int:
    """Test helper: return the permission bits of *path*."""
    return stat.S_IMODE(os.stat(path).st_mode)


def default_shelf_name(store: Store) -> str:
    return store.unique_shelf_name("Shelf")


def iter_all_items(store: Store) -> Iterable[Item]:
    for shelf in store.shelves:
        yield from shelf.items


def remove_items_from_all(store: Store, item_ids: Iterable[str]) -> int:
    wanted = set(item_ids)
    total = 0
    for shelf in store.shelves:
        before = len(shelf.items)
        shelf.items = [item for item in shelf.items if item.id not in wanted]
        total += before - len(shelf.items)
    if total:
        store._touch()
    return total


def store_summary(store: Store) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "shelves": [
            {
                "id": shelf.id,
                "name": shelf.name,
                "color": shelf.color,
                "pinned": shelf.pinned,
                "item_count": len(shelf.items),
                "missing_count": missing_count(shelf),
                "items": [
                    {
                        "id": item.id,
                        "kind": item.kind,
                        "name": item.name,
                        "uri": item.uri,
                        "text": item.text,
                        "added_at": item.added_at,
                        "is_dir": item.is_dir,
                        "missing": item_is_missing(item),
                    }
                    for item in shelf.items
                ],
            }
            for shelf in store.shelves
        ],
    }