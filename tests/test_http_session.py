"""Dedicated DESS cloud session: long keep-alive, closed with the entry (#117)."""
from __future__ import annotations

import pytest

pytest.importorskip("pytest_homeassistant_custom_component.common")

from custom_components.dess_monitor.http_session import (
    CLOUD_KEEPALIVE_SECONDS,
    async_create_cloud_session,
)
from custom_components.dess_monitor.sdk.http import DEFAULT_MAX_CONCURRENT


async def test_keepalive_outlives_default_poll(hass):
    session = async_create_cloud_session(hass)
    try:
        # aiohttp's default is 15 s, which forced a reconnect every 60 s tick.
        assert session.connector._keepalive_timeout == CLOUD_KEEPALIVE_SECONDS
        assert CLOUD_KEEPALIVE_SECONDS > 60
        assert session.connector.limit_per_host == DEFAULT_MAX_CONCURRENT
    finally:
        await session.close()


async def test_each_call_returns_own_session(hass):
    first = async_create_cloud_session(hass)
    second = async_create_cloud_session(hass)
    try:
        assert first is not second
        assert first.connector is not second.connector
    finally:
        await first.close()
        await second.close()
