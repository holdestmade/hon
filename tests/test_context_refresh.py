"""A failed context refresh must not wipe the device state (gvigroux/hon#383)."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.hon.device import HonDevice
from custom_components.hon.hon import HonConnection

APPLIANCE = {
    "brand": "haier",
    "applianceTypeName": "WM",
    "applianceTypeId": 1,
    "macAddress": "00-00-00-00-00-01",
    "modelName": "M",
    "applianceModelId": "1",
    "serialNumber": "S",
    "fwVersion": "1",
    "nickName": "Washer",
}

GOOD = {
    "resultCode": "0",
    "lastConnEvent": {"category": "CONNECTED"},
    "shadow": {"parameters": {
        "machMode": {"parNewVal": "7", "lastUpdate": "2026-11-09T15:00:00Z"},
        "prPhase": {"parNewVal": "3"},
    }},
}


def _device(*responses):
    hon = MagicMock()
    hon.async_get_context = AsyncMock(side_effect=list(responses))
    return HonDevice(hon, MagicMock(), APPLIANCE)


@pytest.mark.asyncio
async def test_good_context_is_loaded():
    dev = _device(GOOD)
    await dev.load_context()
    assert dev.get("machMode") == "7"
    assert dev.get("attributes.lastConnEvent.category") == "CONNECTED"
    assert "shadow" not in dev.attributes


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    None,                                         # transport / login failure
    {},                                           # empty payload during an outage
    {"resultCode": "0"},                          # no shadow
    {"resultCode": "0", "shadow": {}},            # shadow without parameters
    {"resultCode": "0", "shadow": {"parameters": {}}},
])
async def test_failed_refresh_keeps_last_state_and_raises(bad):
    dev = _device(GOOD, bad, GOOD)
    await dev.load_context()

    with pytest.raises(UpdateFailed):
        await dev.load_context()
    # Not "None": the last good values are still there.
    assert dev.get("machMode") == "7"
    assert dev.get("attributes.lastConnEvent.category") == "CONNECTED"

    await dev.load_context()
    assert dev.get("machMode") == "7"


@pytest.mark.asyncio
async def test_failure_before_any_good_context_does_not_raise():
    # Raising on the first refresh would fail the whole config entry setup
    # because of one appliance.
    dev = _device(None)
    await dev.load_context()
    assert dev.get("machMode") is None


@pytest.mark.asyncio
async def test_appliance_without_shadow_keeps_its_other_attributes():
    dev = _device({"resultCode": "0", "lastConnEvent": {"category": "CONNECTED"}}, {})
    await dev.load_context()
    assert dev.get("attributes.lastConnEvent.category") == "CONNECTED"
    await dev.load_context()   # empty answer: nothing wiped, nothing raised
    assert dev.get("attributes.lastConnEvent.category") == "CONNECTED"


@pytest.mark.asyncio
async def test_sticky_parameters_survive_a_failed_refresh():
    dev = _device(GOOD, {})
    await dev.load_context()
    dev.set("echoStatus", "0")
    with pytest.raises(UpdateFailed):
        await dev.load_context()
    assert dev.get("echoStatus") == "0"


# --- hon.py ----------------------------------------------------------------

class _Resp:
    def __init__(self, status, payload=None, exc=None):
        self.status = status
        self._payload = payload
        self._exc = exc

    async def json(self):
        if self._exc:
            raise self._exc
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _connection(resp, logged_in=True):
    conn = HonConnection.__new__(HonConnection)
    conn._ensure_session = AsyncMock(return_value=logged_in)
    conn._cognitoToken = conn._id_token = "t"
    conn._session = MagicMock()
    conn._session.get = MagicMock(return_value=resp)
    return conn


DEVICE = MagicMock(mac_address="aa", appliance_type="WM")


@pytest.mark.asyncio
async def test_context_skipped_when_login_fails():
    conn = _connection(_Resp(200, {"payload": GOOD}), logged_in=False)
    assert await conn.async_get_context(DEVICE) is None
    conn._session.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("resp", [
    _Resp(502, {"payload": GOOD}),
    _Resp(200, exc=aiohttp.ContentTypeError(MagicMock(), ())),
    _Resp(200, ["not", "a", "dict"]),
])
async def test_context_bad_responses_return_none(resp):
    assert await _connection(resp).async_get_context(DEVICE) is None


@pytest.mark.asyncio
async def test_context_returns_payload():
    assert await _connection(_Resp(200, {"payload": GOOD})).async_get_context(DEVICE) == GOOD
