"""Notte cloud browser plugin — bundled, auto-loaded."""

from __future__ import annotations

from plugins.browser.notte.provider import NotteBrowserProvider


def register(ctx) -> None:
    ctx.register_browser_provider(NotteBrowserProvider())
