"""Dedicated aiohttp session for the DESS cloud with long-lived keep-alive.

Home Assistant's shared connector keeps aiohttp's default 15 s idle keep-alive,
so with a 60 s poll every tick opened fresh TCP + TLS connections to the Hong
Kong server. On lossy routes the SYN alone can take 15-30 s (issue #117) and
most polls hit the connect timeout. The DESS nginx keeps idle connections open
for well over three minutes, so holding ours for two minutes lets every
regular tick reuse an established connection instead of reconnecting.
"""
from __future__ import annotations

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import ssl as ssl_util

from custom_components.dess_monitor.sdk.http import DEFAULT_MAX_CONCURRENT

# Longer than the default main poll (60 s) so consecutive ticks reuse the
# connection; short enough that a home router's NAT mapping is still alive.
CLOUD_KEEPALIVE_SECONDS = 120


@callback
def async_create_cloud_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Return a new session the caller owns and must close on unload."""
    connector = aiohttp.TCPConnector(
        ssl=ssl_util.client_context(),
        keepalive_timeout=CLOUD_KEEPALIVE_SECONDS,
        # Matches the SDK's request semaphore: no more sockets than requests.
        limit_per_host=DEFAULT_MAX_CONCURRENT,
    )
    return aiohttp.ClientSession(connector=connector)
