"""
The multimodule board, its firmware and arduino-cli: shared by flash_multimodule.py.

Parsing (PCB versions, module names, the board's T reply, `arduino-cli board list`)
is kept apart from the calls that touch arduino-cli or the serial port, so that it
can be tested without a board.
"""

import argparse
import ast
import json
import os
import re
import subprocess
import time

try:
    import serial
except ModuleNotFoundError:
    raise SystemExit("pyserial is needed: pip install pyserial") from None

HERE = os.path.dirname(os.path.abspath(__file__))
INO_NAME = "ethoscope_multimodule.ino"
BAUD = 115200
DEFAULT_FQBN = "arduino:avr:micro"
REAPPEAR_TIMEOUT = 30  # seconds to wait for the board after an upload
# Reason: the sketch says 1.6, the board prints FW-1.60; versions compare as numbers.
VERSION_TOLERANCE = 0.005

# Listed in the order a person picks from: bare boards first.
PCB_VERSIONS = {
    10: "v1.0",
    11: "v1.1",
    14: "v1.2 / v1.3, actuators on the board's own connectors",
    12: "v1.2 (DEV) driving two LED boards",
    13: "v1.3 driving two LED boards",
}
MODULES = {
    0: ("SD", "N20 sleep deprivation: 10 motors"),
    1: ("AGOSD", "sleep deprivation and odour arousal: 10 motors, 10 valves"),
    2: ("AGO", "odour arousal: 10 valves"),
    3: ("mAGOLED", "10 motors and 10 optogenetic LEDs"),
    4: ("LED", "20 optogenetic LEDs"),
}
# The sketch's MODULE_NAME for each module, to number the module of a board whose
# reply names it only (FW-1.00). A test checks them against the sketch.
MODULE_NAMES = {
    "N20 Sleep Deprivation Module": 0,
    "AGOSD Sleep Deprivation and Odour Arousal Module": 1,
    "AGO Odour Arousal Module": 2,
    "mAGOLED Motor and Optogenetic LED Module": 3,
    "LED Optogenetic Module": 4,
}


class Abort(Exception):
    """A step failed; the message says why and what to do about it."""


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def parse_pcb(text: str) -> int:
    """
    Parse a PCB version as typed on the command line or at the prompt.

    Args:
        text (str): The value, e.g. "14".

    Returns:
        int: A key of PCB_VERSIONS.

    Raises:
        argparse.ArgumentTypeError: If it is not a known PCB version.
    """
    try:
        value = int(str(text).strip())
    except ValueError:
        value = None
    if value not in PCB_VERSIONS:
        raise argparse.ArgumentTypeError(
            f"not a PCB version: {text!r}; use one of 10, 11, 12, 13, 14"
        )
    return value


def parse_module(text: str) -> int:
    """
    Parse a module type given by number (0-4) or name (SD, AGOSD, ...).

    Args:
        text (str): The value, e.g. "4" or "led".

    Returns:
        int: A key of MODULES.

    Raises:
        argparse.ArgumentTypeError: If it names no module.
    """
    text = str(text).strip()
    for number, (name, _) in MODULES.items():
        if text == str(number) or text.lower() == name.lower():
            return number
    names = ", ".join(f"{n}/{name}" for n, (name, _) in MODULES.items())
    raise argparse.ArgumentTypeError(f"not a module: {text!r}; use one of {names}")


def source_version(ino_path: str) -> float | None:
    """
    Read the firmware version from the sketch.

    Same pattern as ethoscope.hardware.interfaces.firmware.get_source_firmware_version,
    copied because this folder must work without the ethoscope package.

    Args:
        ino_path (str): Path to the .ino file.

    Returns:
        float | None: The VERSION constant, or None if it cannot be found.
    """
    with open(ino_path) as f:
        match = re.search(
            r"const\s+float\s+VERSION\s*=\s*([0-9]+\.?[0-9]*)\s*;", f.read()
        )
    return float(match.group(1)) if match else None


def parse_teach(line: str) -> dict | None:
    """
    Parse one line of the board's reply to the T command.

    Args:
        line (str): A line read from the serial port.

    Returns:
        dict | None: The capabilities object, or None if the line is not one.
    """
    try:
        info = json.loads(line)
    except ValueError:
        # Reason: the 2023 firmware (FW-1.00) prints a Python dict with single
        # quotes, which the device reads with eval(). literal_eval parses the same
        # literal and runs nothing.
        try:
            info = ast.literal_eval(line)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            return None
    return info if isinstance(info, dict) and "version" in info else None


