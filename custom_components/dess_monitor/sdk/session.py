from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

from . import errors
from .http import Endpoint, HttpClient
from .models import Auth, Credentials
from .storage import InMemoryTokenStorage, TokenStorage

_LOGGER = logging.getLogger(__name__)

_DEFAULT_REFRESH_MARGIN_SECONDS = 3600
_PPR_TOKEN_LIFETIME_SECONDS = 86400
# err=4 ERR_SIGN: a token from the legacy login on an account migrated to the
# PPR platform (#114). A fresh login replaces it, so retry like err=10.
_SIGN_ERROR_CODE = 4
_SIGN_RETRY_MIN_TOKEN_AGE_SECONDS = 300


class Session:
    """Token-aware wrapper around :class:`HttpClient`.

    Caches the current :class:`Auth`, persists it via :class:`TokenStorage`,
    refreshes proactively before ``expire``, and retries once on :class:`AuthError`
    by forcing a fresh login.
    """

    def __init__(
        self,
        http: HttpClient,
        credentials: Credentials,
        *,
        storage: TokenStorage | None = None,
        refresh_margin_seconds: int = _DEFAULT_REFRESH_MARGIN_SECONDS,
    ) -> None:
        self._http = http
        self._credentials = credentials
        self._storage: TokenStorage = storage or InMemoryTokenStorage()
        self._refresh_margin = refresh_margin_seconds
        self._lock = asyncio.Lock()
        self._auth: Auth | None = None
        self._loaded = False

    @property
    def http(self) -> HttpClient:
        return self._http

    @property
    def credentials(self) -> Credentials:
        return self._credentials

    def _is_valid(self, auth: Auth | None) -> bool:
        if auth is None:
            return False
        return int(time.time()) < (auth.issued_at + auth.expire - self._refresh_margin)

    async def _login(self) -> Auth:
        """Log in via the PPR service first, falling back to legacy ``authSource``.

        Since Dec 2026 the DESS web app logs in through the PPR (ValueClouds)
        service; accounts migrated there get ``ERR_SIGN`` on every request signed
        with a legacy-login token (#114). Its token works for non-migrated
        accounts too, so it is always tried first. Any PPR failure falls back to
        the legacy login, whose errors (wrong password, unknown user) are what
        callers already handle.
        """
        try:
            dat = await self._http.ppr_login(
                self._credentials.username, password_hash=self._credentials.password_hash,
            )
            auth = Auth(
                token=str(dat["token"]),
                secret=str(dat["secret"]),
                # The PPR login carries no expiry; refresh daily, and an
                # earlier server-side expiry still triggers a re-login (err=10).
                expire=int(dat.get("expire") or _PPR_TOKEN_LIFETIME_SECONDS),
                uid=str(dat.get("uid", "")),
                usr=str(dat.get("usr") or self._credentials.username),
                issued_at=int(time.time()),
            )
        except errors.DessmonitorError as exc:
            _LOGGER.debug("PPR login failed (%s) — falling back to legacy authSource", exc)
            auth = await self._legacy_login()
        await self._storage.save(auth)
        return auth

    async def _legacy_login(self) -> Auth:
        params = {
            "usr": self._credentials.username,
            "source": "1",
            "company-key": self._http.company_key,
        }
        dat = await self._http.public_request(
            "authSource", params, password_hash=self._credentials.password_hash
        )
        return Auth(
            token=dat["token"],
            secret=dat["secret"],
            expire=int(dat["expire"]),
            uid=dat["uid"],
            usr=dat["usr"],
            issued_at=int(time.time()),
        )

    async def get_auth(
        self, *, force_refresh: bool = False, rejected_token: str | None = None,
    ) -> Auth:
        """Return a valid :class:`Auth`, refreshing if expired or ``force_refresh``.

        ``rejected_token`` is the token the caller just saw rejected: when a
        concurrent caller already replaced it, the fresh one is returned
        instead of logging in again. Without this, N parallel requests failing
        with the same expired token triggered N back-to-back logins and hit the
        cloud's rate limit (err=3/9).
        """
        async with self._lock:
            if not self._loaded:
                self._loaded = True
                self._auth = await self._storage.load()
            if (
                rejected_token is not None
                and self._auth is not None
                and self._auth.token != rejected_token
                and self._is_valid(self._auth)
            ):
                return self._auth
            if not force_refresh and self._is_valid(self._auth):
                assert self._auth is not None
                return self._auth
            self._auth = await self._login()
            return self._auth

    async def invalidate(self) -> None:
        async with self._lock:
            self._auth = None
            await self._storage.clear()

    async def request(
        self,
        action: str,
        params: Mapping[str, object] | None = None,
        *,
        endpoint: Endpoint = "public",
        raise_on_error: bool = True,
    ) -> Any:
        """Authenticated request with one automatic re-login on :class:`AuthError`."""
        auth = await self.get_auth()
        try:
            return await self._http.authenticated_request(
                action,
                params,
                token=auth.token,
                secret=auth.secret,
                endpoint=endpoint,
                raise_on_error=raise_on_error,
            )
        except errors.ApiError as exc:
            if not isinstance(exc, errors.AuthError) and not (
                exc.code == _SIGN_ERROR_CODE
                # A token that is itself fresh won't be fixed by another login:
                # don't hammer authSource (rate limit err=3/9) on a persistent ERR_SIGN.
                and int(time.time()) - auth.issued_at > _SIGN_RETRY_MIN_TOKEN_AGE_SECONDS
            ):
                raise
            _LOGGER.info(
                "Auth token rejected (action=%s, err=%s) — re-authenticating", action, exc.code,
            )
            auth = await self.get_auth(force_refresh=True, rejected_token=auth.token)
            return await self._http.authenticated_request(
                action,
                params,
                token=auth.token,
                secret=auth.secret,
                endpoint=endpoint,
                raise_on_error=raise_on_error,
            )
