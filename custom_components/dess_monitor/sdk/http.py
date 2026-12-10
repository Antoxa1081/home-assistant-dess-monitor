from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from types import TracebackType
from typing import Any, Literal

import aiohttp

from . import errors, signing

_LOGGER = logging.getLogger(__name__)

# Query string of a URL inside an error message.
_QUERY_RE = re.compile(r"\?\S*")

DEFAULT_BASE_HOST = "web.dessmonitor.com"
# Login service the DESS web app switched to in Dec 2026 (ValueClouds PPR platform).
DEFAULT_PPR_LOGIN_URL = "https://api.valueclouds.com/ppr/web/dis/account/pub/authSource"
DEFAULT_COMPANY_KEY = "bnrl_frRFjEz8Mkn"
# The cloud is served from Hong Kong; on lossy routes SYNs get lost and Linux
# retransmits them at 1, 3, 7, 15 and 31 s. 35 s to connect still catches the
# 31 s retransmit (#117); 45 s in total leaves time for TLS and the response.
REQUEST_TIMEOUT_SECONDS = 45
DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS, connect=35)
DEFAULT_MAX_CONCURRENT = 10

def _default_headers(host: str) -> dict[str, str]:
    return {
        "Host": host,
        "Origin": host,
        "Referer": "https://www.dessmonitor.com/",
        "DNT": "1",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
        ),
    }


Endpoint = Literal["public", "remote"]


