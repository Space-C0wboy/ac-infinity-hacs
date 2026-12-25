from __future__ import annotations

import asyncio
import contextlib
import logging

import async_timeout
from ac_infinity_ble.const import MANUFACTURER_ID, CallbackType
from bleak.backends.device import BLEDevice
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.active_update_coordinator import (
    ActiveBluetoothDataUpdateCoordinator,
)
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import BaseCoordinatorEntity

from .device import ACInfinityDevice, DeviceInfoEx

DEVICE_STARTUP_TIMEOUT = 30


class ACInfinityDataUpdateCoordinator(ActiveBluetoothDataUpdateCoordinator[None]):
    def __init__(
        self,
        hass: HomeAssistant,
        logger: logging.Logger,
        ble_device: BLEDevice,
        controller: ACInfinityDevice,
    ) -> None:
        super().__init__(
            hass=hass,
            logger=logger,
            address=ble_device.address,
            needs_poll_method=self._needs_poll,
            poll_method=self._async_update,
            mode=bluetooth.BluetoothScanningMode.ACTIVE,
            connectable=True,
        )
        self.ble_device = ble_device
        self.controller = controller
        self._device_ready = asyncio.Event()

    @callback
    def _async_start(self) -> None:
        """Listen for advertisements and for state changes made by commands."""
        super()._async_start()
        self._on_stop.append(self.controller.register_callback(self._async_handle_device_update))

    @callback
    def _async_handle_device_update(self, _state: DeviceInfoEx, change: CallbackType) -> None:
        """Show a change at once; the fan's next differing advertisement may be far off."""
        # _async_handle_bluetooth_event already updates the entities for advertisements.
        if change is not CallbackType.ADVERTISEMENT:
            self.async_update_listeners()

    @callback
    def _needs_poll(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        seconds_since_last_poll: float | None,
    ) -> bool:
        return (
            self.hass.state == CoreState.running
            and self.controller.update_needed(seconds_since_last_poll)
            and bool(
                bluetooth.async_ble_device_from_address(
                    self.hass, service_info.device.address, connectable=True
                )
            )
        )

    async def _async_update(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        """Poll the device."""
        await self.controller.update()
        self.logger.debug(
            "%s (%s) state after poll: %s",
            self.ble_device.name,
            self.ble_device.address,
            self.controller.state,
        )

    @callback
    def _async_handle_bluetooth_event(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Handle a Bluetooth event."""
        self.logger.debug(
            "%s (%s) received: %s",
            self.ble_device.name,
            self.ble_device.address,
            service_info.advertisement,
        )
        if MANUFACTURER_ID not in service_info.advertisement.manufacturer_data:
            return
        self.ble_device = service_info.device
        self.controller.set_ble_device_and_advertisement_data(
            service_info.device, service_info.advertisement
        )
        if self.controller.name:
            self._device_ready.set()
        self.logger.debug(
            "%s (%s) state after advertisement: %s",
            self.ble_device.name,
            self.ble_device.address,
            self.controller.state,
        )
        super()._async_handle_bluetooth_event(service_info, change)

    async def async_wait_ready(self) -> bool:
        """Wait for the device to be ready."""
        with contextlib.suppress(asyncio.TimeoutError):
            async with async_timeout.timeout(DEVICE_STARTUP_TIMEOUT):
                await self._device_ready.wait()
                return True
        return False


class ActiveBluetoothCoordinatorEntity[
    ActiveBluetoothDataUpdateCoordinatorT: ActiveBluetoothDataUpdateCoordinator = ActiveBluetoothDataUpdateCoordinator
](BaseCoordinatorEntity[ActiveBluetoothDataUpdateCoordinatorT]):
    """A class for entities using an ActiveBluetoothDataUpdateCoordinator and whose availability should include
    whether the last Bluetooth poll was successful."""

    async def async_update(self) -> None:
        """Only allow updates via the coordinator, not on demand."""

    @property
    def available(self) -> bool:
        """Return if entity is available.

        Availability tracks whether the device is still being heard over
        Bluetooth (recent advertisements). A single failed *poll* no longer
        marks the device unavailable: on a marginal / single-proxy link polls
        fail intermittently, and flapping to unavailable on every miss is worse
        than keeping the last-known values until the next successful poll. If
        the device truly goes away, advertisements stop and it goes unavailable.
        """
        return self.coordinator.available
