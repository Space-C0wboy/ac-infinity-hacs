from bleak.exc import BleakError

DOMAIN = "ac_infinity"

MANUFACTURER = "AC Infinity"

DEVICE_TIMEOUT = 30
UPDATE_SECONDS = 15

BLEAK_EXCEPTIONS = (AttributeError, BleakError, TimeoutError)

DEVICE_MODEL = {1: "Controller 67", 6: "Airtap Series", 7: "Controller 69", 11: "Controller 69 Pro"}

FAMILY_E_MODELS = {7, 9, 11, 12}


def device_model(device_type: int) -> str:
    """Model name for the device registry; discovery also accepts types not listed here."""
    return DEVICE_MODEL.get(device_type, f"Unknown type {device_type}")
