"""Fixes ported from gvigroux/hon after the fork point."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import STATE_OFF

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.hon import climate as hon_climate
from custom_components.hon import water_heater as hon_wh
from custom_components.hon.binary_sensor import (
    HonBaseDishWasherDoorStatus,
    HonHobZoneHotStatus,
    async_setup_entry as binary_setup,
)
from custom_components.hon.const import DOMAIN
from custom_components.hon.device import HonDevice
from custom_components.hon.hon import HonConnection
from custom_components.hon.parameter import HonParameterRange
from custom_components.hon.sensor import (
    HonHobZoneCompositeTimer,
    async_setup_entry as sensor_setup,
)
from custom_components.hon.switch import HonSwitchEntity, SWITCH_DESCRIPTIONS


def _appliance(type_id, type_name, mac="00-00-00-00-00-09"):
    return {
        "brand": "haier",
        "applianceTypeName": type_name,
        "applianceTypeId": type_id,
        "macAddress": mac,
        "modelName": "M",
        "applianceModelId": "1",
        "serialNumber": "S",
        "fwVersion": "1",
        "nickName": "Thing",
        "code": "c",
        "eepromId": "e",
    }


def _range(lo, hi, step, default):
    return {
        "typology": "range",
        "minimumValue": str(lo),
        "maximumValue": str(hi),
        "incrementValue": str(step),
        "defaultValue": str(default),
    }


async def _device(appliance, parameters, commands=None):
    hon = MagicMock()
    hon.load_commands = AsyncMock(
        return_value=commands or {"applianceModel": {}, "options": {}, "dictionaryId": "x"}
    )
    dev = HonDevice(hon, MagicMock(), appliance)
    await dev.load_commands()
    dev._attributes = {"parameters": dict(parameters)}
    return dev


def _coordinator(dev):
    coordinator = MagicMock()
    coordinator.device = dev
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_set = AsyncMock()
    return coordinator


async def _setup(setup, appliance, dev):
    hon = MagicMock()
    hon.appliances = [appliance]
    hon.async_get_coordinator = AsyncMock(return_value=_coordinator(dev))
    entry = MagicMock()
    entry.entry_id = "u"
    hass = MagicMock()
    hass.data = {DOMAIN: {"u": hon}}
    added = []
    await setup(hass, entry, lambda ents: added.extend(ents))
    return added


# --- parameter.py -----------------------------------------------------------

def test_range_without_bounds_or_step():
    param = HonParameterRange("x", {"typology": "range"})
    assert (param.min, param.max, param.step) == (0, 0, 1)


def test_range_with_zero_step_falls_back_to_one():
    param = HonParameterRange("x", {"minimumValue": "1", "maximumValue": "5", "incrementValue": "0"})
    assert param.step == 1


# --- device.py / hon.py: appliances without commands ------------------------

@pytest.mark.asyncio
async def test_device_without_command_set_loads_quietly(caplog):
    hon = MagicMock()
    hon.load_commands = AsyncMock(return_value={})
    dev = HonDevice(hon, MagicMock(), _appliance(25, "TV"))
    await dev.load_commands()
    assert dev.commands == {}
    assert "Unable to load device commands" not in caplog.text


class _Resp:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _connection(resp):
    conn = HonConnection.__new__(HonConnection)
    conn._ensure_session = AsyncMock()
    conn._cognitoToken = conn._id_token = "t"
    conn._session = MagicMock()
    conn._session.get = MagicMock(return_value=resp)
    return conn


@pytest.mark.asyncio
@pytest.mark.parametrize("resp", [
    _Resp(500, {}),
    _Resp(200, {"payload": {}}),
    _Resp(200, {"payload": {"foo": 1}}),             # no resultCode at all
    _Resp(200, {"payload": {"resultCode": "1"}}),
])
async def test_load_commands_failures_return_empty(resp):
    assert await _connection(resp).load_commands(_appliance(1, "WM")) == {}


@pytest.mark.asyncio
async def test_load_commands_tolerates_missing_series():
    conn = _connection(_Resp(200, {"payload": {"resultCode": "0", "applianceModel": {}}}))
    appliance = _appliance(1, "WM")
    appliance.pop("series", None)
    assert await conn.load_commands(appliance) == {"applianceModel": {}}
    assert conn._session.get.call_args.kwargs["params"]["series"] == ""


# --- hon.py: program name for washers ----------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("type_name,expected", [("WM", "PROGRAMS.WM_WD.COTTON"), ("OV", None)])
async def test_start_program_sends_app_program_name(type_name, expected):
    resp = _Resp(200, {"payload": {"resultCode": "0"}})
    conn = _connection(resp)
    conn._mobile_id = "m"
    conn._session.post = MagicMock(return_value=resp)
    device = MagicMock(mac_address="aa", appliance_type=type_name, commands_options={})
    assert await conn.send_command(device, "startProgram", {"program": "cotton"}, {})
    sent = conn._session.post.call_args.kwargs["json"]
    assert sent.get("programName") == expected


# --- binary_sensor.py --------------------------------------------------------

@pytest.mark.asyncio
async def test_dishwasher_door_unavailable_while_disconnected():
    appliance = _appliance(9, "DW")
    dev = await _device(appliance, {"doorStatus": "1"})
    dev._attributes["lastConnEvent"] = {"category": "DISCONNECTED"}
    added = await _setup(binary_setup, appliance, dev)
    door = next(e for e in added if isinstance(e, HonBaseDishWasherDoorStatus))
    assert door.is_on is True
    assert door.available is False
    dev._attributes["lastConnEvent"] = {"category": "CONNECTED"}
    assert door.available is True


@pytest.mark.asyncio
async def test_hob_zone_entities():
    appliance = _appliance(3, "IH")
    params = {"hotStatusZ2": "1", "powerZ2": "7", "remainingTimeHHZ2": "1", "remainingTimeMMZ2": "5"}
    dev = await _device(appliance, params)
    binaries = await _setup(binary_setup, appliance, dev)
    hot = next(e for e in binaries if isinstance(e, HonHobZoneHotStatus))
    assert hot.is_on is True
    sensors = await _setup(sensor_setup, appliance, dev)
    timer = next(e for e in sensors if isinstance(e, HonHobZoneCompositeTimer))
    assert timer.native_value == 65
    assert any(e.name.endswith("Zone 2 Level") and e.native_value == 7 for e in sensors)


@pytest.mark.asyncio
async def test_hood_wind_speed_sensor():
    appliance = _appliance(16, "HO")
    dev = await _device(appliance, {"windSpeed": "3"})
    sensors = await _setup(sensor_setup, appliance, dev)
    assert any(e.name.endswith("Wind speed") for e in sensors)


# --- climate.py ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_offline_climate_reports_unknown_temperatures():
    appliance = {**_appliance(11, "AC"), "connectivity": "wifi"}
    dev = await _device(appliance, {"onOffStatus": "0", "machMode": "0", "windSpeed": "5"}, {
        "applianceModel": {}, "options": {}, "dictionaryId": "x",
        "settings": {"parameters": {
            "tempSel": _range(16, 30, 1, 24),
            "windSpeed": {"typology": "enum", "enumValues": ["1", "2", "3", "5"], "defaultValue": "5"},
        }},
    })
    # What an offline unit reports.
    dev._attributes["parameters"].update({"tempSel": None, "tempIndoor": None})
    hass = MagicMock()
    hass.data = {DOMAIN: {"u": MagicMock()}}
    entity = hon_climate.HonClimateEntity(hass, _coordinator(dev), MagicMock(entry_id="u"), appliance)
    # Used to raise TypeError on float(None) and abort the whole platform.
    assert entity.current_temperature is None


@pytest.mark.asyncio
async def test_one_broken_climate_does_not_drop_the_others(monkeypatch):
    good, bad = _appliance(11, "AC", "aa"), _appliance(11, "AC", "bb")

    class Fake:
        def __init__(self, hass, coordinator, entry, appliance):
            if appliance is bad:
                raise TypeError("boom")
            self.appliance = appliance

    monkeypatch.setattr(hon_climate, "HonClimateEntity", Fake)
    monkeypatch.setattr(hon_climate.entity_platform, "async_get_current_platform", MagicMock())
    hon = MagicMock()
    hon.appliances = [bad, good]
    hon.async_get_coordinator = AsyncMock()
    entry = MagicMock(entry_id="u")
    hass = MagicMock()
    hass.data = {DOMAIN: {"u": hon}}
    added = []
    await hon_climate.async_setup_entry(hass, entry, lambda ents: added.extend(ents))
    assert [e.appliance for e in added] == [good]


# --- water_heater.py: Normal mode ---------------------------------------------

def _wh_commands(programs):
    return {
        "applianceModel": {}, "options": {}, "dictionaryId": "x",
        "settings": {"parameters": {"tempSel": _range(30, 75, 1, 50)}},
        "startProgram": {
            f"startProgram.{p}": {"parameters": {"tempSel": _range(30, 75, 1, 50)}} for p in programs
        },
    }


@pytest.mark.asyncio
async def test_water_heater_normal_mode():
    appliance = _appliance(10, "WH")
    dev = await _device(appliance, {"onOffStatus": "1", "machMode": "0", "tempSel": "50", "temp": "40"},
                        _wh_commands(["normal", "eco"]))
    coordinator = _coordinator(dev)
    entity = hon_wh.HonWaterHeaterEntity(MagicMock(), coordinator, MagicMock(), appliance)
    assert entity.operation_list == [STATE_OFF, "Normal", "Eco"]
    assert entity.current_operation == "Normal"

    entity.start_watcher = MagicMock()
    entity.async_write_ha_state = MagicMock()
    await entity.async_set_operation_mode("Eco")
    coordinator.async_set.assert_awaited_once_with({"onOffStatus": "1", "machMode": "1"})


# --- switch.py ------------------------------------------------------------------

def _switch(dev, key):
    description, invert = next((d, i) for d, i in SWITCH_DESCRIPTIONS if d.key == key)
    coordinator = _coordinator(dev)
    entity = HonSwitchEntity(MagicMock(), coordinator, MagicMock(), _appliance(6, "WC"), description, invert)
    entity.async_write_ha_state = MagicMock()
    return entity, coordinator


@pytest.mark.asyncio
async def test_light_switch_sends_only_light_status():
    dev = await _device(_appliance(6, "WC"), {"lightStatus": "0", "tempSelZ1": "12"}, {
        "applianceModel": {}, "options": {}, "dictionaryId": "x",
        "settings": {"parameters": {
            "lightStatus": _range(0, 1, 1, 0),
            "tempSelZ1": _range(5, 20, 1, 5),
        }},
    })
    dev._hon.send_command = AsyncMock()
    entity, coordinator = _switch(dev, "lightStatus")
    await entity.async_turn_on()
    coordinator.async_set.assert_awaited_once_with({"lightStatus": "1"})
    dev._hon.send_command.assert_not_awaited()
    assert entity.is_on


@pytest.mark.asyncio
async def test_echo_status_survives_a_cloud_refresh():
    dev = await _device(_appliance(11, "AC"), {"echoStatus": "1"})
    dev.set("echoStatus", "0")
    # A refresh replaces the attributes with the stale cloud value.
    dev._hon.async_get_context = AsyncMock(return_value={
        "shadow": {"parameters": {"echoStatus": {"parNewVal": "1"}}},
    })
    await dev.load_context()
    assert dev.get("echoStatus") == "0"
