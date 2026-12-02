# Ethoscope Multi-Module Actuator Controller

## Overview

This is the Arduino firmware for the Ethoscope multi-module actuator board. A single
sketch (`ethoscope_multimodule.ino`) drives motors, solenoid valves, and LEDs through
Darlington arrays over a serial connection. The same code compiles into five distinct
module personalities selected at build time, covering sleep-deprivation, odour-arousal,
and optogenetic stimulation use cases.

The firmware is non-blocking (all timing uses `millis()`), self-describing (it can emit
its own capabilities as JSON), and requires no external Arduino libraries.

## Module Types

The active personality is chosen by the `MODULE` define. Each module exposes only the
channels and commands relevant to its hardware:

| MODULE | Name   | Motors | Valves | LEDs | Description                                        |
|:------:|--------|:------:|:------:|:----:|----------------------------------------------------|
| 0      | SD     | 10     | 0      | 0    | N20 Sleep Deprivation — up to twenty N20 geared motors |
| 1      | AGOSD  | 10     | 10     | 0    | Sleep Deprivation + Odour Arousal — motors and valves |
| 2      | AGO    | 0      | 10     | 0    | Odour Arousal — ten solenoid valves                |
| 3      | mAGOLED| 10     | 0      | 10   | Motor + Optogenetic LED — motors on odd, LEDs on even channels |
| 4      | LED    | 0      | 0      | 20   | Optogenetic LEDs — twenty LEDs (CsChrimson, 620–630 nm) |

There are always 20 physical channels (pins 0–19). Motors sit on odd channels, valves
and LEDs on even channels, depending on the module.

## Hardware Requirements

- Arduino Micro (ATmega32U4).
- Ethoscope multi-module PCB (v1.0, v1.1, or v1.2/1.3; v1.2/1.3 optionally with two LED boards).
- Darlington arrays (e.g. ULN2803) for the output channels.
- Power supply sized for the actuators in use:
  - Motors: as rated; the N20 sleep deprivation module runs 6 V motors from 4.8–5 V.
  - Solenoid valves: as per valve specification.
  - LEDs: driven through current-limiting resistors, up to 20 × 20 mA = 400 mA.
- Common ground between the Arduino and the actuator power rail.

## Software Requirements

- Arduino IDE (or `arduino-cli`) with the Arduino Micro board support installed.
- No external libraries — the serial command parser is built in.

## Configuration

Hardware selection is kept in a local, gitignored header so your board setup is not
tracked. Copy the example and edit it before compiling:

```sh
cp versions.h.example versions.h
```

Then set the two values in `versions.h` to match your board:

```cpp
#define PCBVERSION 10    // 10 = v1.0, 11 = v1.1, 14 = v1.2/1.3,
                         // 12/13 = v1.2/1.3 driving two LED boards
#define MODULE 0         // 0=SD, 1=AGOSD, 2=AGO, 3=mAGOLED, 4=LED
```

Flash the sketch:

- Connect the Arduino Micro.
- Select the correct board and port in the Arduino IDE.
- Compile and upload `ethoscope_multimodule.ino`.

The two values can also be given on the command line, where they take precedence
over `versions.h`, which is then not needed:

```sh
arduino-cli compile --fqbn arduino:avr:micro \
  --build-property "compiler.cpp.extra_flags=-DPCBVERSION=11 -DMODULE=0" .
```

This is what the ethoscope does itself when the firmware is updated from the node
(Module Info → Update Firmware): it reads `PCBVERSION` and `MODULE` from the
running board, so the update keeps the board's configuration.

## Flashing and testing a board on the bench

`flash_multimodule.py` takes a board plugged into the workstation by USB from
whatever it runs to a tested board. It:

1. finds the board with `arduino-cli board list`, which also identifies a Micro or a
   Nano Every;
2. asks the board what it runs (`T`) and offers its PCB version and module as the
   defaults, or asks with no default if the board is blank;
3. compiles the sketch in this checkout with both values on the command line, so a
   local `versions.h` plays no part, and uploads it;
4. waits for the board to come back, even on another port, and checks that it reports
   the new firmware version, PCB version and module;
5. runs `test_multimodule.py` on it. **The test switches on every channel**: motors
   spin, valves open, LEDs light.

```sh
./flash_multimodule.py                            # asks for PCB and module, confirms, flashes, tests
./flash_multimodule.py --pcb 14 --module SD       # no questions about the configuration
./flash_multimodule.py --yes                      # update it, keeping its configuration, no questions
./flash_multimodule.py --compile-only --pcb 12 --module LED   # build only, no board needed
```

A board that already runs this firmware version and configuration gets a warning, and so
does one running a newer version than this checkout, since flashing would downgrade it.
Neither is flashed unless you answer yes to "Reflash anyway?", or give `--force` (needed
with `--yes` or without a terminal). The board test still runs. A board on the same
version with a different PCB or module is a real change and is flashed without a warning.
Reflashing the same version is the way to load sketch changes made without a `VERSION`
bump.

`--hw` is an alias of `--pcb`. The module can be given by number or by name (`SD`,
`AGOSD`, `AGO`, `mAGOLED`, `LED`). `--port` and `--fqbn` override the detection, which
matters for clones arduino-cli cannot identify. `--no-test` stops after the check.
Without a terminal the tool never asks: it needs `--yes`, plus `--pcb` and `--module`
for a board that does not report them. It exits 0 only if the flash, the check and the
board test all succeed.

