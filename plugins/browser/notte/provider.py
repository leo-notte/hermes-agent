"""Notte (https://notte.cc) cloud browser. Config ``browser.cloud_provider: "notte"`` (explicit
only — not in the legacy auto-detect walk). Env: ``NOTTE_API_KEY`` (https://console.notte.cc),
``NOTTE_API_URL`` (default https://api.notte.cc), ``NOTTE_PROXIES`` (default ``us``; a country
code, or ``false`` to disable), ``NOTTE_MAX_DURATION_MINUTES``, ``NOTTE_IDLE_TIMEOUT_MINUTES``."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Optional
from urllib.parse import urlsplit

import requests

from agent.secret_scope import get_secret
from plugins.browser._common import CloudBrowserProvider

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = "https://api.notte.cc"
_CLOSE_OK = {200, 201, 202, 204}


def _parse_proxies(value: str) -> bool | list[dict[str, str]]:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    if not re.fullmatch(r"[a-z]{2}", normalized):
        raise ValueError("NOTTE_PROXIES must be a two-letter country code or true/false.")
    return [{"type": "notte", "country": normalized}]


def _redact_secrets(text: str, *secrets: str) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "[REDACTED]")
    redacted = re.sub(r"sk-notte-[A-Za-z0-9_-]+", "[REDACTED]", redacted)
    return re.sub(r"notte_[A-Za-z0-9_-]+", "[REDACTED]", redacted)


def _error_body(response: requests.Response, *secrets: str) -> str:
    text = response.text
    stripped = text.strip().lower()
    if stripped.startswith("<!doctype") or stripped.startswith("<html"):
        text = response.reason or "HTML error response"
    return _redact_secrets(text, *secrets)


def _expires_at(session_data: dict[str, Any]) -> Optional[str]:
    """``created_at + max_duration_minutes`` as an ISO timestamp; None when either is missing or
    malformed (Hermes then treats the session as having no provider deadline)."""
    created_at = session_data.get("created_at")
    max_duration = session_data.get("max_duration_minutes")
    if not isinstance(created_at, str) or type(max_duration) is not int or max_duration <= 0:
        return None
    try:
        created = datetime.fromisoformat(created_at.strip())
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        return (created + timedelta(minutes=max_duration)).isoformat()
    except (ValueError, OverflowError):
        return None


class NotteBrowserProvider(CloudBrowserProvider):
    """Notte (https://notte.cc) cloud browser backend."""

    provider_id = "notte"
    label = "Notte"
    release_method = "delete"
    release_path = "/sessions/{session_id}/stop"
    missing_credentials_error = "Notte requires a NOTTE_API_KEY environment variable."
    setup_tag = "Cloud browser with CDP access"
    setup_env_vars = [
        {"key": "NOTTE_API_KEY", "prompt": "Notte API key", "url": "https://console.notte.cc"},
    ]

    def _get_config_or_none(self) -> Optional[dict[str, Any]]:
        api_key = get_secret("NOTTE_API_KEY")
        if not api_key:
            return None
        # Per-profile like the key: the scoped key must not be sent to the default profile's endpoint.
        base_url = get_secret("NOTTE_API_URL", "") or _DEFAULT_BASE_URL
        return {"api_key": api_key, "base_url": base_url.rstrip("/")}

    def _get_config(self) -> dict[str, Any]:
        config = super()._get_config()
        if not re.fullmatch(r"[!-~]+", config["api_key"]):
            raise ValueError("NOTTE_API_KEY contains whitespace or invalid characters.")
        try:
            url = urlsplit(config["base_url"])
        except ValueError:
            raise ValueError("NOTTE_API_URL must be a valid HTTPS URL.") from None
        if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
            raise ValueError("NOTTE_API_URL must be a valid HTTPS URL without credentials, a query or a fragment.")
        return config

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": f"Bearer {config['api_key']}", "Content-Type": "application/json"}

    def _release_headers(self, config: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": f"Bearer {config['api_key']}"}

    def _session_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {}

        proxies = (get_secret("NOTTE_PROXIES") or "").strip() or "us"
        payload["proxies"] = _parse_proxies(proxies)

        for env_key, request_key, maximum in (
            ("NOTTE_MAX_DURATION_MINUTES", "max_duration_minutes", 1440),
            ("NOTTE_IDLE_TIMEOUT_MINUTES", "idle_timeout_minutes", 30),
        ):
            value = (get_secret(env_key) or "").strip()
            if not value:
                continue
            try:
                parsed = int(value)
            except ValueError:
                parsed = 0
            if not 1 <= parsed <= maximum:
                raise ValueError(f"{env_key} must be an integer between 1 and {maximum}.")
            payload[request_key] = parsed

        return payload

    def create_session(self, task_id: str) -> dict[str, object]:
        config = self._get_config()
        payload = self._session_payload()

        try:
            response = self._post_create(
                f"{config['base_url']}/sessions/start", self._headers(config), payload, wrap_errors=False,
            )
        except requests.RequestException as exc:
            message = _redact_secrets(str(exc), config["api_key"])
            raise RuntimeError(f"Notte API connection failed: {message}") from None

        if not response.ok:
            raise RuntimeError(
                f"Failed to start Notte session: "
                f"{response.status_code} {_error_body(response, config['api_key'])}"
            )

        session_data = response.json()
        session_id = session_data.get("session_id")
        cdp_url = session_data.get("cdp_url")
        if not session_id:
            raise RuntimeError("Invalid Notte session response: missing session_id")
        if not cdp_url:
            raise RuntimeError("Invalid Notte session response: missing cdp_url")

        idle_minutes = session_data.get("idle_timeout_minutes")
        idle_seconds = idle_minutes * 60 if type(idle_minutes) is int and idle_minutes > 0 else None
        proxies = payload["proxies"]
        logger.info("Created Notte session %s", session_id)
        return {
            "session_name": session_id,
            "bb_session_id": session_id,
            "cdp_url": cdp_url,
            # Notte ends the session at created_at + max_duration_minutes; reporting it lets Hermes
            # retire the cached session instead of reusing a dead CDP endpoint.
            "expires_at": _expires_at(session_data),
            "idle_timeout_seconds": idle_seconds,
            "features": {
                "notte": True,
                "proxies": proxies[0]["country"] if isinstance(proxies, list) else proxies,
                "max_duration_minutes": payload.get("max_duration_minutes"),
                "idle_timeout_minutes": payload.get("idle_timeout_minutes"),
            },
        }

    # close_session / emergency_cleanup override the base to accept 202 from /stop and to redact
    # the API key from anything that reaches the logs.

    def close_session(self, session_id: str) -> bool:
        try:
            config = self._get_config()
        except ValueError as exc:
            logger.warning("Cannot close Notte session %s: %s", session_id, exc)
            return False

        try:
            response = self._release(config, session_id, timeout=10)
            if response.status_code in _CLOSE_OK:
                logger.debug("Successfully closed Notte session %s", session_id)
                return True
            logger.warning(
                "Failed to close Notte session %s: HTTP %s - %s",
                session_id,
                response.status_code,
                _error_body(response, config["api_key"])[:200],
            )
            return False
        except Exception as e:  # health: allow BLE001 -- best-effort teardown logs only sanitized error text
            message = _redact_secrets(str(e), config["api_key"])
            logger.error("Exception closing Notte session %s: %s", session_id, message)
            return False

    def emergency_cleanup(self, session_id: str) -> None:
        try:
            config = self._get_config()
        except ValueError as exc:
            logger.debug("Cannot emergency-cleanup Notte session %s: %s", session_id, exc)
            return
        try:
            self._release(config, session_id, timeout=5)
        except Exception as e:  # health: allow BLE001 -- atexit cleanup logs only sanitized error text
            message = _redact_secrets(str(e), config["api_key"])
            logger.debug("Emergency cleanup failed for Notte session %s: %s", session_id, message)
