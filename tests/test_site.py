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

def test_stylesheet_is_well_formed() -> None:
    """A stray brace silently drops every CSS rule after it (the install button
    lost its centering and spacing once this way)."""
    import re
    root = Path(__file__).resolve().parents[1]
    html = (root / "site" / "index.html").read_text(encoding="utf-8")
    css = html[html.index("<style>") : html.index("</style>")]
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    depth = 0
    for ch in css:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            assert depth >= 0, "unbalanced closing brace in stylesheet"
    assert depth == 0, "unclosed rule in stylesheet"
    assert ".cta {" in css and "text-align: center" in css

def test_repository_and_collection_links() -> None:
    """The repo link is a visible button, and the footer links the app collection."""
    root = Path(__file__).resolve().parents[1]
    html = (root / "site" / "index.html").read_text(encoding="utf-8")
    assert f'class="source-btn" href="https://github.com/brent-holden/{root.name}"' in html
    assert "View source on GitHub" in html
    footer = html[html.index("<footer>") : html.index("</footer>")]
    assert 'href="https://brent-holden.github.io/"' in footer
