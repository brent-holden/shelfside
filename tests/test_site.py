"""The Flatpak install command must have a working copy affordance."""

from __future__ import annotations

import re
from pathlib import Path


def test_flatpak_command_has_copy_button() -> None:
    root = Path(__file__).resolve().parents[1]
    repo = root.name
    html = (root / "site" / "index.html").read_text(encoding="utf-8")

    assert 'class="copy"' in html
    assert "The install command is readable immediately" in html
    assert "replay" not in html.lower()
    assert 'aria-label="Copy the install command"' in html
    assert "navigator.clipboard.writeText" in html
    assert "querySelector('.term .cmd')" in html
    assert 'class="term-head" aria-hidden="true"' not in html

    terminal = re.search(r'<div class="term-head">(.*?)</div>', html, re.S)
    assert terminal is not None
    assert 'class="copy"' in terminal.group(1)
    assert "i-close" not in terminal.group(1)
    command = f"flatpak install --user https://brent-holden.github.io/{repo}/{repo}.flatpakref"
    assert command in html
    body = re.search(r'<div class="term-body">(.*?)</div>', html, re.S)
    assert body is not None
    assert command in body.group(1)
