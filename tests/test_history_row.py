"""Tests for ``api.history.history_row_block`` — newest one-day-history row → pars block.

The fixture is a trimmed copy of a real ``queryDeviceDataOneDayPaging`` reply
for devcode 6416 (Anern / Daxtromn 10.2), attached to issue #46: PV2 lives only
in this history, never in the live responses (issues #46, #103).
"""
from __future__ import annotations

import copy

import pytest

from custom_components.dess_monitor.api.history import history_row_block
from custom_components.dess_monitor.mapping import InMemoryMappingStorage, MappingDiscovery

_DAT_6416 = {
    "total": 183,
    "page": 0,
    "pagesize": 15,
    "title": [
        {"title": "id", "isDisplay": 1},
        {"title": "Timestamp", "isDisplay": 1},
        {"title": "PV2 input voltage", "unit": "V", "isDisplay": 0},
        {"title": "PV2 input power", "unit": "W", "isDisplay": 0},
        {"title": "Working State", "isDisplay": 0},
        {"title": "AC Input Voltage", "unit": "V", "isDisplay": 1},
        {"title": "PV1 Input Voltage", "unit": "V", "isDisplay": 0},
        {"title": "PV1 Input Power", "unit": "W", "isDisplay": 0},
        {"title": "PV total Power", "unit": "W", "isDisplay": 1},
        {"title": "Output Voltage", "unit": "V", "isDisplay": 0},
        {"title": "Output Voltage", "unit": "V", "isDisplay": 0},
    ],
    "row": [
        {"realtime": False, "field": [
            "0112788650bdee8f373c965fb8e47e3e", "2026-05-11 14:40:31",
            "377.4", "1622", "Invert Mode", "0.0", "425.8", "711", "2333", "230.1", "0.0",
        ]},
        {"realtime": False, "field": [
            "5172270eae15a7c37474486b68fba8c6", "2026-05-11 14:35:42",
            "292.6", "692", "Invert Mode", "0.0", "322.8", "759", "1451", "229.9", "0.0",
        ]},
    ],
}


def _by_par(block):
    return {p["par"]: p for p in block["parameter"]}


class TestHistoryRowBlock:
    def test_takes_newest_row_with_titles_and_units(self):
        block = history_row_block(_DAT_6416)
        assert block["ts"] == "2026-05-11 14:40:31"
        pars = _by_par(block)
        assert pars["PV2 input voltage"] == {"par": "PV2 input voltage", "val": "377.4", "unit": "V"}
        assert pars["PV2 input power"]["val"] == "1622"
        assert pars["Working State"] == {"par": "Working State", "val": "Invert Mode"}

    def test_skips_bookkeeping_columns(self):
        pars = _by_par(history_row_block(_DAT_6416))
        assert "id" not in pars and "Timestamp" not in pars

    def test_duplicate_title_keeps_first_column(self):
        pars = _by_par(history_row_block(_DAT_6416))
        assert pars["Output Voltage"]["val"] == "230.1"
        assert [p["par"] for p in history_row_block(_DAT_6416)["parameter"]].count("Output Voltage") == 1

    def test_placeholders_dropped(self):
        dat = copy.deepcopy(_DAT_6416)
        dat["row"][0]["field"][2] = "--"
        dat["row"][0]["field"][3] = ""
        pars = _by_par(history_row_block(dat))
        assert "PV2 input voltage" not in pars and "PV2 input power" not in pars

    @pytest.mark.parametrize("dat", [
        None,
        [],
        {"title": [], "row": []},
        {"title": _DAT_6416["title"], "row": []},  # just after local midnight
        {"title": _DAT_6416["title"]},
        {"title": _DAT_6416["title"], "row": [{"realtime": False}]},
        {"title": "x", "row": [{"field": []}]},
    ])
    def test_empty_or_malformed_returns_none(self, dat):
        assert history_row_block(dat) is None

    def test_short_field_list_tolerated(self):
        dat = copy.deepcopy(_DAT_6416)
        dat["row"][0]["field"] = dat["row"][0]["field"][:4]
        pars = _by_par(history_row_block(dat))
        assert set(pars) == {"PV2 input voltage", "PV2 input power"}


class TestDiscoveryOverHistoryRow:
    """The block plugs into MappingDiscovery as the lowest-priority haystack."""

    def test_pv2_resolves_from_history_row(self):
        d = MappingDiscovery(InMemoryMappingStorage())
        data = {"last_data": {"pars": {}}, "history_row": history_row_block(_DAT_6416)}
        assert d.resolve("PN", "pv2_voltage", data) == pytest.approx(377.4)
        assert d.resolve("PN", "pv2_power", data) == pytest.approx(1622.0)

    def test_live_data_wins_over_history_row(self):
        d = MappingDiscovery(InMemoryMappingStorage())
        data = {
            "last_data": {"pars": [{"id": "PV2 Input Voltage", "par": "PV2 Input Voltage", "val": "300.0"}]},
            "history_row": history_row_block(_DAT_6416),
        }
        assert d.resolve("PN", "pv2_voltage", data) == pytest.approx(300.0)

    def test_pars_wins_over_history_row(self):
        d = MappingDiscovery(InMemoryMappingStorage())
        data = {
            "pars": {"parameter": [{"par": "PV2 Input Voltage", "val": "310.0", "status": 1}]},
            "history_row": history_row_block(_DAT_6416),
        }
        assert d.resolve("PN", "pv2_voltage", data) == pytest.approx(310.0)
