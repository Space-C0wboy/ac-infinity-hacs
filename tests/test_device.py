"""Commands sent to the fan, with the Bluetooth connection mocked."""

from unittest.mock import AsyncMock, Mock

from custom_components.ac_infinity.device import ACInfinityDevice, DeviceInfoEx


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
