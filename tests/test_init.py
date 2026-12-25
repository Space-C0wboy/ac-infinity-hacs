"""Setting up, reloading and removing a fan, with Home Assistant's Bluetooth mocked."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, CONF_SERVICE_DATA
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    mock_integration,
)

from custom_components.ac_infinity.const import DOMAIN
from custom_components.ac_infinity.device import AutoModeConfig

ADDRESS = "AA:BB:CC:DD:EE:01"
HA_BLUETOOTH = "homeassistant.components.bluetooth"


@pytest.fixture
async def fan(hass, request):
    """A loaded fan entry, plus the set of Bluetooth callbacks still registered for it."""
    mock_integration(hass, MockModule("bluetooth_adapters"))
    listening = set()

    def register(_hass, callback, *_args, **_kwargs):
        listening.add(callback)
        return lambda: listening.discard(callback)

    ble_device = Mock(address=ADDRESS)
    ble_device.name = "D-T4A1B"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ADDRESS: ADDRESS,
            CONF_SERVICE_DATA: {
                "type": getattr(request, "param", 6),
                "name": "D-T4A1B",
                "version": 3,
            },
        },
    )
    entry.add_to_hass(hass)
    with (
        patch(f"{HA_BLUETOOTH}.async_ble_device_from_address", return_value=ble_device),
        patch(f"{HA_BLUETOOTH}.update_coordinator.async_register_callback", register),
        patch(f"{HA_BLUETOOTH}.update_coordinator.async_track_unavailable", register),
        patch(f"{HA_BLUETOOTH}.update_coordinator.async_address_present", return_value=True),
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert len(listening) == 2
        yield entry, listening


async def test_reload_replaces_the_coordinator(hass, fan):
    entry, listening = fan
    before = set(listening)

    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert len(listening) == 2 and not listening & before


async def test_removed_fan_is_no_longer_listened_to(hass, fan):
    entry, listening = fan

    result = await hass.config_entries.async_remove(entry.entry_id)
    assert result == {"require_restart": False}
    assert not listening
    assert entry.entry_id not in hass.data[DOMAIN]


@pytest.mark.parametrize("fan", [9], indirect=True)
async def test_unlisted_device_type_still_gets_entities(hass, fan):
    for domain in ("fan", "number", "select", "sensor", "switch"):
        assert hass.states.async_all(domain), domain
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), fan[0].entry_id)
    assert device.model == "Unknown type 9"


async def test_changes_show_without_an_advertisement(hass, fan):
    entry, _listening = fan
    data = hass.data[DOMAIN][entry.entry_id]
    device = data.device
    device.state.auto_mode = AutoModeConfig(False, 30, False, 10, False, 90, False, 10)
    device._ensure_connected = AsyncMock()
    device._execute_disconnect = AsyncMock()
    device._send_command = AsyncMock()

    writes = Mock()
    data.coordinator.async_add_listener(writes)

    async def shown(domain, service, name, **service_data):
        """Call a service on the entity with this name; return the state it then shows."""
        (entity_id,) = [
            s.entity_id for s in hass.states.async_all(domain) if s.name.endswith(f" {name}")
        ]
        writes.reset_mock()
        await hass.services.async_call(
            domain, service, {"entity_id": entity_id, **service_data}, blocking=True
        )
        writes.assert_called_once()
        return hass.states.get(entity_id)

    assert (await shown("select", "select_option", "Mode", option="Auto")).state == "Auto"
    assert float((await shown("number", "set_value", "Min Speed", value=20)).state) == 20
    assert float((await shown("number", "set_value", "Max Speed", value=70)).state) == 70
    state = await shown("fan", "set_percentage", "Fan", percentage=50)
    assert state.attributes["percentage"] == 50
    state = await shown("fan", "turn_on", "Fan", percentage=80)
    assert state.attributes["percentage"] == 80
    state = await shown("fan", "turn_off", "Fan")
    assert state.attributes["percentage"] == 20
    assert state.state == "off"  # Off mode, although Min Speed keeps it spinning

    trigger = hass.states.async_all("switch")[0]
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": trigger.entity_id}, blocking=True
    )
    assert hass.states.get(trigger.entity_id).state == "on"
