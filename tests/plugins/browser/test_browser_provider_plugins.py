"""Plugin-side tests for the browser provider migration (PR #25214).

Covers:

- All bundled plugins (browserbase, browser-use, firecrawl, notte)
  instantiate and self-report the expected ABC defaults.
- Each plugin's ``is_available()`` correctly reflects env-var presence.
- The browser_registry resolves an active provider in the documented
  scenarios:
    * explicit config wins ignoring availability (so dispatcher surfaces
      a typed credentials error)
    * legacy preference walk: browser-use → browserbase (filtered by
      availability)
    * firecrawl and notte are NOT in the legacy walk - explicit-only
    * unknown name falls through to auto-detect
    * ``local`` short-circuits to None

These tests use *real* imports from the plugin modules - no mocking of
provider classes themselves - so the test catches drift in the ABC
interface, the registry, and the plugin glue layer simultaneously.
Mirrors ``tests/plugins/web/test_web_search_provider_plugins.py`` from
PR #25182.
"""
from __future__ import annotations

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _clear_browser_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strip every browser-provider env var so is_available() returns False."""
    for k in (
        "BROWSERBASE_API_KEY",
        "BROWSERBASE_PROJECT_ID",
        "BROWSERBASE_BASE_URL",
        "BROWSER_USE_API_KEY",
        "BROWSER_USE_GATEWAY_URL",
        "FIRECRAWL_API_KEY",
        "FIRECRAWL_API_URL",
        "FIRECRAWL_BROWSER_TTL",
        "NOTTE_API_KEY",
        "NOTTE_API_URL",
        "NOTTE_PROXIES",
        "NOTTE_MAX_DURATION_MINUTES",
        "NOTTE_IDLE_TIMEOUT_MINUTES",
        "TOOL_GATEWAY_DOMAIN",
        "TOOL_GATEWAY_USER_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)


def _ensure_plugins_loaded() -> None:
    """Idempotently load plugins so the registry is populated."""
    from hermes_cli.plugins import _ensure_plugins_discovered

    _ensure_plugins_discovered()


# ---------------------------------------------------------------------------
# Per-test isolation
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with a clean browser-provider env."""
    _clear_browser_env(monkeypatch)


# ---------------------------------------------------------------------------
# Bundled plugins register
# ---------------------------------------------------------------------------





# ---------------------------------------------------------------------------
# is_available() behavior
# ---------------------------------------------------------------------------


class TestIsAvailable:
    """Each plugin's ``is_available()`` reflects env-var presence accurately."""

    def test_browserbase_requires_both_api_key_and_project_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ensure_plugins_loaded()
        from agent.browser_registry import get_provider

        p = get_provider("browserbase")
        assert p is not None
        assert p.is_available() is False

        # API key alone is insufficient.
        monkeypatch.setenv("BROWSERBASE_API_KEY", "key")
        assert p.is_available() is False

        # Both env vars set → available.
        monkeypatch.setenv("BROWSERBASE_PROJECT_ID", "proj")
        assert p.is_available() is True


    def test_browser_use_satisfied_by_api_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ensure_plugins_loaded()
        from agent.browser_registry import get_provider

        p = get_provider("browser-use")
        assert p is not None
        assert p.is_available() is False
        monkeypatch.setenv("BROWSER_USE_API_KEY", "key")
        assert p.is_available() is True

    def test_firecrawl_requires_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _ensure_plugins_loaded()
        from agent.browser_registry import get_provider

        p = get_provider("firecrawl")
        assert p is not None
        assert p.is_available() is False
        monkeypatch.setenv("FIRECRAWL_API_KEY", "key")
        assert p.is_available() is True

    def test_notte_requires_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _ensure_plugins_loaded()
        from agent.browser_registry import get_provider

        p = get_provider("notte")
        assert p is not None
        assert p.is_available() is False
        monkeypatch.setenv("NOTTE_API_KEY", "key")
        assert p.is_available() is True


# ---------------------------------------------------------------------------
# Notte lifecycle
# ---------------------------------------------------------------------------


