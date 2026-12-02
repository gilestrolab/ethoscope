"""
Tests for the bench tool that flashes and tests a multimodule board.

The choice of settings and the order of the steps are tested with the board and
arduino-cli replaced; the helpers have tests of their own in
test_multimodule_board.py and test_arduino_cli.py.
"""

import pytest

from ethoscope.tests.fixtures.multimodule import NANO_EVERY, board_mod, teach, tool

# --------------------------------------------------------------------------
# Choosing the settings
# --------------------------------------------------------------------------


class TestResolve:
    """Command line, else the board's value, else ask."""

    QUESTION = {"label": "PCB version", "menu": [], "parse": board_mod.parse_pcb}

    def test_command_line_wins(self):
        assert tool.resolve(11, 10, True, False, "--pcb", **self.QUESTION) == 11

    def test_board_value_with_yes_or_without_a_terminal(self):
        assert tool.resolve(None, 10, True, True, "--pcb", **self.QUESTION) == 10
        assert tool.resolve(None, 10, False, False, "--pcb", **self.QUESTION) == 10

    def test_nothing_to_go_on_without_a_terminal(self):
        with pytest.raises(board_mod.Abort, match="--pcb"):
            tool.resolve(None, None, False, True, "--pcb", **self.QUESTION)

    def test_asks_again_until_valid(self, monkeypatch, capsys):
        answers = iter(["99", "14"])
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        assert tool.resolve(None, 10, True, False, "--pcb", **self.QUESTION) == 14
        assert "not a PCB version" in capsys.readouterr().out

    def test_empty_answer_takes_the_board_value(self, monkeypatch):
        monkeypatch.setattr("builtins.input", lambda _: "")
        assert tool.resolve(None, 12, True, False, "--pcb", **self.QUESTION) == 12

    def test_end_of_input_aborts(self, monkeypatch):
        def eof(_):
            raise EOFError

        monkeypatch.setattr("builtins.input", eof)
        with pytest.raises(board_mod.Abort):
            tool.resolve(None, None, True, False, "--pcb", **self.QUESTION)


# --------------------------------------------------------------------------
# The whole run, with the board and arduino-cli replaced
# --------------------------------------------------------------------------


@pytest.fixture
def bench(monkeypatch):
    """Replace every step that touches arduino-cli or the board; record calls."""
    calls = {"run": [], "test": [], "replies": [teach("1.50", 10, 0)]}
    after_upload = teach("1.60", 10, 0)

    monkeypatch.setattr(tool.shutil, "which", lambda _: "/usr/bin/arduino-cli")
    monkeypatch.setattr(tool, "source_version", lambda _: 1.6)
    monkeypatch.setattr(tool, "source_revision", lambda: "abc1234 2026-11-24")
    monkeypatch.setattr(tool, "list_boards", lambda: [NANO_EVERY])
    monkeypatch.setattr(tool, "read_info", lambda port: calls["replies"][0])
    monkeypatch.setattr(
        tool,
        "run",
        lambda cmd, what, timeout, *_: calls["run"].append((what, cmd)) or 0,
    )

    def wait_for_board(before, others=()):
        calls["others"] = others
        return before["port"], calls["after"]

    monkeypatch.setattr(tool, "wait_for_board", wait_for_board)
    monkeypatch.setattr(
        tool, "run_board_test", lambda port: calls["test"].append(port) or 0
    )
    monkeypatch.setattr(tool.sys.stdin, "isatty", lambda: False)
    calls["after"] = after_upload
    return calls