def running_config(info: dict | None) -> tuple[float | None, int | None, int | None]:
    """
    Extract firmware version, PCB version and module type from a T reply.

    Args:
        info (dict | None): Parsed T reply, e.g. {"version": "FW-1.60;HW-14", ...}.

    Returns:
        tuple: (firmware, pcb, module); each is None where the reply lacks it.
    """
    info = info or {}
    match = re.match(r"FW-([0-9]+\.?[0-9]*);HW-(\d+)", str(info.get("version", "")))
    module = (info.get("module") or {}).get("type")
    if module is None:  # FW-1.00 names its module but does not number it
        module = MODULE_NAMES.get(str(info.get("module_name")))
    return (
        float(match.group(1)) if match else None,
        int(match.group(2)) if match else None,
        module if isinstance(module, int) else None,
    )


def parse_board_list(text: str) -> list[dict]:
    """
    Turn `arduino-cli board list --format json` into the boards worth flashing.

    Keeps serial ports arduino-cli identifies, and USB serial ports it does not
    (clones), which then need --fqbn. Built-in UARTs such as ttyS0 are dropped.

    Args:
        text (str): The command's JSON output (1.x object or 0.x list).

    Returns:
        list[dict]: One dict per board: port, name, fqbn, serial, usb_id.
    """
    data = json.loads(text or "[]")
    entries = data.get("detected_ports", []) if isinstance(data, dict) else data
    boards = []
    for entry in entries or []:
        port = entry.get("port") or {}
        address = port.get("address", "")
        matches = entry.get("matching_boards") or []
        if port.get("protocol") != "serial":
            continue
        if not matches and not re.search(r"ttyACM|ttyUSB|usbmodem|usbserial", address):
            continue
        props = port.get("properties") or {}
        boards.append(
            {
                "port": address,
                "name": (
                    matches[0].get("name", "Arduino")
                    if matches
                    else "unidentified board"
                ),
                "fqbn": matches[0].get("fqbn") if matches else None,
                "serial": props.get("serialNumber", ""),
                "usb_id": (
                    f"{props['vid']}:{props.get('pid', '')}" if props.get("vid") else ""
                ),
            }
        )
    return boards


def match_board(before: dict, boards: list[dict], others=()) -> str | None:
    """
    Find the port of a board again after an upload re-enumerated it.

    A Micro's port can move, and its bootloader shows up under another USB id
    for a moment, so the USB serial number wins, then the USB id, then the path.
    Boards that were attached but not flashed keep their ports, so those ports
    are left out first: the board test must never run on a board not flashed.

    Args:
        before (dict): The board as listed before the upload.
        boards (list[dict]): The boards listed now.
        others (Collection[str]): Ports of the boards attached but not chosen.

    Returns:
        str | None: The port to use, or None while it is not back.
    """
    boards = [b for b in boards if b["port"] not in others]
    if before.get("serial"):
        for board in boards:
            if board["serial"] == before["serial"]:
                return board["port"]
    if before.get("usb_id"):
        same = [b for b in boards if b["usb_id"] == before["usb_id"]]
        if len(same) == 1:
            return same[0]["port"]
    if any(b["port"] == before["port"] for b in boards):
        return before["port"]
    return boards[0]["port"] if len(boards) == 1 else None


def verify(info: dict | None, fw: float, pcb: int, module: int) -> list[str]:
    """
    Compare what the board reports with what was flashed.

    Args:
        info (dict | None): Parsed T reply after the upload.
        fw (float): Firmware version of the sketch.
        pcb (int): PCB version compiled in.
        module (int): Module type compiled in.

    Returns:
        list[str]: One line per mismatch; empty when everything agrees.
    """
    got_fw, got_pcb, got_module = running_config(info)
    problems = []
    if got_fw is None or abs(got_fw - fw) > VERSION_TOLERANCE:
        problems.append(f"firmware {got_fw}, expected {fw:.2f}")
    if got_pcb != pcb:
        problems.append(f"PCB version {got_pcb}, expected {pcb}")
    if got_module != module:
        problems.append(f"module {got_module}, expected {module}")
    return problems


