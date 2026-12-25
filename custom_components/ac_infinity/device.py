from __future__ import annotations

import asyncio
import dataclasses
import functools
import logging
from dataclasses import dataclass

from ac_infinity_ble import ACInfinityController, DeviceInfo
from ac_infinity_ble.const import MANUFACTURER_ID, CallbackType
from ac_infinity_ble.protocol import parse_manufacturer_data
from ac_infinity_ble.util import get_bit
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .const import FAMILY_E_MODELS

WORK_TYPE_OFF = 1
WORK_TYPE_ON = 2
WORK_TYPE_AUTO = 3
WORK_TYPE_TIMER_TO_ON = 4
WORK_TYPE_TIMER_TO_OFF = 5
WORK_TYPE_CYCLE = 6

# work_type values that are valid operating modes for the device
WORK_TYPES = (
    WORK_TYPE_OFF,
    WORK_TYPE_ON,
    WORK_TYPE_AUTO,
    WORK_TYPE_TIMER_TO_ON,
    WORK_TYPE_TIMER_TO_OFF,
    WORK_TYPE_CYCLE,
)

_LOGGER = logging.getLogger(ACInfinityController.__module__)
# Connecting suppresses the fan's advertisements and ties up a single proxy's
# radio, so poll sparingly (settings change rarely; user changes still trigger
# a poll at the next advertisement via _config_changed_since_last_update).
_MIN_SECONDS_BETWEEN_POLLS = 90


@dataclass
class DeviceInfoEx(DeviceInfo):
    @staticmethod
    def create(device_info: DeviceInfo) -> DeviceInfoEx:
        return DeviceInfoEx(**device_info.__dict__)

    auto_mode: AutoModeConfig | None = None
    # Durations in minutes (the wire format is seconds; we store/expose minutes,
    # matching the official app). None until the first poll.
    timer_to_on: int | None = None
    timer_to_off: int | None = None
    cycle_on: int | None = None
    cycle_off: int | None = None
    # Read from an optional secondary poll (params 24/33/35/36). Read-only for
    # now until the on-wire formats are verified against the app.
    time_remaining: int | None = None  # minutes (best-effort decode)
    backlight: int | None = None  # raw brightness gear
    temp_calibration: int | None = None  # degrees C (signed)
    temp_buffer: int | None = None  # degrees C


@dataclass
class AutoModeConfig:
    high_temp_enabled: bool
    high_temp: int
    low_temp_enabled: bool
    low_temp: int
    high_humidity_enabled: bool
    high_humidity: int
    low_humidity_enabled: bool
    low_humidity: int
    # As the fan stored them: recomputing from whole degrees C can be 1 F off.
    high_temp_f: int | None = None
    low_temp_f: int | None = None


