#!/usr/bin/env python3
"""
Flash the multimodule firmware to a board on USB, then run the board test.

Compiles the sketch in this checkout for the PCB version and module chosen,
uploads it with arduino-cli, checks that the board reports the new firmware and
configuration, and runs test_multimodule.py against it.

The PCB version and module are asked for, offering the values the board
already runs as defaults; --pcb and --module skip the questions.

A board that already runs this firmware and configuration, or a newer firmware,
gets a warning and is not flashed unless confirmed or --force is given; it is
still tested.

Usage:
    ./flash_multimodule.py                          # ask, flash, test
    ./flash_multimodule.py --pcb 14 --module SD     # no questions about the config
    ./flash_multimodule.py --yes                    # update it, keeping its configuration
    ./flash_multimodule.py --yes --force            # reflash even if already up to date
    ./flash_multimodule.py --compile-only --pcb 12 --module LED

Needs arduino-cli with the board's core installed (arduino:avr for the Micro,
arduino:megaavr for the Nano Every) and pyserial.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time

# Reason: run as a script, this folder is on sys.path and the sibling imports.
from arduino_cli import compile_command, run, upload_command
from board_choice import ask, choose_board
from multimodule_board import (
    DEFAULT_FQBN,
    HERE,
    INO_NAME,
    MODULES,
    PCB_VERSIONS,
    Abort,
    compare_firmware,
    describe,
    list_boards,
    parse_module,
    parse_pcb,
    read_info,
    running_config,
    source_revision,
    source_version,
    verify,
    wait_for_board,
)

TEST_SCRIPT = os.path.join(HERE, "test_multimodule.py")
UPLOAD_ATTEMPTS = 3
UPLOAD_RETRY_PAUSE = 3  # seconds
# avrdude's line for each sign-on its programmer does not answer. Nothing is erased
# or written before the sign-on, so an upload can be stopped safely at that point.
SIGNON_FAILED = "sign-on command: status -1"
SIGNON_FAILURES = 3


# --------------------------------------------------------------------------
# Questions
# --------------------------------------------------------------------------


def resolve(given, default, interactive: bool, assume_yes: bool, flag: str, **question):
    """
    Settle one setting: the command line, else the board's value, else ask.

    The board's value is taken without asking only with --yes, or when there
    is no terminal to ask on.

    Args:
        given: Value from the command line, or None.
        default: Value the board runs now, or None.
        interactive (bool): Whether stdin is a terminal.
        assume_yes (bool): Whether --yes was given.
        flag (str): The option that sets it, for the error message.
        **question: label, menu and parse, passed on to ask().

    Returns:
        The value.

    Raises:
        Abort: If it is not given, the board does not say, and nobody can be asked.
    """
    if given is not None:
        return given
    if default is not None and (assume_yes or not interactive):
        return default
    if interactive:
        return ask(default=default, **question)
    raise Abort(
        f"{flag} is needed: no board reported it, and there is no terminal to ask on"
    )


def confirm(question: str, assume_yes: bool, interactive: bool) -> bool:
    """
    Ask a yes/no question, defaulting to no.

    Args:
        question (str): The question.
        assume_yes (bool): Whether --yes was given.
        interactive (bool): Whether stdin is a terminal.

    Returns:
        bool: True to go ahead.
    """
    if assume_yes:
        return True
    if not interactive:
        print("Refusing to go ahead non-interactively without --yes.")
        return False
    try:
        return input(f"\n{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def run_board_test(port: str) -> int:
    """
    Run test_multimodule.py against the board.

    Args:
        port (str): Serial port.

    Returns:
        int: The test's exit code (0 = all passed).
    """
    print(f"\n>> Board test: {os.path.basename(TEST_SCRIPT)} {port}", flush=True)
    code = subprocess.run([sys.executable, TEST_SCRIPT, port]).returncode
    print(f"\n{'Board test passed.' if code == 0 else 'BOARD TEST FAILED.'}")
    return code


def decide_flash(
    state: str, running: dict | None, fw: float, port: str, args, interactive: bool
):
    """
    Decide whether to flash, warning first when it would change nothing or downgrade.

    Args:
        state (str): From compare_firmware(): "change", "same" or "downgrade".
        running (dict | None): The board's T reply before the upload.
        fw (float): Firmware version of the sketch.
        port (str): The board's port, for the questions.
        args (argparse.Namespace): The options (yes, force, no_test).
        interactive (bool): Whether stdin is a terminal.

    Returns:
        bool | None: True to flash; False to test without flashing; None to stop.
    """
    test_note = (
        ""
        if args.no_test
        else ", then run the board test (it switches on every channel)"
    )
    if state == "same":
        print(
            "\nWARNING: the board already runs this firmware and configuration. "
            "Reflashing changes nothing, unless the sketch changed without a VERSION bump."
        )
    elif state == "downgrade":
        print(
            f"\nWARNING: the board runs FW {running_config(running)[0]:.2f}, newer than "
            f"this checkout's {fw:.2f}: flashing would downgrade it."
        )
    if state == "change" or args.force:
        return (
            True
            if confirm(f"Flash {port}{test_note}?", args.yes, interactive)
            else None
        )
    if interactive and not args.yes:
        return confirm(f"Reflash {port} anyway{test_note}?", False, True)
    print("Not flashing it; --force would.")
    return False


def test_without_flashing(port: str, args, interactive: bool) -> int:
    """
    Run the board test on a board left as it is.

    Args:
        port (str): Serial port.
        args (argparse.Namespace): The options (yes, no_test).
        interactive (bool): Whether stdin is a terminal.

    Returns:
        int: The test's exit code; 0 with --no-test; 1 if the test is declined.
    """
    if args.no_test:
        return 0
    question = f"Run the board test on {port} (it switches on every channel)?"
    if not confirm(question, args.yes, interactive):
        print("Nothing done.")
        return 1
    return run_board_test(port)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """
    Parse the command line.

    Args:
        argv (list[str] | None): Arguments; None reads sys.argv.

    Returns:
        argparse.Namespace: The options.
    """
    p = argparse.ArgumentParser(
        description="Flash the multimodule firmware in this checkout to a board on USB, "
        "then run the board test.",
        epilog="PCB versions: "
        + "; ".join(f"{k} = {v}" for k, v in PCB_VERSIONS.items())
        + ".  Modules: "
        + "; ".join(f"{k} = {n}" for k, (n, _) in MODULES.items())
        + ".",
    )
    p.add_argument(
        "--pcb",
        "--hw",
        type=parse_pcb,
        help="PCB (hardware) version: 10, 11, 12, 13 or 14",
    )
    p.add_argument(
        "--module",
        type=parse_module,
        help="module, by number (0-4) or name (SD, AGOSD, AGO, mAGOLED, LED)",
    )
    p.add_argument("--port", help="serial port (default: the Arduino found on USB)")
    p.add_argument(
        "--fqbn", help="board FQBN (default: as arduino-cli identifies the board)"
    )
    p.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="do not ask: keep what the board runs for anything not given, flash "
        "without confirming; a board already up to date is only tested",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="flash even a board that already runs this firmware and configuration, "
        "or a newer firmware",
    )
    p.add_argument(
        "--compile-only", action="store_true", help="compile, but do not upload or test"
    )
    p.add_argument(
        "--no-test",
        action="store_true",
        help="flash and verify, but skip the board test",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """
    Compile, upload, verify, test.

    Args:
        argv (list[str] | None): Arguments; None reads sys.argv.

    Returns:
        int: 0 on success, 1 on any failure (including a failed board test).
    """
    args = parse_args(argv)
    interactive = sys.stdin.isatty()
    try:
        return flash(args, interactive)
    except Abort as e:
        sys.stdout.flush()  # Reason: keep the order when stdout is piped
        print(f"\nERROR: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        sys.stdout.flush()
        print("\nInterrupted.", file=sys.stderr)
        return 1


def flash(args: argparse.Namespace, interactive: bool) -> int:
    """
    The steps of main(), raising Abort on failure.

    Args:
        args (argparse.Namespace): The options.
        interactive (bool): Whether stdin is a terminal.

    Returns:
        int: Exit code.
    """
    if shutil.which("arduino-cli") is None:
        raise Abort(
            "arduino-cli is not on PATH: https://arduino.github.io/arduino-cli/latest/installation/"
        )

    fw = source_version(os.path.join(HERE, INO_NAME))
    if fw is None:
        raise Abort(f"cannot read VERSION from {INO_NAME}")
    revision = source_revision()
    print(
        f"Firmware   {fw:.2f} in this checkout" + (f" ({revision})" if revision else "")
    )

    boards = list_boards()
    board = choose_board(boards, args.port, interactive)
    if board is None and not args.compile_only:
        raise Abort("no Arduino found on USB: plug the board in, or pass --port")
    others = {b["port"] for b in boards} - {board["port"] if board else None}

    running = None
    if board:
        print(f"Board      {board['name']} on {board['port']}")
        running = read_info(board["port"])
        if running:
            print(f"Running    {describe(*running_config(running))}")
        else:
            print(
                "Running    no answer to T: a blank board, another sketch, or the port is busy"
            )

    fqbn = (
        args.fqbn
        or (board or {}).get("fqbn")
        or (DEFAULT_FQBN if args.compile_only else None)
    )
    if not fqbn:
        raise Abort(
            f"cannot tell which board is on {board['port']}; pass --fqbn "
            "(arduino:avr:micro for the Micro, arduino:megaavr:nona4809 for the Nano Every)"
        )

    _, run_pcb, run_module = running_config(running)
    pcb = resolve(
        args.pcb,
        run_pcb if run_pcb in PCB_VERSIONS else None,
        interactive,
        args.yes,
        "--pcb",
        label="PCB version",
        menu=[f"{k}  {v}" for k, v in PCB_VERSIONS.items()],
        parse=parse_pcb,
    )
    module = resolve(
        args.module,
        run_module if run_module in MODULES else None,
        interactive,
        args.yes,
        "--module",
        label="Module",
        menu=[f"{k}  {n:<8} {d}" for k, (n, d) in MODULES.items()],
        parse=parse_module,
    )

    print(f"\nTarget     {describe(fw, pcb, module)}  [{fqbn}]")
    if not args.compile_only:
        state = compare_firmware(running, fw, pcb, module)
        go = decide_flash(state, running, fw, board["port"], args, interactive)
        if go is None:
            print("Nothing flashed.")
            return 1
        if not go:
            return test_without_flashing(board["port"], args, interactive)

    with tempfile.TemporaryDirectory(prefix="multimodule_build_") as build_dir:
        code = run(compile_command(fqbn, pcb, module, build_dir), "Compile", 600)
        if code:
            raise Abort(f"compile failed (arduino-cli exit code {code})")
        if args.compile_only:
            print("\nCompiled; nothing uploaded (--compile-only).")
            return 0
        upload = upload_command(fqbn, board["port"], build_dir)
        # Reason: on Linux a Nano Every's USB bridge often ignores the programmer's
        # sign-on on the first uploads after it is plugged in, and a later upload
        # works (as in ArduinoCore-megaavr#124, cause unknown; seen here on
        # 2026-11-24 and -25, and a second touch signed on at once). avrdude
        # alone retries the sign-on 33 times over 165 s, long enough that the board
        # got unplugged, so a failing attempt is stopped after a few tries and
        # started again from arduino-cli's 1200-baud touch.
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            code = run(upload, "Upload", 180, SIGNON_FAILED, SIGNON_FAILURES)
            if not code:
                break
            if attempt == UPLOAD_ATTEMPTS:
                raise Abort(
                    f"upload failed {UPLOAD_ATTEMPTS} times (exit code {code}); "
                    "see the README on uploads to a Nano Every"
                )
            print(
                f"\nUpload failed (exit code {code}); trying again in "
                f"{UPLOAD_RETRY_PAUSE} s ({attempt + 1} of {UPLOAD_ATTEMPTS}). "
                "Leave the board plugged in.",
                flush=True,
            )
            time.sleep(UPLOAD_RETRY_PAUSE)

    print("\n>> Waiting for the board to answer ...", flush=True)
    port, info = wait_for_board(board, others)
    problems = verify(info, fw, pcb, module)
    if problems:
        raise Abort(
            f"the board on {port} does not run what was flashed: " + "; ".join(problems)
        )
    print(f"Verified   {describe(*running_config(info))} on {port}")

    return 0 if args.no_test else run_board_test(port)


if __name__ == "__main__":
    sys.exit(main())
