"""
Shared by the tests of the multimodule bench tool (flash_multimodule.py and helpers).

The tool lives in ``accessories/hardware/ethoscope_multimodule/`` as standalone
scripts, not as part of the ethoscope package. The tests import it from there, as
the updater tests do for ``accessories/update_platform.py``.
"""

import os
import sys

TOOL_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        *[".."] * 5,
        "accessories",
        "hardware",
        "ethoscope_multimodule",
    )
)
sys.path.insert(0, TOOL_DIR)

import arduino_cli as cli  # noqa: E402
import board_choice as choice  # noqa: E402
import flash_multimodule as tool  # noqa: E402
import multimodule_board as board_mod  # noqa: E402
import test_multimodule as smoke  # noqa: E402

__all__ = [
    "NANO_EVERY",
    "TOOL_DIR",
    "board_mod",
    "choice",
    "cli",
    "smoke",
    "teach",
    "tool",
]

NANO_EVERY = {
    "port": "/dev/ttyACM0",
    "name": "Arduino Nano Every",
    "fqbn": "arduino:megaavr:nona4809",
    "serial": "E809150651514A4E",
    "usb_id": "0x2341:0x0058",
}


def teach(fw="1.60", hw=14, module=0):
    """A T reply as the firmware prints it."""
    return {
        "version": f"FW-{fw};HW-{hw}",
        "module": {"name": "x", "description": "x", "type": module},
        "capabilities": {"motors": 10, "valves": 0, "leds": 0},
    }