def compare_firmware(info: dict | None, fw: float, pcb: int, module: int) -> str:
    """
    How what the board runs relates to what would be flashed.

    Args:
        info (dict | None): Parsed T reply before the upload, or None.
        fw (float): Firmware version of the sketch.
        pcb (int): PCB version to compile in.
        module (int): Module type to compile in.

    Returns:
        str: "same" when the board already runs this version and configuration,
            "downgrade" when it runs a newer version than the sketch, and
            "change" otherwise, including when it reports nothing.
    """
    got_fw, got_pcb, got_module = running_config(info)
    if got_fw is None:
        return "change"
    if got_fw > fw + VERSION_TOLERANCE:
        return "downgrade"
    same_fw = abs(got_fw - fw) <= VERSION_TOLERANCE
    return "same" if same_fw and (got_pcb, got_module) == (pcb, module) else "change"


def describe(fw: float | None, pcb: int | None, module: int | None) -> str:
    """
    One-line description of a firmware configuration.

    Args:
        fw (float | None): Firmware version.
        pcb (int | None): PCB version.
        module (int | None): Module type.

    Returns:
        str: e.g. "FW 1.60, PCB 14 (v1.2 / v1.3, ...), module 0 (SD)".
    """
    fw_text = f"FW {fw:.2f}" if fw is not None else "FW ?"
    pcb_text = (
        f"PCB {pcb} ({PCB_VERSIONS[pcb]})" if pcb in PCB_VERSIONS else f"PCB {pcb}"
    )
    mod_text = (
        f"module {module} ({MODULES[module][0]})"
        if module in MODULES
        else f"module {module}"
    )
    return f"{fw_text}, {pcb_text}, {mod_text}"


# --------------------------------------------------------------------------
# arduino-cli and the board
# --------------------------------------------------------------------------


def list_boards() -> list[dict]:
    """
    List the boards attached by USB.

    Returns:
        list[dict]: As parse_board_list.

    Raises:
        Abort: If arduino-cli fails.
    """
    proc = subprocess.run(
        ["arduino-cli", "board", "list", "--format", "json"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode:
        raise Abort(f"arduino-cli board list failed: {proc.stderr.strip()}")
    return parse_board_list(proc.stdout)


def read_info(port: str, settle: float = 2.0, wait: float = 3.0) -> dict | None:
    """
    Ask the board on a port what it runs, with the T command.

    Best effort: a blank board, another sketch or a busy port gives None.
    The read is bounded by `wait`, so a sketch that prints without pause
    cannot hold it up (test_multimodule.send_cmd reads until the port is quiet).

    Args:
        port (str): Serial port.
        settle (float): Seconds to wait after opening, for boards that reset on open.
        wait (float): Seconds to wait for the reply.

    Returns:
        dict | None: The parsed reply, or None.
    """
    try:
        with serial.Serial(port, BAUD, timeout=1) as ser:
            time.sleep(settle)
            ser.reset_input_buffer()
            ser.write(b"T\n")
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                info = parse_teach(
                    ser.readline().decode("utf-8", errors="replace").strip()
                )
                if info:
                    return info
    except (serial.SerialException, OSError):
        return None
    return None


def wait_for_board(
    before: dict, others=(), timeout: float = REAPPEAR_TIMEOUT
) -> tuple[str, dict]:
    """
    Wait for the board to come back after an upload and answer T.

    Args:
        before (dict): The board as listed before the upload.
        others (Collection[str]): Ports of the boards attached but not chosen.
        timeout (float): Seconds to keep trying.

    Returns:
        tuple: (port, parsed T reply).

    Raises:
        Abort: If it does not answer in time.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        port = match_board(before, list_boards(), others)
        info = read_info(port) if port else None
        if info:
            return port, info
        time.sleep(1)
    raise Abort(f"the board did not answer T within {timeout:.0f} s of the upload")


def source_revision() -> str:
    """
    The commit that last changed the sketch, for the summary.

    Returns:
        str: e.g. "338a8b00 2026-11-16"; empty outside a git checkout.
    """
    git = ["git", "-C", HERE]
    try:
        rev = subprocess.run(
            git + ["log", "-1", "--format=%h %cs", "--", INO_NAME],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        dirty = subprocess.run(
            git + ["status", "--porcelain", "--", INO_NAME],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"{rev}, with uncommitted changes" if dirty else rev