def _one_at_a_time(method):
    """Hold the device's session lock for the whole connect, send, disconnect sequence.

    Each sequence ends by dropping the shared connection, so an overlapping one would
    lose it. The lock is not reentrant: a decorated method must not call another.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        async with self._session_lock:
            return await method(self, *args, **kwargs)

    return wrapper


class ACInfinityDevice(ACInfinityController):
    _config_changed_since_last_update = False

    def __init__(
        self,
        ble_device: BLEDevice,
        state: DeviceInfoEx | None = None,
        advertisement_data: AdvertisementData | None = None,
    ):
        super().__init__(
            ble_device=ble_device,
            state=state,
            advertisement_data=advertisement_data,
        )
        self._session_lock = asyncio.Lock()

        if self._state is DeviceInfo:
            self._state = DeviceInfoEx(**self._state.__dict__)

    def set_ble_device_and_advertisement_data(
        self, ble_device: BLEDevice, advertisement_data: AdvertisementData
    ) -> None:
        self._ble_device = ble_device
        self._advertisement_data = advertisement_data
        info = parse_manufacturer_data(advertisement_data.manufacturer_data[MANUFACTURER_ID])
        self._state = dataclasses.replace(
            self._state, **{k: v for k, v in dataclasses.asdict(info).items() if v is not None}
        )
        self._fire_callbacks(CallbackType.ADVERTISEMENT)

    @property
    def speed(self) -> int | None:
        """Get the speed of the device."""
        return self._state.fan

    @property
    def temperature(self) -> float | None:
        """Get the temperature of the device."""
        return self._state.tmp

    @property
    def humidity(self) -> float | None:
        """Get the humidity of the device."""
        return self._state.hum

    @property
    def vpd(self) -> float | None:
        """Get the vpd of the device."""
        return self._state.vpd

    @property
    def auto_mode(self) -> AutoModeConfig | None:
        return self._state.auto_mode

    @property
    def min_speed(self) -> int | None:
        return self._state.level_off

    @property
    def max_speed(self) -> int | None:
        return self._state.level_on

    @property
    def state(self) -> DeviceInfoEx:
        return self._state

    def update_needed(self, seconds_since_last_update: float | int | None) -> bool:
        return (
            self._config_changed_since_last_update
            or seconds_since_last_update is None
            or seconds_since_last_update > _MIN_SECONDS_BETWEEN_POLLS
        )

    @_one_at_a_time
    async def turn_on(self, speed: int | None = None) -> None:
        if speed is None and self.max_speed is None:
            # The library would send 10, and the fan saves that as its max speed.
            await self._async_set_mode(WORK_TYPE_ON)
            return
        level = speed if speed is not None else self.max_speed or 10
        await self._async_set_level(WORK_TYPE_ON, level)

    @_one_at_a_time
    async def turn_off(self) -> None:
        if self.min_speed is None:
            # The library would send 0, and the fan saves that as its min speed.
            await self._async_set_mode(WORK_TYPE_OFF)
            return
        await self._async_set_level(WORK_TYPE_OFF, self.min_speed)

    @_one_at_a_time
    async def set_speed(self, speed: int) -> None:
        await self._async_set_level(WORK_TYPE_ON if speed > 0 else WORK_TYPE_OFF, speed)

    async def _async_set_level(self, work_type: int, level: int) -> None:
        """Send on or off with its speed. The caller holds the session lock."""
        # Not the library's methods: they record the change before sending it.
        command = self._protocol.set_level(self.state.type, work_type, level, 0, self.sequence)
        await self._ensure_connected()
        try:
            await self._send_command(command)

            self.state.work_type = work_type
            self.state.fan = level
            if work_type == WORK_TYPE_ON:
                self.state.level_on = level
            else:
                self.state.level_off = level
            self._fire_callbacks(CallbackType.UPDATE_RESPONSE)
        finally:
            await self._execute_disconnect()

    @_one_at_a_time
    async def update(self) -> None:
        """Poll the device to update state date, including data not present in BLE advertisements."""
        await self._ensure_connected()
        try:
            _LOGGER.debug("%s: Updating model data", self.name)
            command = self._protocol.get_model_data(self.state.type, 0, self.sequence)
            if data := await self._send_command(command):
                if len(data) < 28:
                    _LOGGER.debug(
                        "%s: Skipping update; data too short (%s): %s",
                        self.name,
                        len(data),
                        data.hex(),
                    )
                else:
                    self.state.work_type = data[12]
                    self.state.level_off = data[15]
                    self.state.level_on = data[18]

                    self.state.auto_mode = AutoModeConfig(
                        high_temp_enabled=not get_bit(data[21], 4),
                        low_temp_enabled=not get_bit(data[21], 5),
                        high_humidity_enabled=not get_bit(data[21], 6),
                        low_humidity_enabled=not get_bit(data[21], 7),
                        high_temp=data[23],
                        low_temp=data[25],
                        high_humidity=data[26],
                        low_humidity=data[27],
                        high_temp_f=data[22],
                        low_temp_f=data[24],
                    )

                    # Walk the response's [param][len][value...] TLVs to read the
                    # timer/cycle durations (params 20/21/22). Values are 4-byte
                    # big-endian seconds; cycle (22) is two such values [on, off].
                    tlvs: dict[int, bytes] = {}
                    plen = (data[2] << 8) | data[3]
                    i = 10
                    end = min(10 + plen, len(data))
                    while i + 1 < end:
                        pid = data[i]
                        ln = data[i + 1]
                        tlvs[pid] = data[i + 2 : i + 2 + ln]
                        i += 2 + ln
                    if (v := tlvs.get(20)) and len(v) >= 4:
                        self.state.timer_to_on = int.from_bytes(v[:4], "big") // 60
                    if (v := tlvs.get(21)) and len(v) >= 4:
                        self.state.timer_to_off = int.from_bytes(v[:4], "big") // 60
                    if (v := tlvs.get(22)) and len(v) >= 8:
                        self.state.cycle_on = int.from_bytes(v[:4], "big") // 60
                        self.state.cycle_off = int.from_bytes(v[4:8], "big") // 60

                    self._config_changed_since_last_update = False
                    self._fire_callbacks(CallbackType.UPDATE_RESPONSE)

            # Best-effort secondary read of params not in the standard model
            # response: 24 (time remaining), 33 (backlight), 35 (temp buffer),
            # 36 (temp calibration). Isolated so a failure never breaks the main
            # poll. Formats are decoded from the v1.5.8 source and remain
            # read-only until verified against the official app.
            try:
                extra = [24, 33, 35, 36]
                if self.state.type in FAMILY_E_MODELS:
                    extra = extra + [255, 0]
                cmd = self._protocol._add_head(extra, 1, self.sequence)
                if data2 := await self._send_command(cmd):
                    tl2: dict[int, bytes] = {}
                    plen2 = (data2[2] << 8) | data2[3]
                    j = 10
                    end2 = min(10 + plen2, len(data2))
                    while j + 1 < end2:
                        tl2[data2[j]] = data2[j + 2 : j + 2 + data2[j + 1]]
                        j += 2 + data2[j + 1]
                    if (v := tl2.get(24)) and len(v) >= 4:
                        self.state.time_remaining = int.from_bytes(v[:4], "big") // 60
                    if (v := tl2.get(33)) and len(v) >= 1:
                        self.state.backlight = v[0]
                    if (v := tl2.get(35)) and len(v) >= 2:
                        self.state.temp_buffer = v[1]
                    if (v := tl2.get(36)) and len(v) >= 2:
                        self.state.temp_calibration = int.from_bytes(v[1:2], "big", signed=True)
                    self._fire_callbacks(CallbackType.UPDATE_RESPONSE)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.debug("%s: optional extra-params read failed", self.name, exc_info=True)
        finally:
            await self._execute_disconnect()

    async def set_mode_auto(self) -> None:
        """Set the device's mode to automatic."""
        await self.async_set_mode(WORK_TYPE_AUTO)

    @_one_at_a_time
    async def async_set_mode(self, work_type: int) -> None:
        """Set the device's operating mode (work_type)."""
        await self._async_set_mode(work_type)

    async def _async_set_mode(self, work_type: int) -> None:
        """Send the operating mode and no speed. The caller holds the session lock."""
        if work_type not in WORK_TYPES:
            raise ValueError(f"Unsupported work_type: {work_type}")

        _LOGGER.debug("%s: Setting mode to %s", self.name, work_type)

        command = [16, 1, work_type]
        if self.state.type in FAMILY_E_MODELS:
            command += [255, 0]
        command = self._protocol._add_head(command, 3, self.sequence)
        await self._ensure_connected()
        try:
            await self._send_command(command)

            self.state.work_type = work_type
            self._config_changed_since_last_update = True
            # Push the new mode to HA entities immediately rather than waiting
            # for the next poll (work_type is not present in advertisements).
            self._fire_callbacks(CallbackType.UPDATE_RESPONSE)
        finally:
            await self._execute_disconnect()

    async def async_set_auto_high_temp(self, value: float) -> None:
        if self.auto_mode is None:
            raise ValueError(
                "Auto mode configuration is not loaded; cannot change configuration values"
            )

        await self.async_set_auto_mode_config(high_temp=round(value))

    async def async_set_auto_low_temp(self, value: float) -> None:
        if self.auto_mode is None:
            raise ValueError(
                "Auto mode configuration is not loaded; cannot change configuration values"
            )

        await self.async_set_auto_mode_config(low_temp=round(value))

    async def async_set_auto_mode_high_temp_enabled(self, enabled: bool) -> None:
        if self.auto_mode is None:
            raise ValueError(
                "Auto mode configuration is not loaded; cannot change configuration values"
            )

        await self.async_set_auto_mode_config(high_temp_enabled=enabled)

    async def async_set_auto_mode_low_temp_enabled(self, enabled: bool) -> None:
        if self.auto_mode is None:
            raise ValueError(
                "Auto mode configuration is not loaded; cannot change configuration values"
            )

        await self.async_set_auto_mode_config(low_temp_enabled=enabled)

    @_one_at_a_time
    async def async_set_auto_mode_config(self, **changes) -> None:
        """Change some auto mode settings; the command carries all of them."""
        # A new Celsius threshold makes the stored Fahrenheit one stale.
        for key in ("high_temp", "low_temp"):
            if key in changes:
                changes[f"{key}_f"] = None
        # Merged under the lock, so a change made while this one waited is kept.
        config = dataclasses.replace(self.auto_mode, **changes)
        _LOGGER.debug("%s: Setting auto mode config to %s", self.name, config)

        def byte_for_temp_hum_enabled_switches(config: AutoModeConfig) -> int:
            b = 8 if config.high_temp_enabled else 0
            if config.low_temp_enabled:
                b |= 4
            if config.high_humidity_enabled:
                b |= 2
            if config.low_humidity_enabled:
                b |= 1
            return b

        def c_to_f(celsius: float) -> float:
            return round((celsius * 9.0 / 5.0) + 32.0, 2)

        temp_hum_enabled_switches = byte_for_temp_hum_enabled_switches(config)
        # Note: Logic does not differ based on value of is_degree, as that is a display flag only.
        # The protocol has both Celsius and Fahrenheit values. Entities use Celsius only, so
        # Fahrenheit is computed just for a threshold that is new or was never polled.
        high_temp_f = config.high_temp_f
        if high_temp_f is None:
            high_temp_f = round(c_to_f(config.high_temp))
        high_temp_c = config.high_temp
        low_temp_f = config.low_temp_f
        if low_temp_f is None:
            low_temp_f = round(c_to_f(config.low_temp))
        low_temp_c = config.low_temp

        command = [
            19,
            7,
            temp_hum_enabled_switches,
            high_temp_f,
            high_temp_c,
            low_temp_f,
            low_temp_c,
            config.high_humidity,
            config.low_humidity,
        ]
        if self.state.type in FAMILY_E_MODELS:
            command += [255, 0]
        command = self._protocol._add_head(command, 3, self.sequence)

        await self._ensure_connected()
        try:
            await self._send_command(command)

            self.state.auto_mode = config
            self._config_changed_since_last_update = True
            self._fire_callbacks(CallbackType.UPDATE_RESPONSE)
        finally:
            await self._execute_disconnect()

    @_one_at_a_time
    async def async_set_min_speed(self, value: int) -> None:
        """Set the minimum fan speed for auto and other dynamic modes."""
        if value not in range(0, 11):
            raise ValueError("value must be between 0 and 10")

        _LOGGER.debug("%s: Setting min speed to %s", self.name, value)

        command = [17, 1, value]
        if self.state.type in FAMILY_E_MODELS:
            command += [255, 0]
        command = self._protocol._add_head(command, 3, self.sequence)

        await self._ensure_connected()
        try:
            await self._send_command(command)

            self.state.level_off = value
            self._config_changed_since_last_update = True
            self._fire_callbacks(CallbackType.UPDATE_RESPONSE)
        finally:
            await self._execute_disconnect()

    @staticmethod
    def _minutes_seconds_bytes(minutes: int) -> list[int]:
        """Encode a duration in minutes as the protocol's 4-byte BE seconds."""
        return list(int(max(0, int(minutes)) * 60).to_bytes(4, "big"))

    async def _async_set_duration(self, command: list[int], **new_state) -> None:
        """Send a SET (work command 3) for a [param, len, *value] duration TLV.

        On success, apply ``new_state`` to the device state and notify entities.
        """
        if self.state.type in FAMILY_E_MODELS:
            command = command + [255, 0]
        command = self._protocol._add_head(command, 3, self.sequence)
        await self._ensure_connected()
        try:
            await self._send_command(command)
            for key, value in new_state.items():
                setattr(self.state, key, value)
            self._config_changed_since_last_update = True
            self._fire_callbacks(CallbackType.UPDATE_RESPONSE)
        finally:
            await self._execute_disconnect()

    @_one_at_a_time
    async def async_set_timer_to_on(self, minutes: int) -> None:
        """Set the 'timer to on' duration, in minutes."""
        _LOGGER.debug("%s: Setting timer-to-on to %s min", self.name, minutes)
        await self._async_set_duration(
            [20, 4] + self._minutes_seconds_bytes(minutes), timer_to_on=int(minutes)
        )

    @_one_at_a_time
    async def async_set_timer_to_off(self, minutes: int) -> None:
        """Set the 'timer to off' duration, in minutes."""
        _LOGGER.debug("%s: Setting timer-to-off to %s min", self.name, minutes)
        await self._async_set_duration(
            [21, 4] + self._minutes_seconds_bytes(minutes), timer_to_off=int(minutes)
        )

    @_one_at_a_time
    async def async_set_cycle(
        self, on_minutes: int | None = None, off_minutes: int | None = None
    ) -> None:
        """Set the cycle on/off durations, in minutes. None keeps the current one."""
        if on_minutes is None:
            on_minutes = self.state.cycle_on
        if off_minutes is None:
            off_minutes = self.state.cycle_off
        if on_minutes is None or off_minutes is None:
            raise ValueError("Cycle durations are not loaded; cannot change only one of them")
        _LOGGER.debug("%s: Setting cycle to on=%s off=%s min", self.name, on_minutes, off_minutes)
        await self._async_set_duration(
            [22, 8]
            + self._minutes_seconds_bytes(on_minutes)
            + self._minutes_seconds_bytes(off_minutes),
            cycle_on=int(on_minutes),
            cycle_off=int(off_minutes),
        )

    async def async_set_cycle_on(self, minutes: int) -> None:
        """Set the cycle 'on' duration (minutes), keeping the current off."""
        await self.async_set_cycle(on_minutes=int(minutes))

    async def async_set_cycle_off(self, minutes: int) -> None:
        """Set the cycle 'off' duration (minutes), keeping the current on."""
        await self.async_set_cycle(off_minutes=int(minutes))

    @_one_at_a_time
    async def async_set_backlight(self, value: int) -> None:
        """Set the display backlight brightness gear."""
        _LOGGER.debug("%s: Setting backlight to %s", self.name, value)
        await self._async_set_duration([33, 1, int(value) & 0xFF], backlight=int(value))

    @_one_at_a_time
    async def async_set_temp_calibration(self, celsius: int) -> None:
        """Set the temperature calibration offset, in degrees C.

        The wire format carries both a degF and degC byte (the device uses the
        one matching its display unit); this mirrors the official app's encoding.
        """
        c = int(celsius)
        f = round(c * 9 / 5 + 32)
        _LOGGER.debug("%s: Setting temp calibration to %s C", self.name, c)
        await self._async_set_duration([36, 3, f & 0xFF, c & 0xFF, 0], temp_calibration=c)

    @_one_at_a_time
    async def async_set_max_speed(self, value: int) -> None:
        """Set the maximum fan speed for auto and other dynamic modes."""
        if value not in range(0, 11):
            raise ValueError("value must be between 0 and 10")

        _LOGGER.debug("%s: Setting max speed to %s", self.name, value)

        command = [18, 1, value]
        if self.state.type in FAMILY_E_MODELS:
            command += [255, 0]
        command = self._protocol._add_head(command, 3, self.sequence)

        await self._ensure_connected()
        try:
            await self._send_command(command)

            self.state.level_on = value
            self._config_changed_since_last_update = True
            self._fire_callbacks(CallbackType.UPDATE_RESPONSE)
        finally:
            await self._execute_disconnect()
