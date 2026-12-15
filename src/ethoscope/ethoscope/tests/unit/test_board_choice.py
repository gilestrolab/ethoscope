"""
Tests for finding the board to work on (board_choice.py), and for the port detection
of the board test, test_multimodule.py, which uses it when no port is given.

The serial ports are pyserial ListPortInfo stand-ins; no board is needed.
"""

from types import SimpleNamespace

import pytest

from ethoscope.tests.fixtures.multimodule import NANO_EVERY, board_mod, choice, smoke


def port(device, vid=None, pid=None, product=None, serial=None):
    """A stand-in for pyserial's ListPortInfo."""
    return SimpleNamespace(
        device=device,
        vid=vid,
        pid=pid,
        product=product,
        description="n/a" if vid is None else (product or "USB serial"),
        serial_number=serial,
    )


UART = port("/dev/ttyS0")
EVERY = port("/dev/ttyACM2", 0x2341, 0x0058, "Arduino Nano Every", "EBBC8FA6")
MICRO = port("/dev/ttyACM0", 0x2341, 0x8037, "Arduino Micro")
OLD_MICRO = port("/dev/ttyACM1", 0x2A03, 0x8037, "Arduino Micro")
DAM_INTERFACE = port("/dev/ttyUSB0", 0x10C4, 0xEA60, "TriKinetics PSIU", "0309")
CLONE = port("/dev/ttyUSB1", 0x1A86, 0x7523, None)


class TestChooseBoard:
    """Which board to work on."""

    def test_single_board(self):
        assert choice.choose_board([NANO_EVERY], None, False) == NANO_EVERY

    def test_none_attached(self):
        assert choice.choose_board([], None, True) is None

    def test_port_not_listed(self):
        board = choice.choose_board([NANO_EVERY], "/dev/ttyUSB3", False)
        assert board["port"] == "/dev/ttyUSB3" and board["fqbn"] is None

    def test_several_without_a_terminal(self):
        two = [NANO_EVERY, dict(NANO_EVERY, port="/dev/ttyACM1")]
        with pytest.raises(board_mod.Abort, match="--port"):
            choice.choose_board(two, None, False)
        with pytest.raises(board_mod.Abort, match="give the port"):
            choice.choose_board(two, None, False, how_to_name_it="give the port")

    def test_several_asks_which(self, monkeypatch):
        two = [NANO_EVERY, dict(NANO_EVERY, port="/dev/ttyACM1")]
        monkeypatch.setattr("builtins.input", lambda _: "2")
        assert choice.choose_board(two, None, True)["port"] == "/dev/ttyACM1"


class TestUsbSerialPorts:
    """The USB serial ports, as boards."""

    def test_an_arduino_as_a_board(self):
        (board,) = choice.usb_serial_ports([UART, EVERY])
        assert board == {
            "port": "/dev/ttyACM2",
            "name": "Arduino Nano Every",
            "fqbn": None,
            "serial": "EBBC8FA6",
            "usb_id": "0x2341:0x0058",
        }

    def test_other_usb_serial_devices_are_left_out_when_an_arduino_is_there(self):
        ports = [DAM_INTERFACE, EVERY, CLONE]
        assert [b["port"] for b in choice.usb_serial_ports(ports)] == ["/dev/ttyACM2"]

    def test_both_arduino_vendors_sorted_by_port(self):
        boards = choice.usb_serial_ports([EVERY, OLD_MICRO, MICRO])
        assert [b["port"] for b in boards] == [
            "/dev/ttyACM0",
            "/dev/ttyACM1",
            "/dev/ttyACM2",
        ]

    def test_clones_are_listed_when_no_arduino_is(self):
        boards = choice.usb_serial_ports([UART, CLONE, DAM_INTERFACE])
        assert [b["port"] for b in boards] == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
        assert boards[1]["name"] == "USB serial" and boards[1]["serial"] == ""

    def test_motherboard_uarts_are_not_boards(self):
        assert choice.usb_serial_ports([UART, port("/dev/ttyS1")]) == []


class TestBoardTestFindsThePort:
    """test_multimodule.py without a port."""

    @pytest.fixture
    def attached(self, monkeypatch):
        """Set the ports on USB; no terminal unless a test says so."""
        ports = []
        monkeypatch.setattr(
            smoke, "usb_serial_ports", lambda: choice.usb_serial_ports(ports)
        )
        monkeypatch.setattr(smoke.sys.stdin, "isatty", lambda: False)
        return ports

    def test_the_only_arduino(self, attached, capsys):
        attached += [DAM_INTERFACE, EVERY]
        assert smoke.find_port() == "/dev/ttyACM2"
        assert "Found Arduino Nano Every on /dev/ttyACM2" in capsys.readouterr().out

    def test_none(self, attached):
        with pytest.raises(board_mod.Abort, match="no board found"):
            smoke.find_port()

    def test_several_without_a_terminal_names_the_argument(self, attached):
        attached += [EVERY, MICRO]
        with pytest.raises(board_mod.Abort, match="test_multimodule.py /dev/ttyACM0"):
            smoke.find_port()

    def test_several_asks_at_a_terminal(self, attached, monkeypatch):
        attached += [EVERY, MICRO]
        monkeypatch.setattr(smoke.sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda _: "2")
        assert smoke.find_port() == "/dev/ttyACM2"

    def _main(self, monkeypatch, argv):
        """Run the board test up to opening the port; return the port it opened."""
        opened = []

        def no_board(port, *args, **kwargs):
            opened.append(port)
            raise smoke.serial.SerialException("stand-in")

        monkeypatch.setattr(smoke.serial, "Serial", no_board)
        monkeypatch.setattr(smoke.sys, "argv", ["test_multimodule.py", *argv])
        with pytest.raises(SystemExit) as stop:
            smoke.main()
        assert stop.value.code == 1
        return opened

    def test_main_opens_the_port_it_found(self, attached, monkeypatch):
        attached += [EVERY]
        assert self._main(monkeypatch, []) == ["/dev/ttyACM2"]

    def test_main_uses_a_port_given_without_looking(self, attached, monkeypatch):
        attached += [EVERY, MICRO]  # would need a choice
        assert self._main(monkeypatch, ["/dev/ttyUSB7"]) == ["/dev/ttyUSB7"]

    def test_main_fails_cleanly_without_a_board(self, attached, monkeypatch, capsys):
        assert self._main(monkeypatch, ["--identify"]) == []
        assert "FAIL: no board found" in capsys.readouterr().out