class TestNotteLifecycle:
    """Notte provider maps Hermes sessions to the Notte REST API."""

    @pytest.mark.parametrize(
        ("configured", "expected"),
        [
            (None, "us"),
            ("", "us"),
            ("de", "de"),
            ("true", True),
            ("false", False),
        ],
    )
    def test_notte_proxy_defaults_and_country_selection(
        self,
        monkeypatch: pytest.MonkeyPatch,
        configured: str | None,
        expected: str | bool,
    ) -> None:
        from plugins.browser.notte.provider import NotteBrowserProvider

        if configured is not None:
            monkeypatch.setenv("NOTTE_PROXIES", configured)

        assert NotteBrowserProvider()._session_payload()["proxies"] == expected

    def test_notte_create_session_posts_start_and_returns_cdp(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from plugins.browser.notte import provider as notte_provider

        class _Response:
            ok = True
            status_code = 200

            def json(self) -> dict:
                return {
                    "session_id": "sess_123",
                    "cdp_url": "wss://api.notte.cc/sessions/sess_123/cdp",
                }

        calls = []

        def _post(url, *, headers, json, timeout, verify=None):
            calls.append((url, headers, json, timeout))
            return _Response()

        monkeypatch.setenv("NOTTE_API_KEY", "key")
        monkeypatch.setenv("NOTTE_API_URL", "https://api.example.test/")
        monkeypatch.setenv("NOTTE_PROXIES", "us")
        monkeypatch.setenv("NOTTE_MAX_DURATION_MINUTES", "15")
        monkeypatch.setenv("NOTTE_IDLE_TIMEOUT_MINUTES", "3")
        monkeypatch.setattr(notte_provider.requests, "post", _post)

        session = notte_provider.NotteBrowserProvider().create_session("task")

        assert session["bb_session_id"] == "sess_123"
        assert session["session_name"] == "sess_123"
        assert session["cdp_url"] == "wss://api.notte.cc/sessions/sess_123/cdp"
        assert session["features"]["notte"] is True
        assert session["features"]["proxies"] == "us"
        assert session["features"]["max_duration_minutes"] == 15
        assert session["features"]["idle_timeout_minutes"] == 3
        assert calls == [
            (
                "https://api.example.test/sessions/start",
                {
                    "Authorization": "Bearer key",
                    "Content-Type": "application/json",
                },
                {
                    "proxies": "us",
                    "max_duration_minutes": 15,
                    "idle_timeout_minutes": 3,
                },
                30,
            )
        ]

    @pytest.mark.parametrize(
        ("session_data", "expected"),
        [
            (
                {"created_at": "2026-12-01T10:00:00Z", "max_duration_minutes": 15},
                "2026-12-01T10:15:00+00:00",
            ),
            (
                {"created_at": "2026-12-01T10:00:00.123456", "max_duration_minutes": 30},
                "2026-12-01T10:30:00.123456+00:00",
            ),
            ({"created_at": "2026-12-01T10:00:00Z"}, None),
            ({"max_duration_minutes": 15}, None),
            ({"created_at": "not-a-date", "max_duration_minutes": 15}, None),
        ],
    )
    def test_notte_expires_at_from_created_at_and_max_duration(
        self, session_data: dict, expected: str | None
    ) -> None:
        from plugins.browser.notte.provider import _expires_at

        assert _expires_at(session_data) == expected

    def test_notte_session_expiry_is_honored_by_session_lifecycle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The returned ``expires_at`` must parse in Hermes' expiry check, so a session past
        Notte's max duration is retired instead of reused."""
        from datetime import datetime, timezone

        from browser.session_lifecycle import session_has_expired
        from plugins.browser.notte import provider as notte_provider

        class _Response:
            ok = True
            status_code = 200

            def json(self) -> dict:
                return {
                    "session_id": "sess_123",
                    "cdp_url": "wss://api.notte.cc/sessions/sess_123/cdp",
                    "created_at": "2026-12-01T10:00:00Z",
                    "max_duration_minutes": 15,
                }

        monkeypatch.setenv("NOTTE_API_KEY", "key")
        monkeypatch.setattr(notte_provider.requests, "post", lambda *a, **kw: _Response())

        session = notte_provider.NotteBrowserProvider().create_session("task")

        def _ts(value: str) -> float:
            return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()

        assert session["expires_at"] == "2026-12-01T10:15:00+00:00"
        assert session_has_expired(session, now=_ts("2026-12-01T10:14:59")) is False
        assert session_has_expired(session, now=_ts("2026-12-01T10:15:00")) is True

    def test_notte_create_session_redacts_token_from_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from plugins.browser.notte import provider as notte_provider

        secret = "notte_org_1234567890abcdef"

        class _Response:
            ok = False
            status_code = 401
            text = f'{{"error":"Token {secret} is invalid"}}'
            reason = "Unauthorized"

        def _post(url, *, headers, json, timeout, verify=None):
            return _Response()

        monkeypatch.setenv("NOTTE_API_KEY", secret)
        monkeypatch.setattr(notte_provider.requests, "post", _post)

        with pytest.raises(RuntimeError) as exc_info:
            notte_provider.NotteBrowserProvider().create_session("task")

        message = str(exc_info.value)
        assert secret not in message
        assert "[REDACTED]" in message

    def test_notte_close_session_deletes_stop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from plugins.browser.notte import provider as notte_provider

        class _Response:
            status_code = 204

        calls = []

        def _delete(url, *, headers, timeout, verify=None):
            calls.append((url, headers, timeout))
            return _Response()

        monkeypatch.setenv("NOTTE_API_KEY", "key")
        monkeypatch.setattr(notte_provider.requests, "delete", _delete)

        assert notte_provider.NotteBrowserProvider().close_session("sess_123") is True
        assert calls == [
            (
                "https://api.notte.cc/sessions/sess_123/stop",
                {"Authorization": "Bearer key"},
                10,
            )
        ]

    def test_notte_emergency_cleanup_deletes_stop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from plugins.browser.notte import provider as notte_provider

        calls = []

        def _delete(url, *, headers, timeout, verify=None):
            calls.append((url, headers, timeout))

        monkeypatch.setenv("NOTTE_API_KEY", "key")
        monkeypatch.setattr(notte_provider.requests, "delete", _delete)

        notte_provider.NotteBrowserProvider().emergency_cleanup("sess_123")

        assert calls == [
            (
                "https://api.notte.cc/sessions/sess_123/stop",
                {"Authorization": "Bearer key"},
                5,
            )
        ]


# ---------------------------------------------------------------------------
# Registry resolution semantics
# ---------------------------------------------------------------------------


class TestRegistryResolution:
    """``_resolve()`` implements the documented three-rule precedence."""

    def test_resolve_none_with_no_creds_returns_none(self) -> None:
        """No config, no env → local mode (None)."""
        _ensure_plugins_loaded()
        from agent.browser_registry import _resolve

        assert _resolve(None) is None

    def test_explicit_local_returns_none(self) -> None:
        """``cloud_provider: local`` is a positive choice; short-circuits to None."""
        _ensure_plugins_loaded()
        from agent.browser_registry import _resolve

        assert _resolve("local") is None

    def test_explicit_notte_returns_provider_even_when_unavailable(self) -> None:
        """Notte behaves the same as other explicit-only providers."""
        _ensure_plugins_loaded()
        from agent.browser_registry import _resolve

        provider = _resolve("notte")
        assert provider is not None
        assert provider.name == "notte"

    def test_notte_not_in_legacy_walk_even_when_only_one_available(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Notte is explicit-only: credentials alone must not reroute users."""
        _ensure_plugins_loaded()
        from agent.browser_registry import _resolve

        monkeypatch.setenv("NOTTE_API_KEY", "k")

        assert _resolve(None) is None

    def test_legacy_walk_prefers_browser_use_over_browserbase(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Rule 3: walk order is browser-use → browserbase."""
        _ensure_plugins_loaded()
        from agent.browser_registry import _resolve

        # Both available — browser-use should win.
        monkeypatch.setenv("BROWSER_USE_API_KEY", "k1")
        monkeypatch.setenv("BROWSERBASE_API_KEY", "k2")
        monkeypatch.setenv("BROWSERBASE_PROJECT_ID", "p")

        provider = _resolve(None)
        assert provider is not None
        assert provider.name == "browser-use"


# ---------------------------------------------------------------------------
# Picker integration
# ---------------------------------------------------------------------------


class TestPickerIntegration:
    """`_plugin_browser_providers()` exposes all plugins as picker rows."""

    def test_picker_rows_match_registered_plugins(self) -> None:
        _ensure_plugins_loaded()
        from hermes_cli.tools_config import _plugin_browser_providers

        from agent.browser_registry import list_providers

        rows = _plugin_browser_providers()
        names = sorted(r.get("browser_provider") for r in rows)
        # Picker rows are exactly the registered plugins that expose a setup schema.
        expected = sorted(
            p.name for p in list_providers() if p.get_setup_schema() is not None
        )
        assert names and names == expected


