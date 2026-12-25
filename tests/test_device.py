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


@pytest.mark.parametrize(
    ("command", "args"), [("turn_on", (7,)), ("turn_off", ()), ("set_speed", (10,))]
)
async def test_a_failed_command_changes_nothing_and_disconnects(command, args):
    device = ACInfinityDevice(
        Mock(),
        DeviceInfoEx(
            type=6, name="D-T4A1B", version=3, work_type=3, fan=5, level_off=1, level_on=4
        ),
    )
    device._ensure_connected = AsyncMock()
    device._execute_disconnect = AsyncMock()
    device._send_command = AsyncMock(side_effect=TimeoutError)

    with pytest.raises(TimeoutError):
        await getattr(device, command)(*args)

    state = device.state
    assert (state.work_type, state.fan, state.level_off, state.level_on) == (3, 5, 1, 4)
    device._execute_disconnect.assert_awaited_once()


@pytest.fixture
async def unpolled():
    """A fan as it is after a restart: its saved settings are not read yet."""
    device = ACInfinityDevice(Mock(), DeviceInfoEx(type=6, name="D-T4A1B", version=3))
    device._ensure_connected = AsyncMock()
    device._execute_disconnect = AsyncMock()
    device._send_command = AsyncMock()
    return device


def sent(device):
    """The parameters in the one command sent, without its header and checksum."""
    device._send_command.assert_awaited_once()
    return list(device._send_command.await_args.args[0][10:-2])


@pytest.mark.parametrize(("command", "work_type"), [("turn_on", 2), ("turn_off", 1)])
async def test_on_and_off_before_the_first_poll_send_no_speed(unpolled, command, work_type):
    await getattr(unpolled, command)()
    assert sent(unpolled) == [16, 1, work_type]
    assert unpolled.state.work_type == work_type
    assert (unpolled.min_speed, unpolled.max_speed) == (None, None)


async def test_turn_on_at_a_speed_before_the_first_poll_sends_it(unpolled):
    await unpolled.turn_on(5)
    assert sent(unpolled) == [16, 1, 2, 18, 1, 5]


@pytest.mark.parametrize("command", ["async_set_cycle_on", "async_set_cycle_off"])
async def test_one_cycle_duration_before_the_first_poll_is_refused(unpolled, command):
    with pytest.raises(ValueError, match="not loaded"):
        await getattr(unpolled, command)(9)
    unpolled._send_command.assert_not_awaited()


async def test_a_loaded_cycle_duration_of_zero_is_kept(unpolled):
    unpolled.state.cycle_off = 0
    await unpolled.async_set_cycle_on(1)
    assert sent(unpolled) == [22, 8, 0, 0, 0, 60, 0, 0, 0, 0]


async def test_polled_fahrenheit_thresholds_are_resent_until_changed(unpolled):
    data = bytearray(28)
    data[22:26] = 76, 24, 51, 11  # high F, C then low F, C: neither F is the rounded C
    unpolled._send_command.return_value = bytes(data)
    await unpolled.update()

    unpolled._send_command.reset_mock()
    await unpolled.async_set_auto_mode_high_temp_enabled(True)
    assert sent(unpolled)[3:7] == [76, 24, 51, 11]

    unpolled._send_command.reset_mock()
    await unpolled.async_set_auto_high_temp(25)
    assert sent(unpolled)[3:7] == [77, 25, 51, 11]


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


@pytest.mark.parametrize(
    ("command", "value", "params", "changed"),
    [
        ("set_speed", 5, [16, 1, 2, 18, 1, 5], {"work_type": 2, "fan": 5, "level_on": 5}),
        ("set_speed", 0, [16, 1, 1, 17, 1, 0], {"work_type": 1, "fan": 0, "level_off": 0}),
        ("async_set_mode", 3, [16, 1, 3], {"work_type": 3}),
        ("async_set_min_speed", 2, [17, 1, 2], {"level_off": 2}),
        ("async_set_max_speed", 7, [18, 1, 7], {"level_on": 7}),
        ("async_set_timer_to_on", 5, [20, 4, 0, 0, 1, 44], {"timer_to_on": 5}),
        ("async_set_timer_to_off", 5, [21, 4, 0, 0, 1, 44], {"timer_to_off": 5}),
        ("async_set_backlight", 2, [33, 1, 2], {"backlight": 2}),
        ("async_set_temp_calibration", -1, [36, 3, 30, 255, 0], {"temp_calibration": -1}),
    ],
)
async def test_each_setter_sends_its_parameter(unpolled, command, value, params, changed):
    await getattr(unpolled, command)(value)
    assert sent(unpolled) == params
    assert {key: getattr(unpolled.state, key) for key in changed} == changed


async def test_a_poll_is_decoded(unpolled):
    def reply(*params):
        return bytes([0, 0, 0, len(params), 0, 0, 0, 0, 0, 0, *params])

    model = reply(
        *(16, 1, 3),
        *(17, 1, 2),
        *(18, 1, 8),
        *(19, 7, 0b1010, 86, 30, 50, 10, 70, 40),
        *(20, 4, 0, 0, 1, 44),  # 300 s
        *(21, 4, 0, 0, 2, 88),  # 600 s
        *(22, 8, 0, 0, 0, 60, 0, 0, 0, 120),
    )
    extra = reply(*(24, 4, 0, 0, 0, 180), *(33, 1, 2), *(35, 2, 0, 3), *(36, 3, 30, 255, 0))
    unpolled._send_command.side_effect = [model, extra]

    await unpolled.update()

    state = unpolled.state
    assert (state.work_type, state.level_off, state.level_on) == (3, 2, 8)
    assert state.auto_mode == AutoModeConfig(True, 30, False, 10, True, 70, False, 40, 86, 50)
    assert (state.timer_to_on, state.timer_to_off) == (5, 10)
    assert (state.cycle_on, state.cycle_off, state.time_remaining) == (1, 2, 3)
    assert (state.backlight, state.temp_buffer, state.temp_calibration) == (2, 3, -1)