class HttpClient:
    """Stateless HTTP transport: signs, sends, unwraps the envelope.

    Holds an :class:`aiohttp.ClientSession` and a concurrency semaphore. Knows
    nothing about login state — the caller (typically :class:`Session`) supplies
    ``token``/``secret`` per request.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession | None = None,
        *,
        base_host: str = DEFAULT_BASE_HOST,
        company_key: str = DEFAULT_COMPANY_KEY,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        timeout: aiohttp.ClientTimeout = DEFAULT_TIMEOUT,
        ppr_login_url: str = DEFAULT_PPR_LOGIN_URL,
    ) -> None:
        self._base_host = base_host
        self._ppr_login_url = ppr_login_url
        self._company_key = company_key
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._session = session
        self._owns_session = session is None
        self._headers = _default_headers(base_host)

    @property
    def company_key(self) -> str:
        return self._company_key

    @property
    def base_host(self) -> str:
        return self._base_host

    @property
    def session(self) -> aiohttp.ClientSession | None:
        """Underlying aiohttp session (may be None until first request)."""
        return self._session

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self._session

    async def aclose(self) -> None:
        """Close the underlying session if (and only if) we created it."""
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    async def __aenter__(self) -> HttpClient:
        await self._get_session()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def _build_url(self, endpoint: Endpoint, payload: Mapping[str, object]) -> str:
        qs = signing.encode_query(payload)
        return f"https://{self._base_host}/{endpoint}/?{qs}"

    async def _send(self, url: str, action: str | None) -> Any:
        session = await self._get_session()
        async with self._semaphore:
            try:
                # Pass the timeout per request: an injected session (HA shares
                # one) keeps its own default of 300 s otherwise.
                async with session.get(
                    url, headers=self._headers, timeout=self._timeout,
                ) as resp:
                    # The cloud's upstream balancer occasionally returns
                    # 502/503/504 with an HTML body — parsing that as JSON
                    # would raise json.JSONDecodeError (a ValueError, NOT
                    # aiohttp.ClientError) and propagate unhandled, leaving
                    # the coordinator to log a traceback every tick until the
                    # upstream recovers. Check status first and convert to a
                    # TransportError the coordinator already knows how to wrap.
                    if resp.status >= 400:
                        raise errors.TransportError(
                            f"HTTP {resp.status} {resp.reason or ''}".rstrip(),
                            code=resp.status,
                            action=action,
                        )
                    try:
                        body = await resp.json(content_type=None)
                    except ValueError as exc:
                        # 2xx with a non-JSON body (maintenance pages, CDN
                        # interstitials). Same recovery path as 5xx above.
                        raise errors.TransportError(
                            f"Non-JSON response: {exc}",
                            code=resp.status,
                            action=action,
                        ) from exc
            except aiohttp.ClientError as exc:
                # aiohttp puts the full request URL (sign, salt, session token)
                # into the message, which ends up in the HA log: drop the query.
                safe = _QUERY_RE.sub("?<redacted>", str(exc))
                raise errors.TransportError(f"HTTP transport failed: {safe}", action=action) from exc
            except TimeoutError as exc:
                raise errors.TransportError("HTTP request timed out", action=action) from exc

        if not isinstance(body, dict) or "err" not in body:
            raise errors.TransportError(f"Malformed envelope: {body!r}", action=action)
        return body

    async def public_request(
        self,
        action: str,
        params: Mapping[str, object],
        *,
        password_hash: str,
    ) -> Any:
        """Unauthenticated request — used only for ``authSource`` (login)."""
        merged = {"action": action, **params}
        payload = signing.build_public_payload(password_hash, merged)
        url = self._build_url("public", payload)
        body = await self._send(url, action=action)
        if body["err"] != 0:
            raise errors.from_envelope(body["err"], body.get("desc", ""), action)
        return body["dat"]

    async def ppr_login(self, username: str, *, password_hash: str) -> dict[str, Any]:
        """Login through the PPR service the DESS web app uses since Dec 2026.

        Returns the ``data`` object (``token``, ``secret``, ``uid``, ``usr``, ...).
        Its token/secret pair signs the regular ``?action=`` requests exactly like
        the legacy ``authSource`` pair. Accounts migrated to the new platform get
        ``ERR_SIGN`` with a legacy-login token, so this login is tried first.
        """
        payload = signing.build_ppr_login_payload(username, password_hash, self._company_key)
        headers = {
            "Content-Type": "application/json",
            "project": "DESS",
            "i18n": "en_US",
            "Referer": "https://www.dessmonitor.com/",
            "User-Agent": self._headers["User-Agent"],
        }
        session = await self._get_session()
        async with self._semaphore:
            try:
                async with session.post(
                    self._ppr_login_url, json=payload, headers=headers, timeout=self._timeout,
                ) as resp:
                    if resp.status >= 400:
                        raise errors.TransportError(
                            f"HTTP {resp.status} {resp.reason or ''}".rstrip(),
                            code=resp.status,
                            action="pprAuthSource",
                        )
                    try:
                        body = await resp.json(content_type=None)
                    except ValueError as exc:
                        raise errors.TransportError(
                            f"Non-JSON response: {exc}", code=resp.status, action="pprAuthSource",
                        ) from exc
            except aiohttp.ClientError as exc:
                raise errors.TransportError(
                    f"HTTP transport failed: {exc}", action="pprAuthSource",
                ) from exc
            except TimeoutError as exc:
                raise errors.TransportError(
                    "HTTP request timed out", action="pprAuthSource",
                ) from exc

        if not isinstance(body, dict) or "code" not in body:
            raise errors.TransportError(f"Malformed envelope: {body!r}", action="pprAuthSource")
        data = body.get("data")
        if body["code"] != 0 or not isinstance(data, dict) or not data.get("token") or not data.get("secret"):
            message = body.get("message") or body.get("errorMessage") or "login failed"
            raise errors.ApiError(
                f"{message} (code={body['code']}, action=pprAuthSource)",
                code=body["code"],
                action="pprAuthSource",
            )
        return data

    async def authenticated_request(
        self,
        action: str,
        params: Mapping[str, object] | None = None,
        *,
        token: str,
        secret: str,
        endpoint: Endpoint = "public",
        raise_on_error: bool = True,
    ) -> Any:
        """Signed request using a valid ``token``/``secret`` pair.

        When ``raise_on_error=False`` the raw envelope is returned on non-zero ``err``,
        so callers can introspect codes that aren't fatal in their context (e.g. some
        ``queryDeviceCtrlValue`` calls return non-zero for unsupported params).
        """
        merged = {"action": action, **(params or {})}
        payload = signing.build_authenticated_payload(token, secret, merged)
        url = self._build_url(endpoint, payload)
        body = await self._send(url, action=action)
        if body["err"] == 0:
            return body["dat"]
        if raise_on_error:
            raise errors.from_envelope(body["err"], body.get("desc", ""), action)
        return body
