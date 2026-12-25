"""Setting up, reloading and removing a fan, with Home Assistant's Bluetooth mocked."""

from unittest.mock import Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, CONF_SERVICE_DATA
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    mock_integration,
)

from custom_components.ac_infinity.const import DOMAIN

ADDRESS = "AA:BB:CC:DD:EE:01"
HA_BLUETOOTH = "homeassistant.components.bluetooth"


@pytest.fixture
async def fan(hass):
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
            CONF_SERVICE_DATA: {"type": 6, "name": "D-T4A1B", "version": 3},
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