A board still on the 2023 firmware (FW-1.00) answers `T` in an older format. The tool
reads it, and takes the module from the name the board reports.

### Uploads to a Nano Every

On Linux, a Nano Every's USB chip, which is also its programmer, often ignores the
programmer sign-on on the first uploads after the board is plugged in:

```
avrdude: jtagmkII_getsync(): sign-on command: status -1
```

A later attempt works, and the board then keeps working until it is unplugged. This
matches an open report against the Nano Every on Linux
([ArduinoCore-megaavr#124](https://github.com/arduino/ArduinoCore-megaavr/issues/124));
its cause is not established. avrdude alone keeps trying for 165 s, so the tool stops
an attempt after three of these lines and starts again, up to three attempts. Nothing
is erased or written before the sign-on, so a stopped attempt leaves the board as it
was. **Leave the board plugged in while this happens.**

Expect `jtagmkII_initialize(): Cannot locate "flash" and "boot" memories` on every
Nano Every upload: it is harmless.

Ctrl-C, a timeout or a stopped attempt also stops avrdude, which arduino-cli starts
out of reach of Ctrl-C. An avrdude left running after its board is unplugged spins on
the vanished port, using a full core, until killed (`pkill avrdude`).

It needs `arduino-cli` with the board's core (`arduino:avr` for the Micro,
`arduino:megaavr` for the Nano Every), `pyserial`, and `pkill`. The helpers are in
`multimodule_board.py` (parsing, the serial port), `arduino_cli.py` (running
arduino-cli) and `board_choice.py` (finding the board, shared with the board test).
The tests are `test_flash_multimodule.py`, `test_multimodule_board.py`,
`test_arduino_cli.py` and `test_board_choice.py` in `src/ethoscope/ethoscope/tests/unit/`.

## Serial Interface

- **Baud rate**: 115200 (fixed).
- **Format**: ASCII commands terminated by newline or carriage return.

Only the commands relevant to the compiled module are active.

| Command | Format                       | Description                              | Modules |
|:-------:|------------------------------|------------------------------------------|---------|
| `P`     | `P [0-19] [ms]`              | Pulse a single channel for N ms          | all     |
| `A`     | `A [s]`                      | Activate all motors for N seconds        | motors  |
| `W`     | `W [ch] [on_ms] [off_ms] [n]`| Pulse train on one channel (n cycles)    | LEDs    |
| `B`     | `B [s]`                      | Activate all LEDs for N seconds          | LEDs    |
| `X`     | `X [on_ms] [off_ms] [n]`     | Pulse train on all LEDs (n cycles)       | LEDs    |
| `D`     | `D`                          | Run a demo sequence over all channels    | all     |
| `T`     | `T`                          | Emit module capabilities as JSON         | all     |
| `H`     | `H`                          | Show the help/command menu               | all     |

### Examples

```text
P 5 1000        # Channel 5 on for 1000 ms
A 5             # All motors on for 5 s
W 4 100 900 30  # Channel 4: 30 pulses of 100 ms on / 900 ms off
B 3             # All LEDs on for 3 s
X 100 900 10    # All LEDs: 10 pulses of 100 ms on / 900 ms off
```

Pulse trains (`W`/`X`) are useful for optogenetic protocols where continuous
illumination would cause depolarization block.

### Capability discovery (`T`)

The `T` command returns a JSON description of the firmware version, module type,
channel counts, and available commands. This lets a host (e.g. the node) learn a
module's abilities dynamically rather than hard-coding them. Example, without the
`interface` object that lists the commands:

```json
{"version":"FW-1.60;HW-14","module":{"name":"N20 Sleep Deprivation Module",
 "description":"Rotates up to twenty N20 geared motors independently","type":0},
 "capabilities":{"motors":10,"valves":0,"leds":0,"total_channels":20,"num_actuators":10}}
```

## Testing

`test_multimodule.py` is a standalone smoke test. It connects to the board, queries
capabilities with `T`, and exercises every command supported by the reported module,
returning exit code 0 on success and 1 on failure.

```sh
pip install pyserial
python test_multimodule.py                  # finds the board on USB
python test_multimodule.py /dev/ttyACM1     # or names its port
```

Without a port it takes the Arduino on USB, recognised by its USB vendor. Other USB
serial devices, such as a DAM monitor interface, are left alone while an Arduino is
attached; a clone with its own USB chip is found when it is the only USB serial device.
With several boards it asks which one, and without a terminal it stops and lists them.

`flash_multimodule.py` (above) runs it after flashing.

## Safety

- All activations are non-blocking and time-limited.
- Channel numbers and durations are validated; invalid input returns an `ERROR` line.
- `A` / `A`-off staggers motor switching (`ACTIVATION_DELAY`) to avoid current inrush.
- An `emergencyShutdown()` routine disables every output at once. A commented current-
  monitoring block (e.g. ACS712) is included as a starting point for overload protection.

## Troubleshooting

**Channels not activating**
1. Verify power supply connections and ratings.
2. Confirm `PCBVERSION` and `MODULE` are set correctly in `versions.h`.
3. Check Darlington array orientation and wiring.
4. Confirm the serial port is at 115200 baud.

**Random or unintended activations**
1. Inspect for ground loops or electrical noise.
2. Check serial cable integrity and shielding.
3. Ensure adequate current limiting and protection.

## License

MIT License. Author: Giorgio Gilestro &lt;giorgio@gilest.ro&gt;
