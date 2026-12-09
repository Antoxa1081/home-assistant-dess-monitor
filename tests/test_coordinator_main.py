"""Unit tests for ``coordinators.coordinator`` (MainCoordinator + pure helpers).

Pure helpers (``safe_call``, ``_clamp``, ``_action_of``) are exercised directly.
The coordinator tests build a real ``DeviceCache`` and a ``Mock`` client whose
async surface is driven by ``AsyncMock`` methods, with a ``MockConfigEntry``
added to ``hass`` so ``config_entry.options`` works.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("pytest_homeassistant_custom_component.common")

from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dess_monitor.coordinators import coordinator as coord_mod
from custom_components.dess_monitor.coordinators.coordinator import (
    MainCoordinator,
    _action_of,
    _clamp,
    safe_call,
)
from custom_components.dess_monitor.device_cache import DeviceCache
from custom_components.dess_monitor.sdk import ApiError, AuthError, TransportError


def _device(pn="PN1", sn="SN1", devcode=2376, devaddr=1, status=0, uid="u1",
            devalias="Inv 1"):
    return {
        "pn": pn,
        "sn": sn,
        "devcode": devcode,
        "devaddr": devaddr,
        "status": status,
        "uid": uid,
        "devalias": devalias,
    }


def _make_client(devices=None):
    """A Mock client with the async surface MainCoordinator touches."""
    if devices is None:
        devices = [_device()]
    client = Mock()
    client.session.get_auth = AsyncMock(return_value={"token": "t"})
    client.session.invalidate = AsyncMock(return_value=None)
    client.devices.list = AsyncMock(return_value=devices)
    client.devices.last_data = AsyncMock(return_value={"ld": 1})
    client.devices.energy_flow = AsyncMock(return_value={"ef": 1})
    client.devices.pars = AsyncMock(return_value={"pars": 1})
    client.control.get_fields = AsyncMock(return_value={"field": [{"id": "x"}]})
    client.control.get_value = AsyncMock(return_value={"val": "SBU"})
    return client


def _make_entry(hass, *, data=None, options=None):
    entry = MockConfigEntry(
        domain="dess_monitor",
        data=data or {"username": "tester", "password_hash": "0" * 40},
        options=options or {},
    )
    entry.add_to_hass(hass)
    return entry


def _make_coordinator(hass, *, options=None, devices=None, client=None):
    entry = _make_entry(hass, options=options)
    client = client or _make_client(devices=devices)
    cache = DeviceCache(hass, entry.entry_id)
    coord = MainCoordinator(hass, entry, client, cache)
    return coord, entry, client, cache


# --------------------------------------------------------------------------- #
# safe_call
# --------------------------------------------------------------------------- #

class TestSafeCall:
    async def test_returns_awaited_value(self):
        async def ok():
            return 42

        assert await safe_call(ok()) == 42

    async def test_default_on_transport_error(self):
        async def boom():
            raise TransportError("wire down")

        assert await safe_call(boom(), default={"d": 1}) == {"d": 1}

    async def test_default_on_timeout(self):
        async def boom():
            raise TimeoutError()

        assert await safe_call(boom(), default="X") == "X"

    async def test_default_on_api_error(self):
        async def boom():
            raise ApiError("err=3", code=3)

        assert await safe_call(boom(), default=[]) == []

    async def test_auth_error_is_swallowed_as_api_error_subclass(self):
        # AuthError subclasses ApiError, so safe_call swallows it too.
        async def boom():
            raise AuthError("err=10", code=10)

        assert await safe_call(boom(), default=None) is None

    async def test_default_on_generic_exception(self):
        async def boom():
            raise ValueError("nope")

        assert await safe_call(boom(), default="fallback") == "fallback"

    async def test_default_defaults_to_none(self):
        async def boom():
            raise TransportError("x")

        assert await safe_call(boom()) is None


# --------------------------------------------------------------------------- #
# _action_of
# --------------------------------------------------------------------------- #

class TestActionOf:
    def test_uses_action_attribute(self):
        err = ApiError("boom", code=3, action="queryDeviceParsEs")
        assert _action_of(err) == "queryDeviceParsEs"

    def test_falls_back_to_class_name_when_action_none(self):
        err = TransportError("boom")
        assert _action_of(err) == "TransportError"

    def test_falls_back_for_plain_exception(self):
        assert _action_of(ValueError("x")) == "ValueError"


# --------------------------------------------------------------------------- #
# _clamp
# --------------------------------------------------------------------------- #

class TestClamp:
    def test_within_range(self):
        assert _clamp(50, 30, 900) == 50

    def test_below_low(self):
        assert _clamp(5, 30, 900) == 30

    def test_above_high(self):
        assert _clamp(5000, 30, 900) == 900

    def test_float_truncates_via_int(self):
        assert _clamp(60.9, 30, 900) == 60

    def test_numeric_string_coerced(self):
        assert _clamp("45", 30, 900) == 45

    def test_non_numeric_returns_low(self):
        assert _clamp("abc", 30, 900) == 30

    def test_none_returns_low(self):
        assert _clamp(None, 30, 900) == 30


# --------------------------------------------------------------------------- #
# MainCoordinator construction / update interval clamping
# --------------------------------------------------------------------------- #

class TestInterval:
    def test_default_interval(self, hass):
        coord, *_ = _make_coordinator(hass)
        assert coord.update_interval.total_seconds() == 60

    def test_interval_clamped_below_min(self, hass):
        coord, *_ = _make_coordinator(hass, options={"main_update_interval": 1})
        assert coord.update_interval.total_seconds() == 30

    def test_interval_clamped_above_max(self, hass):
        coord, *_ = _make_coordinator(hass, options={"main_update_interval": 99999})
        assert coord.update_interval.total_seconds() == 900

    def test_interval_non_numeric_falls_to_min(self, hass):
        coord, *_ = _make_coordinator(hass, options={"main_update_interval": "x"})
        assert coord.update_interval.total_seconds() == 30

    def test_update_timeout_fits_two_timed_out_live_calls(self, hass):
        # last_data and energy_flow run back to back per device (#117).
        from custom_components.dess_monitor.sdk.http import REQUEST_TIMEOUT_SECONDS
        coord, *_ = _make_coordinator(hass)
        assert coord._update_timeout >= 2 * REQUEST_TIMEOUT_SECONDS

    def test_update_timeout_follows_long_interval(self, hass):
        coord, *_ = _make_coordinator(hass, options={"main_update_interval": 600})
        assert coord._update_timeout == 600


# --------------------------------------------------------------------------- #
# get_active_devices
# --------------------------------------------------------------------------- #

class TestGetActiveDevices:
    async def test_filters_status_1(self, hass):
        devices = [
            _device(pn="A", uid="ua", status=0),
            _device(pn="B", uid="ub", status=1),  # inactive
            _device(pn="C", uid="uc", status=2),
        ]
        coord, *_ = _make_coordinator(hass, devices=devices)
        active = await coord.get_active_devices()
        pns = {d["pn"] for d in active}
        assert pns == {"A", "C"}

    async def test_filters_by_options_devices_pn(self, hass):
        devices = [
            _device(pn="A", uid="ua"),
            _device(pn="B", uid="ub"),
        ]
        coord, *_ = _make_coordinator(
            hass, devices=devices, options={"devices": ["A"]}
        )
        active = await coord.get_active_devices()
        assert [d["pn"] for d in active] == ["A"]

    async def test_filters_by_options_devices_uid(self, hass):
        devices = [
            _device(pn="A", uid="ua"),
            _device(pn="B", uid="ub"),
        ]
        coord, *_ = _make_coordinator(
            hass, devices=devices, options={"devices": ["ub"]}
        )
        active = await coord.get_active_devices()
        assert [d["pn"] for d in active] == ["B"]

    async def test_empty_devices_filter_returns_all_active(self, hass):
        devices = [_device(pn="A", uid="ua"), _device(pn="B", uid="ub")]
        coord, *_ = _make_coordinator(
            hass, devices=devices, options={"devices": []}
        )
        active = await coord.get_active_devices()
        assert {d["pn"] for d in active} == {"A", "B"}


# --------------------------------------------------------------------------- #
# _get_pars_cached
# --------------------------------------------------------------------------- #

class TestGetParsCached:
    async def test_first_call_fetches(self, hass):
        coord, _, client, _ = _make_coordinator(hass)
        identity = coord_mod.DeviceIdentity.from_dict(_device())
        result = await coord._get_pars_cached("PN1", identity)
        assert result == {"pars": 1}
        assert client.devices.pars.call_count == 1

    async def test_second_call_within_window_uses_cache(self, hass):
        coord, _, client, _ = _make_coordinator(hass)
        identity = coord_mod.DeviceIdentity.from_dict(_device())
        await coord._get_pars_cached("PN1", identity)
        result2 = await coord._get_pars_cached("PN1", identity)
        assert result2 == {"pars": 1}
        assert client.devices.pars.call_count == 1  # not re-fetched

    async def test_stale_cache_returned_when_fetch_returns_none(self, hass):
        coord, _, client, _ = _make_coordinator(hass)
        identity = coord_mod.DeviceIdentity.from_dict(_device())
        # Prime cache.
        await coord._get_pars_cached("PN1", identity)
        # Force the refresh window open and make the fetch yield None.
        coord._pars_refresh_seconds = 0
        client.devices.pars = AsyncMock(return_value=None)
        result = await coord._get_pars_cached("PN1", identity)
        assert result == {"pars": 1}  # stale value preserved

    async def test_returns_empty_when_fetch_fails_and_no_cache(self, hass):
        client = _make_client()
        client.devices.pars = AsyncMock(side_effect=TransportError("down"))
        coord, *_ = _make_coordinator(hass, client=client)
        identity = coord_mod.DeviceIdentity.from_dict(_device())
        result = await coord._get_pars_cached("PN1", identity)
        assert result == {}

    async def test_returns_empty_when_fetch_returns_none_and_no_cache(self, hass):
        client = _make_client()
        client.devices.pars = AsyncMock(return_value=None)
        coord, *_ = _make_coordinator(hass, client=client)
        identity = coord_mod.DeviceIdentity.from_dict(_device())
        result = await coord._get_pars_cached("PN1", identity)
        assert result == {}


# --------------------------------------------------------------------------- #
# _async_update_data
# --------------------------------------------------------------------------- #

# _get_history_row_cached (devcode 6416: PV2 only in the one-day history)
# --------------------------------------------------------------------------- #

_HISTORY_DAT = {
    "title": [
        {"title": "id"}, {"title": "Timestamp"},
        {"title": "PV2 input voltage", "unit": "V"}, {"title": "PV2 input power", "unit": "W"},
    ],
    "row": [{"field": ["x", "2026-05-11 14:40:31", "377.4", "1622"]}],
}


class TestGetHistoryRowCached:
    def _setup(self, hass, *, devcode=6416, result=_HISTORY_DAT):
        coord, _, client, _ = _make_coordinator(hass)
        client.devices.historical_data = AsyncMock(return_value=result)
        device = _device(devcode=devcode)
        return coord, client, device, coord_mod.DeviceIdentity.from_dict(device)

    async def test_other_devcodes_never_fetch(self, hass):
        coord, client, device, identity = self._setup(hass, devcode=2376)
        assert await coord._get_history_row_cached("PN1", identity, device) == {}
        client.devices.historical_data.assert_not_called()

    async def test_fetches_newest_row_for_6416(self, hass):
        coord, client, device, identity = self._setup(hass)
        block = await coord._get_history_row_cached("PN1", identity, device)
        assert {p["par"]: p["val"] for p in block["parameter"]} == {
            "PV2 input voltage": "377.4", "PV2 input power": "1622",
        }
        args, kwargs = client.devices.historical_data.call_args
        assert args[0] is identity
        assert len(args[1]) == 10  # YYYY-MM-DD
        assert kwargs == {"page": 0, "pagesize": 1}

    async def test_within_refresh_window_uses_cache(self, hass):
        coord, client, device, identity = self._setup(hass)
        first = await coord._get_history_row_cached("PN1", identity, device)
        assert await coord._get_history_row_cached("PN1", identity, device) == first
        assert client.devices.historical_data.call_count == 1

    async def test_failed_refetch_keeps_recent_row(self, hass, monkeypatch):
        coord, client, device, identity = self._setup(hass)
        clock = [1000.0]
        monkeypatch.setattr(coord_mod, "monotonic", lambda: clock[0])
        first = await coord._get_history_row_cached("PN1", identity, device)
        client.devices.historical_data = AsyncMock(return_value={"title": [], "row": []})
        clock[0] += coord._history_refresh_seconds + 1
        assert await coord._get_history_row_cached("PN1", identity, device) == first
        assert client.devices.historical_data.call_count == 1

    async def test_row_dropped_after_stale_window(self, hass, monkeypatch):
        coord, client, device, identity = self._setup(hass)
        clock = [1000.0]
        monkeypatch.setattr(coord_mod, "monotonic", lambda: clock[0])
        await coord._get_history_row_cached("PN1", identity, device)
        client.devices.historical_data = AsyncMock(side_effect=ApiError("boom", code=1))
        clock[0] += coord._stale_live_seconds + 1
        assert await coord._get_history_row_cached("PN1", identity, device) == {}

    async def test_failure_without_cache_waits_full_interval(self, hass, monkeypatch):
        coord, client, device, identity = self._setup(hass, result=None)
        clock = [1000.0]
        monkeypatch.setattr(coord_mod, "monotonic", lambda: clock[0])
        assert await coord._get_history_row_cached("PN1", identity, device) == {}
        clock[0] += 30
        assert await coord._get_history_row_cached("PN1", identity, device) == {}
        assert client.devices.historical_data.call_count == 1

    async def test_no_record_is_quiet(self, hass, caplog):
        coord, client, device, identity = self._setup(hass)
        client.devices.historical_data = AsyncMock(
            side_effect=ApiError("ERR_NO_RECORD", code=12, action="queryDeviceDataOneDayPaging")
        )
        assert await coord._get_history_row_cached("PN1", identity, device) == {}
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    async def test_bad_devcode_ignored(self, hass):
        coord, client, device, identity = self._setup(hass)
        device = {**device, "devcode": "n/a"}
        assert await coord._get_history_row_cached("PN1", identity, device) == {}


class TestAsyncUpdateData:
    async def test_happy_path_shape(self, hass):
        coord, _, client, _ = _make_coordinator(hass)
        data = await coord._async_update_data()
        assert set(data.keys()) == {"PN1"}
        entry = data["PN1"]
        assert set(entry.keys()) == {
            "last_data", "energy_flow", "pars", "history_row", "device",
            "ctrl_fields", "device_extra",
        }
        assert entry["last_data"] == {"ld": 1}
        assert entry["energy_flow"] == {"ef": 1}
        assert entry["pars"] == {"pars": 1}
        assert entry["history_row"] == {}  # devcode 2376: no history polling
        assert entry["device"]["pn"] == "PN1"
        assert entry["ctrl_fields"] == [{"id": "x"}]
        # devcode 2376 -> output priority resolver returns None without a call.
        assert entry["device_extra"] == {"output_priority": None}

    async def test_stale_live_data_reused(self, hass):
        coord, _, client, _ = _make_coordinator(hass)
        # First tick: real data populates _last_device_data.
        first = await coord._async_update_data()
        assert first["PN1"]["last_data"] == {"ld": 1}
        # Second tick: live calls come back empty; within STALE window the
        # previous tick's values are reused.
        client.devices.last_data = AsyncMock(return_value={})
        client.devices.energy_flow = AsyncMock(return_value={})
        second = await coord._async_update_data()
        assert second["PN1"]["last_data"] == {"ld": 1}
        assert second["PN1"]["energy_flow"] == {"ef": 1}

    async def test_auth_error_invalidates_and_raises_update_failed(self, hass):
        client = _make_client()
        # AuthError raised at the top level (get_active_devices -> devices.list).
        client.devices.list = AsyncMock(side_effect=AuthError("err=10", code=10))
        coord, *_ = _make_coordinator(hass, client=client)
        with pytest.raises(UpdateFailed):
            await coord._async_update_data()
        assert client.session.invalidate.await_count == 1

    async def test_transport_error_becomes_update_failed(self, hass):
        client = _make_client()
        client.devices.list = AsyncMock(side_effect=TransportError("blip"))
        coord, *_ = _make_coordinator(hass, client=client)
        with pytest.raises(UpdateFailed):
            await coord._async_update_data()
        assert client.session.invalidate.await_count == 0

    async def test_api_error_becomes_update_failed(self, hass):
        client = _make_client()
        client.devices.list = AsyncMock(side_effect=ApiError("err=6000", code=6000))
        coord, *_ = _make_coordinator(hass, client=client)
        with pytest.raises(UpdateFailed):
            await coord._async_update_data()
        assert client.session.invalidate.await_count == 0
