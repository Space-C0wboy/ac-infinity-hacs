"""Commands sent to the fan, with the Bluetooth connection mocked."""

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from custom_components.ac_infinity.device import (
    ACInfinityDevice,
    AutoModeConfig,
    DeviceInfoEx,
)


async def test_set_max_speed_leaves_min_speed_alone():
    device = ACInfinityDevice(
        Mock(), DeviceInfoEx(type=6, name="D-T4A1B", version=3, level_off=0, level_on=4)
    )
    device._ensure_connected = AsyncMock()
    device._execute_disconnect = AsyncMock()
    device._send_command = AsyncMock()

    await device.async_set_max_speed(7)
    assert (device.min_speed, device.max_speed) == (0, 7)

    # The library sends the stored min speed along with "off".
    device._protocol.set_level = Mock()
    await device.turn_off()
    _type, work_type, level, *_ = device._protocol.set_level.call_args.args
    assert (work_type, level) == (1, 0)


class FakeClient:
    """A connection that answers every command after giving other tasks a turn."""

    def __init__(self):
        self.is_connected = True
        self.services = Mock()

    async def start_notify(self, _char, handler):
        self.notify = handler

    async def write_gatt_char(self, _char, _command, _response):
        await asyncio.sleep(0)
        asyncio.get_running_loop().call_soon(self.notify, 0, bytearray(12))

    async def stop_notify(self, _char):
        await asyncio.sleep(0)

    async def disconnect(self):
        self.is_connected = False


@pytest.fixture
async def device():
    """A fan whose connections are FakeClients, with the real connect and send code."""

    async def connect(*_args, **_kwargs):
        await asyncio.sleep(0)
        return FakeClient()

    device = ACInfinityDevice(
        Mock(),
        DeviceInfoEx(
            type=6,
            name="D-T4A1B",
            version=3,
            level_off=0,
            level_on=4,
            auto_mode=AutoModeConfig(True, 30, True, 10, False, 90, False, 10),
            cycle_on=5,
            cycle_off=5,
        ),
    )
    with patch("ac_infinity_ble.device.establish_connection", connect):
        yield device
    if device._disconnect_timer:
        device._disconnect_timer.cancel()


COMMANDS = {
    "update": lambda d: d.update(),
    "turn_on": lambda d: d.turn_on(5),
    "turn_off": lambda d: d.turn_off(),
    "set_speed": lambda d: d.set_speed(5),
    "mode": lambda d: d.async_set_mode(3),
    "auto_config": lambda d: d.async_set_auto_high_temp(28),
    "min_speed": lambda d: d.async_set_min_speed(1),
    "max_speed": lambda d: d.async_set_max_speed(7),
    "timer_to_on": lambda d: d.async_set_timer_to_on(5),
    "timer_to_off": lambda d: d.async_set_timer_to_off(5),
    "cycle": lambda d: d.async_set_cycle_on(9),
    "backlight": lambda d: d.async_set_backlight(1),
    "temp_calibration": lambda d: d.async_set_temp_calibration(1),
}


@pytest.mark.parametrize("name", COMMANDS)
async def test_overlapping_commands_all_succeed(device, name):
    command = COMMANDS[name]
    async with asyncio.timeout(5):
        await asyncio.gather(command(device), device.async_set_min_speed(2), command(device))


async def test_overlapping_changes_to_shared_settings_are_all_kept(device):
    async with asyncio.timeout(5):
        await asyncio.gather(
            device.async_set_auto_high_temp(28),
            device.async_set_auto_low_temp(15),
            device.async_set_auto_mode_low_temp_enabled(False),
            device.async_set_cycle_on(9),
            device.async_set_cycle_off(8),
        )
    config = device.auto_mode
    assert (config.high_temp, config.low_temp, config.low_temp_enabled) == (28, 15, False)
    assert (device.state.cycle_on, device.state.cycle_off) == (9, 8)
