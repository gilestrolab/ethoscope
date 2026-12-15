"""
Tests for the parsing in the multimodule bench tool (multimodule_board.py).

PCB versions and modules as typed, the board's T reply, arduino-cli's board list,
and finding the board again after an upload; none of it needs a board.
"""

import argparse
import json
import os
import re

import pytest

from ethoscope.tests.fixtures.multimodule import NANO_EVERY, TOOL_DIR, board_mod, teach

# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


class TestParseValues:
    """PCB versions and modules as typed by a person."""

    @pytest.mark.parametrize("text,value", [("10", 10), (" 14 ", 14), ("12", 12)])
    def test_pcb_versions(self, text, value):
        assert board_mod.parse_pcb(text) == value

    @pytest.mark.parametrize("text", ["15", "1.2", "", "v1.0"])
    def test_pcb_rejects_unknown(self, text):
        with pytest.raises(argparse.ArgumentTypeError):
            board_mod.parse_pcb(text)

    @pytest.mark.parametrize(
        "text,value", [("0", 0), ("SD", 0), ("led", 4), ("MagoLed", 3), ("ago", 2)]
    )
    def test_module_by_number_or_name(self, text, value):
        assert board_mod.parse_module(text) == value

    @pytest.mark.parametrize("text", ["5", "-1", "motors", ""])
    def test_module_rejects_unknown(self, text):
        with pytest.raises(argparse.ArgumentTypeError):
            board_mod.parse_module(text)


class TestTeachReply:
    """Reading what the board runs from its T reply."""

    def test_running_config(self):
        assert board_mod.running_config(teach("1.50", 10, 0)) == (1.5, 10, 0)

    def test_nothing_known_without_a_reply(self):
        assert board_mod.running_config(None) == (None, None, None)
        assert board_mod.running_config({"version": "1.0"}) == (None, None, None)

    def test_parse_teach_ignores_other_output(self):
        line = json.dumps(teach())
        assert board_mod.parse_teach(line)["version"] == "FW-1.60;HW-14"
        assert board_mod.parse_teach("Temperature: 25.1") is None
        assert board_mod.parse_teach('{"temp": 25}') is None
        assert board_mod.parse_teach("[1, 2]") is None

    # A board on the 2023 firmware answered this on 2026-11-25; the part after
    # 'arguments' is completed from the reply quoted in commit 449a6cc3.
    OLD_REPLY = (
        "{'version' : 'FW-1.00;HW-10', 'module_name' : 'N20 Sleep Deprivation Module',"
        " 'module_description' : 'Rotates up to twenty N20 geared motors independently',"
        " 'test_button' : { 'title' : 'Test output', 'description' : 'Test all outputs"
        " in a sequence', 'command' : 'D'}, 'command' : 'P','arguments' : {'channel' :"
        " ['The channel to act on', 'MAPSTOROI'], 'duration' : ['The length of the"
        " stimulus in ms']}}"
    )

    def test_old_firmware_reply_is_read(self):
        info = board_mod.parse_teach(self.OLD_REPLY)
        assert board_mod.running_config(info) == (1.0, 10, 0)

    def test_old_reply_with_an_unknown_module_name_leaves_the_module_open(self):
        info = {"version": "FW-1.00;HW-10", "module_name": "Prototype"}
        assert board_mod.running_config(info) == (1.0, 10, None)
        assert board_mod.running_config(dict(info, module_name=["x"]))[2] is None

    def test_a_reply_is_parsed_never_run(self):
        assert board_mod.parse_teach("__import__('os').getcwd()") is None
        assert board_mod.parse_teach("{'version': open('x')}") is None
        assert board_mod.parse_teach("{[1]: 2}") is None

    def test_module_names_match_the_sketch(self):
        with open(os.path.join(TOOL_DIR, board_mod.INO_NAME)) as f:
            pairs = re.findall(
                r'MODULE == (\d+)\)\s*#define MODULE_NAME "([^"]+)"', f.read()
            )
        assert {name: int(n) for n, name in pairs} == board_mod.MODULE_NAMES

    def test_source_version_of_the_sketch(self):
        version = board_mod.source_version(os.path.join(TOOL_DIR, board_mod.INO_NAME))
        assert isinstance(version, float) and version > 0

    def test_source_version_missing(self, tmp_path):
        ino = tmp_path / "x.ino"
        ino.write_text("void setup() {}\n")
        assert board_mod.source_version(str(ino)) is None


class TestVerify:
    """After the upload the board must report what was compiled."""

    def test_matching_board(self):
        # The sketch says 1.6; the board prints FW-1.60.
        assert board_mod.verify(teach("1.60", 14, 0), 1.6, 14, 0) == []

    def test_every_mismatch_is_named(self):
        problems = board_mod.verify(teach("1.50", 10, 0), 1.6, 14, 4)
        assert len(problems) == 3
        assert "firmware" in problems[0] and "PCB" in problems[1]
        assert "module" in problems[2]

    def test_no_reply_is_a_mismatch(self):
        assert len(board_mod.verify(None, 1.6, 14, 0)) == 3


