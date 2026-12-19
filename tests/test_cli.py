from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.cli


def make_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    for name in ("home", "data", "config", "cache", "runtime"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    os.chmod(tmp_path / "runtime", 0o700)
    env.update(
        {
            "HOME": str(tmp_path / "home"),
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
            "PYTHONPATH": str(ROOT),
            "SHELFSIDE_APP_ID": (
                f"io.github.shelfside.Shelfside.Cli{os.getpid()}"
                f"{uuid.uuid4().hex[:8]}"
            ),
            "GSETTINGS_BACKEND": "memory",
            "GTK_A11Y": "none",
            "NO_AT_BRIDGE": "1",
            "DISPLAY": "",
        }
    )
    return env


def run_cli(env: dict[str, str], args: list[str], cwd: Path | None = None):
    return subprocess.run(
        ["dbus-run-session", "--", sys.executable, "-m", "shelfside", *args],
        cwd=str(cwd or ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
    )


@pytest.fixture
def cli_env(tmp_path):
    if shutil.which("dbus-run-session") is None:
        pytest.skip("dbus-run-session is required for isolated CLI tests")
    return make_env(tmp_path)


def store_file(env: dict[str, str]) -> Path:
    return Path(env["XDG_DATA_HOME"]) / "shelfside" / "shelfside.json"


def test_cli_add_list_export_round_trip(cli_env, tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    source = files / "a.txt"
    source.write_text("hello")

    result = run_cli(cli_env, ["add", "a.txt"], cwd=files)
    assert result.returncode == 0, result.stderr
    assert "Added 1 item" in result.stdout

    result = run_cli(cli_env, ["list", "--json"])
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == 1
    assert len(payload["shelves"]) == 1
    shelf = payload["shelves"][0]
    assert shelf["name"] == "Shelf 1"
    assert shelf["item_count"] == 1
    assert shelf["items"][0]["uri"] == source.as_uri()
    assert shelf["items"][0]["missing"] is False

    result = run_cli(cli_env, ["export"])
    assert result.returncode == 0, result.stderr
    assert result.stdout == source.as_uri() + "\n"

    # Missing state is reported without removing the reference.
    source.unlink()
    result = run_cli(cli_env, ["list", "--json"])
    payload = json.loads(result.stdout)
    assert payload["shelves"][0]["items"][0]["missing"] is True
    assert store_file(cli_env).exists()


def test_cli_resolves_caller_relative_paths_and_dash_paths(cli_env, tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    (files / "normal.txt").write_text("normal")
    (files / "-dash.txt").write_text("dash")

    assert run_cli(cli_env, ["add", "normal.txt"], cwd=files).returncode == 0
    result = run_cli(
        cli_env,
        ["add", "--shelf", "Shelf 1", "--", "-dash.txt"],
        cwd=files,
    )
    assert result.returncode == 0, result.stderr

    payload = json.loads(run_cli(cli_env, ["list", "--json"]).stdout)
    names = [item["name"] for item in payload["shelves"][0]["items"]]
    assert names == ["normal.txt", "-dash.txt"]
    uris = [item["uri"] for item in payload["shelves"][0]["items"]]
    assert uris[1] == (files / "-dash.txt").as_uri()


def test_cli_missing_shelf_exit_status(cli_env):
    result = run_cli(cli_env, ["export", "--shelf", "Nope"])
    assert result.returncode == 1
    assert "no shelf named" in result.stderr


def test_cli_duplicate_shelf_names_are_rejected(cli_env):
    path = store_file(cli_env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "shelves": [
                    {
                        "id": "one",
                        "name": "Dup",
                        "items": [
                            {
                                "id": "i1",
                                "kind": "text",
                                "name": "a",
                                "text": "first",
                            }
                        ],
                    },
                    {
                        "id": "two",
                        "name": "Dup",
                        "items": [
                            {
                                "id": "i2",
                                "kind": "text",
                                "name": "b",
                                "text": "second",
                            }
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    result = run_cli(cli_env, ["export", "--shelf", "Dup"])
    assert result.returncode == 1
    assert "ambiguous" in result.stderr


def test_cli_remote_commands_have_one_writer(cli_env, tmp_path):
    """Run a primary service and concurrent remote add/list/export calls."""
    if shutil.which("gdbus") is None:
        pytest.skip("gdbus is required for the remote CLI test")
    files = tmp_path / "files"
    files.mkdir()
    (files / "a.txt").write_text("a")
    for index in range(1, 6):
        (files / f"f{index}.txt").write_text(str(index))

    script = tmp_path / "remote-test.sh"
    script.write_text(
        textwrap.dedent(
            f"""
            set -u
            cd "{ROOT}"
            "{sys.executable}" -m shelfside --gapplication-service >"{tmp_path}/service.log" 2>&1 &
            pid=$!
            cleanup() {{ kill "$pid" 2>/dev/null || true; }}
            trap cleanup EXIT
            ready=0
            for i in $(seq 1 120); do
                if gdbus call --session \
                    --dest org.freedesktop.DBus \
                    --object-path /org/freedesktop/DBus \
                    --method org.freedesktop.DBus.NameHasOwner \
                    "$SHELFSIDE_APP_ID" 2>/dev/null | grep -q true; then
                    ready=1
                    break
                fi
                sleep 0.05
            done
            if [ "$ready" != 1 ]; then
                echo "primary service did not acquire its bus name" >"{tmp_path}/error"
                exit 1
            fi
            "{sys.executable}" -m shelfside add "{files}/a.txt" >"{tmp_path}/add1.out" 2>"{tmp_path}/add1.err"
            echo $? >"{tmp_path}/add1.status"
            pids=""
            for f in "{files}"/f*.txt; do
                "{sys.executable}" -m shelfside add "$f" >"{tmp_path}/$(basename "$f").out" 2>"{tmp_path}/$(basename "$f").err" &
                pids="$pids $!"
            done
            for p in $pids; do wait "$p"; done
            "{sys.executable}" -m shelfside add "{files}/a.txt" >"{tmp_path}/dup.out" 2>"{tmp_path}/dup.err"
            "{sys.executable}" -m shelfside list --json >"{tmp_path}/list.json" 2>"{tmp_path}/list.err"
            "{sys.executable}" -m shelfside export --shelf "Shelf 1" >"{tmp_path}/export.txt" 2>"{tmp_path}/export.err"
            "{sys.executable}" -m shelfside export --shelf "Nope" >"{tmp_path}/nope.out" 2>"{tmp_path}/nope.err"
            echo $? >"{tmp_path}/nope.status"
            cleanup
            trap - EXIT
            """
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["dbus-run-session", "--", "bash", str(script)],
        cwd=str(ROOT),
        env=cli_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "error").exists(), (tmp_path / "error").read_text()
    assert (tmp_path / "add1.status").read_text().strip() == "0"
    assert "Added 1 item" in (tmp_path / "add1.out").read_text()
    assert "duplicate" in (tmp_path / "dup.out").read_text()
    payload = json.loads((tmp_path / "list.json").read_text())
    assert payload["shelves"][0]["item_count"] == 6
    exported = (tmp_path / "export.txt").read_text().splitlines()
    assert len(exported) == 6
    assert (files / "a.txt").as_uri() in exported
    assert (tmp_path / "nope.status").read_text().strip() == "1"
    assert "no shelf named" in (tmp_path / "nope.err").read_text()
    assert list(store_file(cli_env).parent.glob("*.tmp")) == []