"""
The arduino-cli commands flash_multimodule.py runs, and how it runs them.

arduino-cli starts avrdude in a process group of its own, so neither Ctrl-C at the
terminal nor killing arduino-cli reaches it. avrdude 6.3 then never exits once its
port goes away: it spins on the vanished device. On 2026-11-25 two of them were
found, one running since the day before, each holding a full core and the ttyACM
number of a board unplugged mid-upload. avrdude stays in the session it was started
in, though, so run() gives arduino-cli a session of its own and kills that whole
session whenever it stops a command early.
"""

import shlex
import subprocess
import threading

from multimodule_board import HERE, Abort


def compile_command(fqbn: str, pcb: int, module: int, build_dir: str) -> list[str]:
    """
    The arduino-cli command that builds the sketch for a configuration.

    Both values go on the command line, so the sketch ignores any local
    versions.h. They go in compiler.cpp.extra_flags, not build.extra_flags,
    which the board definition owns (see ethoscope/hardware/interfaces/firmware.py).

    Args:
        fqbn (str): Fully Qualified Board Name.
        pcb (int): PCB version.
        module (int): Module type.
        build_dir (str): Where the build goes.

    Returns:
        list[str]: The command.
    """
    return [
        "arduino-cli",
        "compile",
        "--fqbn",
        fqbn,
        "--build-path",
        build_dir,
        "--build-property",
        f"compiler.cpp.extra_flags=-DPCBVERSION={pcb} -DMODULE={module}",
        HERE,
    ]


def upload_command(fqbn: str, port: str, build_dir: str) -> list[str]:
    """
    The arduino-cli command that uploads a finished build.

    Args:
        fqbn (str): Fully Qualified Board Name.
        port (str): Serial port.
        build_dir (str): The build compile_command produced.

    Returns:
        list[str]: The command.
    """
    return [
        "arduino-cli",
        "upload",
        "--fqbn",
        fqbn,
        "--port",
        port,
        "--input-dir",
        build_dir,
    ]


def stop_session(proc: subprocess.Popen) -> None:
    """
    Kill a command started in a session of its own, and everything it started.

    Args:
        proc (subprocess.Popen): A command started with start_new_session=True,
            not yet waited for, so its pid is still the session's id.
    """
    try:
        subprocess.run(["pkill", "-KILL", "-s", str(proc.pid)], check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass  # without pkill, at least the command itself goes
    proc.kill()


def run(
    cmd: list[str],
    what: str,
    timeout: int,
    give_up_on: str | None = None,
    give_up_after: int = 3,
) -> int:
    """
    Run a command with its output on the terminal; stop it and all it started early.

    Args:
        cmd (list[str]): The command.
        what (str): What it does, for the messages.
        timeout (int): Seconds before giving up.
        give_up_on (str | None): Text in the output that means the command cannot
            succeed; once it has appeared `give_up_after` times the command is stopped.
        give_up_after (int): How many times.

    Returns:
        int: The exit code; negative if the command was stopped for give_up_on.

    Raises:
        Abort: If it times out.
    """
    print(f"\n>> {what}: {shlex.join(cmd)}", flush=True)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    seen = []

    def relay():
        for line in proc.stdout:
            print(line, end="", flush=True)
            if give_up_on and give_up_on in line:
                seen.append(line)
                if len(seen) == give_up_after:
                    stop_session(proc)

    reader = threading.Thread(target=relay, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_session(proc)
        raise Abort(f"{what} timed out after {timeout} s") from None
    except BaseException:  # Ctrl-C: nothing it started may outlive the tool
        stop_session(proc)
        raise
    finally:
        reader.join(timeout=5)
    if len(seen) >= give_up_after:
        print(f"\n{what} stopped: {give_up_on!r} {len(seen)} times.", flush=True)
    return code