class TestCompareFirmware:
    """What the board runs against what would be flashed."""

    def test_same_version_and_configuration(self):
        # The board prints FW-1.60 for the sketch's 1.6.
        assert board_mod.compare_firmware(teach("1.60", 10, 0), 1.6, 10, 0) == "same"

    def test_same_version_other_configuration_is_a_change(self):
        assert board_mod.compare_firmware(teach("1.60", 10, 0), 1.6, 14, 0) == "change"
        assert board_mod.compare_firmware(teach("1.60", 10, 0), 1.6, 10, 4) == "change"

    def test_older_board_or_no_reply_is_a_change(self):
        assert board_mod.compare_firmware(teach("1.50", 10, 0), 1.6, 10, 0) == "change"
        assert board_mod.compare_firmware(None, 1.6, 10, 0) == "change"

    def test_newer_board_is_a_downgrade_whatever_the_configuration(self):
        assert board_mod.compare_firmware(teach("1.70", 10, 0), 1.6, 10, 0) == (
            "downgrade"
        )
        assert board_mod.compare_firmware(teach("1.70", 10, 0), 1.6, 14, 4) == (
            "downgrade"
        )


BOARD_LIST_1X = {
    "detected_ports": [
        {
            "matching_boards": [
                {"name": "Arduino Nano Every", "fqbn": "arduino:megaavr:nona4809"}
            ],
            "port": {
                "address": "/dev/ttyACM0",
                "protocol": "serial",
                "properties": {
                    "pid": "0x0058",
                    "serialNumber": "E809150651514A4E",
                    "vid": "0x2341",
                },
            },
        },
        {"port": {"address": "/dev/ttyS0", "protocol": "serial", "properties": {}}},
        {"port": {"address": "/dev/ttyUSB0", "protocol": "serial", "properties": {}}},
        {"port": {"address": "192.168.1.5", "protocol": "network"}},
    ]
}


class TestBoardList:
    """Turning arduino-cli's board list into boards worth flashing."""

    def test_identified_board(self):
        boards = board_mod.parse_board_list(json.dumps(BOARD_LIST_1X))
        assert boards[0] == NANO_EVERY

    def test_unidentified_usb_serial_kept_uart_and_network_dropped(self):
        ports = [
            b["port"] for b in board_mod.parse_board_list(json.dumps(BOARD_LIST_1X))
        ]
        assert ports == ["/dev/ttyACM0", "/dev/ttyUSB0"]
        clone = board_mod.parse_board_list(json.dumps(BOARD_LIST_1X))[1]
        assert clone["fqbn"] is None

    def test_old_list_format_and_empty_output(self):
        old = json.dumps(BOARD_LIST_1X["detected_ports"][:1])
        assert board_mod.parse_board_list(old)[0]["fqbn"] == "arduino:megaavr:nona4809"
        assert board_mod.parse_board_list("") == []
        assert board_mod.parse_board_list("{}") == []


class TestMatchBoard:
    """Finding the board again after the upload re-enumerated it."""

    def test_serial_number_wins_when_the_port_moved(self):
        moved = dict(NANO_EVERY, port="/dev/ttyACM1")
        other = dict(NANO_EVERY, port="/dev/ttyACM0", serial="OTHER")
        assert board_mod.match_board(NANO_EVERY, [other, moved]) == "/dev/ttyACM1"

    def test_usb_id_without_a_serial_number(self):
        micro = {"port": "/dev/ttyACM0", "serial": "", "usb_id": "0x2341:0x8037"}
        bootloader = {"port": "/dev/ttyACM0", "serial": "", "usb_id": "0x2341:0x0037"}
        back = dict(micro, port="/dev/ttyACM1")
        assert board_mod.match_board(micro, [bootloader, back]) == "/dev/ttyACM1"

    def test_not_back_yet(self):
        assert board_mod.match_board(NANO_EVERY, []) is None
        two = [dict(NANO_EVERY, port=p, serial=s) for p, s in (("a", "1"), ("b", "2"))]
        assert (
            board_mod.match_board(dict(NANO_EVERY, port="c", serial="3"), two) is None
        )

    def test_never_a_board_that_was_not_flashed(self):
        # A second board of the same kind, attached all along, while the flashed
        # one is still re-enumerating: by USB id, or as the only board listed, it
        # would pass for the flashed one.
        other = dict(NANO_EVERY, port="/dev/ttyACM1", serial="OTHER")
        assert board_mod.match_board(NANO_EVERY, [other], {"/dev/ttyACM1"}) is None
        micro = {"port": "/dev/ttyACM0", "serial": "", "usb_id": "0x2341:0x8037"}
        twin = dict(micro, port="/dev/ttyACM1")
        assert board_mod.match_board(micro, [twin], {"/dev/ttyACM1"}) is None
        back = dict(micro, port="/dev/ttyACM2")
        assert board_mod.match_board(micro, [twin, back], {"/dev/ttyACM1"}) == (
            "/dev/ttyACM2"
        )