class TestFlashRun:
    """The order of the steps and what stops them."""

    def test_yes_reflashes_what_the_board_runs_and_tests_it(self, bench):
        assert tool.main(["--yes"]) == 0
        (compile_step, cmd), (upload_step, upload) = bench["run"]
        assert compile_step == "Compile" and upload_step == "Upload"
        assert "compiler.cpp.extra_flags=-DPCBVERSION=10 -DMODULE=0" in cmd
        assert "arduino:megaavr:nona4809" in cmd
        assert upload[upload.index("--port") + 1] == "/dev/ttyACM0"
        assert bench["test"] == ["/dev/ttyACM0"]

    def test_refuses_without_yes_when_nobody_can_confirm(self, bench):
        assert tool.main(["--pcb", "14", "--module", "4"]) == 1
        assert bench["run"] == []

    def test_wrong_firmware_after_upload_skips_the_test(self, bench, capsys):
        bench["after"] = teach("1.60", 10, 4)
        assert tool.main(["--yes"]) == 1
        assert bench["test"] == []
        assert "module 4, expected 0" in capsys.readouterr().err

    def test_failed_board_test_fails_the_run(self, bench, monkeypatch):
        monkeypatch.setattr(tool, "run_board_test", lambda port: 1)
        assert tool.main(["--yes"]) == 1

    def test_blank_board_needs_the_config_given(self, bench, capsys):
        bench["replies"] = [None]
        assert tool.main(["--yes"]) == 1
        assert "--pcb is needed" in capsys.readouterr().err
        assert bench["run"] == []
        bench["after"] = teach("1.60", 14, 4)
        assert tool.main(["--yes", "--pcb", "14", "--module", "LED"]) == 0
        assert "-DPCBVERSION=14 -DMODULE=4" in " ".join(bench["run"][0][1])

    @staticmethod
    def _failing_uploads(monkeypatch, bench, failures):
        """Make the first `failures` uploads fail; skip the pause before a retry."""
        left = {"n": failures}

        def run(cmd, what, timeout, *_):
            bench["run"].append((what, cmd))
            if what == "Upload" and left["n"]:
                left["n"] -= 1
                return 1
            return 0

        monkeypatch.setattr(tool, "run", run)
        monkeypatch.setattr(tool.time, "sleep", lambda _: None)

    def test_upload_is_tried_again(self, bench, monkeypatch):
        self._failing_uploads(monkeypatch, bench, failures=2)
        assert tool.main(["--yes"]) == 0
        steps = [w for w, _ in bench["run"]]
        assert steps == ["Compile"] + ["Upload"] * 3
        assert bench["test"] == ["/dev/ttyACM0"]

    def test_upload_failing_every_time_stops_the_run(self, bench, monkeypatch, capsys):
        self._failing_uploads(monkeypatch, bench, failures=tool.UPLOAD_ATTEMPTS)
        assert tool.main(["--yes"]) == 1
        steps = [w for w, _ in bench["run"]]
        assert steps == ["Compile"] + ["Upload"] * tool.UPLOAD_ATTEMPTS
        assert bench["test"] == []
        assert f"upload failed {tool.UPLOAD_ATTEMPTS} times" in capsys.readouterr().err

    def test_upload_gives_up_on_a_silent_programmer(self, bench, monkeypatch):
        given = []

        def run(cmd, what, timeout, *give_up):
            given.append((what, give_up))
            return 0

        monkeypatch.setattr(tool, "run", run)
        assert tool.main(["--yes"]) == 0
        assert given[0] == ("Compile", ())
        assert given[1] == ("Upload", (tool.SIGNON_FAILED, tool.SIGNON_FAILURES))

    def test_upload_timeout_is_not_retried(self, bench, monkeypatch, capsys):
        def run(cmd, what, timeout, *_):
            bench["run"].append((what, cmd))
            if what == "Upload":
                raise board_mod.Abort("Upload timed out after 180 s")
            return 0

        monkeypatch.setattr(tool, "run", run)
        assert tool.main(["--yes"]) == 1
        assert [w for w, _ in bench["run"]] == ["Compile", "Upload"]
        assert "timed out" in capsys.readouterr().err

    def test_failed_compile_uploads_nothing(self, bench, monkeypatch, capsys):
        def run(cmd, what, timeout, *_):
            bench["run"].append((what, cmd))
            return 1

        monkeypatch.setattr(tool, "run", run)
        assert tool.main(["--yes"]) == 1
        assert [w for w, _ in bench["run"]] == ["Compile"]
        assert "compile failed" in capsys.readouterr().err

    def test_other_boards_are_not_taken_for_the_flashed_one(self, bench, monkeypatch):
        other = dict(NANO_EVERY, port="/dev/ttyACM1", serial="OTHER")
        monkeypatch.setattr(tool, "list_boards", lambda: [NANO_EVERY, other])
        assert tool.main(["--yes", "--port", "/dev/ttyACM0"]) == 0
        assert bench["others"] == {"/dev/ttyACM1"}

    def test_compile_only_does_not_upload_or_test(self, bench):
        assert tool.main(["--compile-only", "--yes"]) == 0
        assert [what for what, _ in bench["run"]] == ["Compile"]
        assert bench["test"] == []

    def test_up_to_date_board_is_warned_about_and_only_tested(self, bench, capsys):
        bench["replies"] = [teach("1.60", 10, 0)]
        assert tool.main(["--yes"]) == 0
        assert bench["run"] == []
        assert bench["test"] == ["/dev/ttyACM0"]
        out = capsys.readouterr().out
        assert "WARNING: the board already runs" in out and "--force" in out

    def test_force_reflashes_an_up_to_date_board(self, bench):
        bench["replies"] = [teach("1.60", 10, 0)]
        assert tool.main(["--yes", "--force"]) == 0
        assert [w for w, _ in bench["run"]] == ["Compile", "Upload"]
        assert bench["test"] == ["/dev/ttyACM0"]

    def test_newer_board_is_not_downgraded(self, bench, capsys):
        bench["replies"] = [teach("1.70", 10, 0)]
        assert tool.main(["--yes"]) == 0
        assert bench["run"] == []
        assert "flashing would downgrade it" in capsys.readouterr().out

    def test_same_version_new_module_is_flashed_without_warning(self, bench, capsys):
        bench["replies"] = [teach("1.60", 10, 0)]
        bench["after"] = teach("1.60", 10, 4)
        assert tool.main(["--yes", "--module", "LED"]) == 0
        assert [w for w, _ in bench["run"]] == ["Compile", "Upload"]
        assert "WARNING" not in capsys.readouterr().out

    def test_up_to_date_with_no_test_does_nothing(self, bench):
        bench["replies"] = [teach("1.60", 10, 0)]
        assert tool.main(["--yes", "--no-test"]) == 0
        assert bench["run"] == [] and bench["test"] == []

    def test_up_to_date_without_yes_or_terminal_refuses(self, bench):
        bench["replies"] = [teach("1.60", 10, 0)]
        assert tool.main(["--pcb", "10", "--module", "0"]) == 1
        assert bench["run"] == [] and bench["test"] == []

    @pytest.mark.parametrize(
        "answers,flashed,tested,code",
        [
            (["y"], True, True, 0),  # reflash anyway
            (["n", "y"], False, True, 0),  # test only
            (["", "n"], False, False, 1),  # nothing
        ],
    )
    def test_up_to_date_asks_at_a_terminal(
        self, bench, monkeypatch, answers, flashed, tested, code
    ):
        bench["replies"] = [teach("1.60", 10, 0)]
        monkeypatch.setattr(tool.sys.stdin, "isatty", lambda: True)
        replies = iter(answers)
        monkeypatch.setattr("builtins.input", lambda _: next(replies))
        assert tool.main(["--pcb", "10", "--module", "0"]) == code
        assert bool(bench["run"]) == flashed
        assert bool(bench["test"]) == tested

    def test_compile_only_without_a_board(self, bench, monkeypatch):
        monkeypatch.setattr(tool, "list_boards", lambda: [])
        argv = ["--compile-only", "--pcb", "12", "--module", "LED"]
        assert tool.main(argv) == 0
        ((_, cmd),) = bench["run"]
        assert cmd[cmd.index("--fqbn") + 1] == board_mod.DEFAULT_FQBN

    def test_no_board_attached(self, bench, monkeypatch, capsys):
        monkeypatch.setattr(tool, "list_boards", lambda: [])
        assert tool.main(["--yes", "--pcb", "14", "--module", "0"]) == 1
        assert "no Arduino found" in capsys.readouterr().err

    def test_unidentified_board_needs_fqbn(self, bench, monkeypatch, capsys):
        clone = dict(NANO_EVERY, fqbn=None, name="unidentified board")
        monkeypatch.setattr(tool, "list_boards", lambda: [clone])
        assert tool.main(["--yes"]) == 1
        assert "--fqbn" in capsys.readouterr().err
