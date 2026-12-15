"""
Tests for the arduino-cli commands of the multimodule bench tool (arduino_cli.py).

run() is tested on real processes laid out as arduino-cli lays out avrdude: a child
that moves itself into a process group of its own. One test compiles the real
sketch, and it is skipped where arduino-cli or the AVR core is missing.
"""

import os
import shutil
import signal
import subprocess
import sys
import time

import pytest

from ethoscope.tests.fixtures.multimodule import TOOL_DIR, board_mod, cli


def test_compile_command_passes_both_defines_in_the_user_hook():
    cmd = cli.compile_command("arduino:avr:micro", 14, 0, "/tmp/b")
    assert "compiler.cpp.extra_flags=-DPCBVERSION=14 -DMODULE=0" in cmd
    assert not any(arg.startswith("build.extra_flags") for arg in cmd)
    assert cmd[cmd.index("--build-path") + 1] == "/tmp/b"
    assert cmd[-1] == TOOL_DIR


# --------------------------------------------------------------------------
# run(): nothing it started outlives it
# --------------------------------------------------------------------------

# Stands in for arduino-cli: starts a "programmer" in a process group of its own,
# as arduino-cli does avrdude, writes its pid, prints `line` `times` times, waits.
SPAWNER = """
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c",
                          "import os, time; os.setpgid(0, 0); time.sleep(60)"])
with open(sys.argv[1], "w") as f:
    f.write(str(child.pid))
for _ in range(int(sys.argv[3])):
    print(sys.argv[2], flush=True)
    time.sleep(0.1)
time.sleep(60)
"""

needs_proc_and_pkill = pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("pkill") is None,
    reason="checks processes through /proc and stops them with pkill",
)


def _spawner(tmp_path, line="working", times=1):
    """The command, and the file its programmer's pid will be in."""
    pid_file = tmp_path / "programmer.pid"
    return [sys.executable, "-c", SPAWNER, str(pid_file), line, str(times)], pid_file


def _gone(pid_file, within=5.0):
    """Whether the programmer has ended (or is a zombie awaiting its reaper)."""
    deadline = time.monotonic() + within
    pid = int(pid_file.read_text())
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except FileNotFoundError:
            return True
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)  # do not leave it behind if the test fails
    return False


def test_run_returns_the_exit_code_and_shows_the_output(capsys):
    cmd = [sys.executable, "-c", "print('compiled'); raise SystemExit(3)"]
    assert cli.run(cmd, "Compile", 30) == 3
    out = capsys.readouterr().out
    assert ">> Compile:" in out and "compiled" in out


@needs_proc_and_pkill
def test_timeout_stops_the_programmer_too(tmp_path):
    cmd, pid_file = _spawner(tmp_path)
    with pytest.raises(board_mod.Abort, match="timed out after 2 s"):
        cli.run(cmd, "Upload", 2)
    assert _gone(pid_file)


@needs_proc_and_pkill
def test_gives_up_on_repeated_failure_and_stops_the_programmer(tmp_path, capsys):
    cmd, pid_file = _spawner(tmp_path, "avrdude: sign-on command: status -1", 50)
    started = time.monotonic()
    code = cli.run(cmd, "Upload", 60, "sign-on command: status -1", 3)
    assert code < 0 and time.monotonic() - started < 10
    assert _gone(pid_file)
    out = capsys.readouterr().out
    assert out.count("status -1\n") == 3  # relayed lines; no more after the third
    assert "Upload stopped" in out


@needs_proc_and_pkill
def test_occasional_failure_lines_do_not_stop_it(tmp_path):
    script = "print('sign-on command: status -1', flush=True); print('done')"
    cmd = [sys.executable, "-c", script]
    assert cli.run(cmd, "Upload", 30, "sign-on command: status -1", 3) == 0


@needs_proc_and_pkill
def test_ctrl_c_stops_the_programmer_too(tmp_path, monkeypatch):
    cmd, pid_file = _spawner(tmp_path)
    real_wait = subprocess.Popen.wait

    def interrupted_wait(self, timeout=None):
        if self.args != cmd:  # pkill, run by stop_session
            return real_wait(self, timeout)
        while not pid_file.exists() or not pid_file.read_text():
            time.sleep(0.05)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "wait", interrupted_wait)
    with pytest.raises(KeyboardInterrupt):
        cli.run(cmd, "Upload", 60)
    assert _gone(pid_file)


# --------------------------------------------------------------------------
# The real compiler
# --------------------------------------------------------------------------


def _avr_core_installed():
    """Whether arduino-cli and the arduino:avr core are installed."""
    if shutil.which("arduino-cli") is None:
        return False
    listing = subprocess.run(
        ["arduino-cli", "core", "list"], capture_output=True, text=True
    )
    return "arduino:avr " in listing.stdout


@pytest.mark.slow
def test_compile_command_builds_the_sketch(tmp_path):
    if not _avr_core_installed():
        pytest.skip("arduino-cli with arduino:avr not installed")
    cmd = cli.compile_command("arduino:avr:micro", 14, 4, str(tmp_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr
    binary = (tmp_path / "ethoscope_multimodule.ino.elf").read_bytes()
    assert b"LED Optogenetic Module" in binary
