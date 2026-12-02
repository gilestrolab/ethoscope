"""
Finding the board to work on, and asking the person at the terminal.

Shared by flash_multimodule.py, which lists boards with arduino-cli, and
test_multimodule.py, which needs only pyserial and lists the USB serial ports itself.
"""

import argparse

from multimodule_board import Abort
from serial.tools import list_ports

# USB vendor ids of Arduino boards (Arduino LLC, and arduino.org's older boards).
ARDUINO_VIDS = {0x2341, 0x2A03}


def ask(label: str, menu: list[str], parse, default=None):
    """
    Ask for a value until a valid one is given.

    Args:
        label (str): What is asked for.
        menu (list[str]): The choices, one line each.
        parse (callable): Turns the answer into a value; raises
            argparse.ArgumentTypeError when it is not one.
        default: Returned on an empty answer, when not None.

    Returns:
        The parsed answer.

    Raises:
        Abort: On end of input.
    """
    print(f"\n{label}:")
    for line in menu:
        print(f"  {line}")
    suffix = f" [{default}]" if default is not None else ""
    while True:
        try:
            text = input(f"{label}{suffix}: ").strip()
        except EOFError:
            raise Abort("no answer given") from None
        if not text and default is not None:
            return default
        try:
            return parse(text)
        except argparse.ArgumentTypeError as e:
            print(f"  {e}")


def choose_board(
    boards: list[dict],
    port: str | None,
    interactive: bool,
    how_to_name_it: str = "pass --port",
) -> dict | None:
    """
    Pick the board to work on.

    Args:
        boards (list[dict]): Boards attached, from list_boards() or usb_serial_ports().
        port (str | None): The port named on the command line, if any.
        interactive (bool): Whether stdin is a terminal.
        how_to_name_it (str): How to name the port, for the error message.

    Returns:
        dict | None: The board; None when nothing is attached.

    Raises:
        Abort: If several are attached and nobody can be asked which.
    """
    if port:
        known = [b for b in boards if b["port"] == port]
        if known:
            return known[0]
        return {"port": port, "name": "board", "fqbn": None, "serial": "", "usb_id": ""}
    if len(boards) <= 1:
        return boards[0] if boards else None
    if not interactive:
        raise Abort(
            "several boards attached ("
            + ", ".join(b["port"] for b in boards)
            + f"); {how_to_name_it}"
        )

    def pick(text):
        if text.isdigit() and 1 <= int(text) <= len(boards):
            return boards[int(text) - 1]
        raise argparse.ArgumentTypeError(f"pick 1-{len(boards)}")

    menu = [f"{i}  {b['port']}  {b['name']}" for i, b in enumerate(boards, 1)]
    return ask("Board", menu, pick)


def usb_serial_ports(ports=None) -> list[dict]:
    """
    The USB serial ports, as boards in the form list_boards() gives them.

    Ports of Arduino boards, by USB vendor, are the only ones listed when there are
    any, so that another USB serial device (a DAM monitor interface, say) neither
    gets asked about nor gets sent commands. Clones with their own USB chip are
    listed only when no Arduino is.

    Args:
        ports (list | None): pyserial ListPortInfo objects; the system's by default.

    Returns:
        list[dict]: {port, name, fqbn (None), serial, usb_id}, sorted by port.
    """
    if ports is None:
        ports = list_ports.comports()
    usb = [p for p in ports if p.vid is not None]
    chosen = [p for p in usb if p.vid in ARDUINO_VIDS] or usb
    return [
        {
            "port": p.device,
            "name": p.product or p.description or "USB serial device",
            "fqbn": None,
            "serial": p.serial_number or "",
            "usb_id": f"0x{p.vid:04x}:0x{p.pid or 0:04x}",
        }
        for p in sorted(chosen, key=lambda p: p.device)
    ]
