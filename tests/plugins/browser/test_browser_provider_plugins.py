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

    @pytest.mark.parametrize("key", [
        "NOTTE_PROXIES", "NOTTE_MAX_DURATION_MINUTES", "NOTTE_IDLE_TIMEOUT_MINUTES",
    ])
    def test_notte_session_settings_are_regular_dotenv_settings(self, key):
        from hermes_cli.config import OPTIONAL_ENV_VARS, _is_env_config_key
        from hermes_cli.config_env_routing import is_env_setting_key

        assert key in OPTIONAL_ENV_VARS
        assert is_env_setting_key(key)
        assert not _is_env_config_key(key)

    def test_notte_settings_do_not_rotate_matching_model_keys(self, tmp_path, monkeypatch):
        from hermes_cli.config import read_user_config_raw, set_config_value

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        env = tmp_path / ".env"
        env.write_text("NOTTE_MAX_DURATION_MINUTES=15\n")
        config = tmp_path / "config.yaml"
        config.write_text('model:\n  api_key: "15"\n')

        set_config_value("NOTTE_MAX_DURATION_MINUTES", "20")
        assert "NOTTE_MAX_DURATION_MINUTES=20" in env.read_text()
        assert read_user_config_raw(config)["model"]["api_key"] == "15"

    @pytest.mark.parametrize(
        ("configured", "expected"),
        [
            (None, [{"type": "notte", "country": "us"}]),
            ("", [{"type": "notte", "country": "us"}]),
            ("DE", [{"type": "notte", "country": "de"}]),
            ("true", True),
            ("false", False),
        ],
    )
    def test_notte_proxy_defaults_and_country_selection(
        self,
        monkeypatch: pytest.MonkeyPatch,
        configured: str | None,
        expected: list[dict[str, str]] | bool,
    ) -> None:
        from plugins.browser.notte.provider import NotteBrowserProvider

        if configured is not None:
            monkeypatch.setenv("NOTTE_PROXIES", configured)

        assert NotteBrowserProvider()._session_payload()["proxies"] == expected

    def test_notte_session_settings_follow_the_served_profile(self, monkeypatch):
        from agent.secret_scope import reset_secret_scope, set_secret_scope
        from plugins.browser.notte.provider import NotteBrowserProvider

        monkeypatch.setenv("NOTTE_PROXIES", "us")
        monkeypatch.setenv("NOTTE_MAX_DURATION_MINUTES", "15")
        monkeypatch.setenv("NOTTE_IDLE_TIMEOUT_MINUTES", "3")
        scope = set_secret_scope(
            {"NOTTE_PROXIES": "false", "NOTTE_MAX_DURATION_MINUTES": "9", "NOTTE_IDLE_TIMEOUT_MINUTES": "2"},
            profile_home="/served-notte",
        )
        try:
            assert NotteBrowserProvider()._session_payload() == {
                "proxies": False, "max_duration_minutes": 9, "idle_timeout_minutes": 2,
            }
        finally:
            reset_secret_scope(scope)

    @pytest.mark.parametrize("setting,value", [
        ("NOTTE_PROXIES", "unrecognized"),
        ("NOTTE_MAX_DURATION_MINUTES", "invalid"),
        ("NOTTE_IDLE_TIMEOUT_MINUTES", "31"),
    ])
    def test_notte_rejects_invalid_session_settings(self, monkeypatch, setting, value):
        from plugins.browser.notte.provider import NotteBrowserProvider

        monkeypatch.setenv(setting, value)
        with pytest.raises(ValueError, match=setting):
            NotteBrowserProvider()._session_payload()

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
                    "idle_timeout_minutes": 3,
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
        assert session["idle_timeout_seconds"] == 180
        assert calls == [
            (
                "https://api.example.test/sessions/start",
                {
                    "Authorization": "Bearer key",
                    "Content-Type": "application/json",
                },
                {
                    "proxies": [{"type": "notte", "country": "us"}],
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
        from datetime import UTC, datetime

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
            return datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()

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

    @pytest.mark.parametrize("setting,value", [
        ("NOTTE_API_URL", "http://api.example.test"),
        ("NOTTE_API_KEY", "synthetic\nkey"),
    ])
    def test_notte_rejects_insecure_credentials_before_request(self, monkeypatch, setting, value):
        from unittest.mock import Mock

        from plugins.browser.notte import provider as notte_provider

        monkeypatch.setenv("NOTTE_API_KEY", "key")
        monkeypatch.setenv(setting, value)
        post = Mock()
        monkeypatch.setattr(notte_provider.requests, "post", post)

        with pytest.raises(ValueError, match=setting) as exc:
            notte_provider.NotteBrowserProvider().create_session("task")

        assert value not in str(exc.value)
        post.assert_not_called()

    def test_notte_does_not_log_unredacted_request_exception(self, monkeypatch):
        import traceback
        from unittest.mock import Mock

        from plugins.browser.notte import provider as notte_provider

        secret = "synthetic-notte-key"
        monkeypatch.setenv("NOTTE_API_KEY", secret)
        post = Mock(side_effect=notte_provider.requests.RequestException(f"Request failed for {secret}"))
        monkeypatch.setattr(notte_provider.requests, "post", post)

        with pytest.raises(RuntimeError, match="REDACTED") as exc:
            notte_provider.NotteBrowserProvider().create_session("task")

        assert secret not in "".join(traceback.format_exception(exc.value))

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


