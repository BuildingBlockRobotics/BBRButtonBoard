# bbr-buttonboard

Python client for the [BBR Button Board](https://bbrbuttonboard.com/), a
modular driver station panel for FIRST robotics.

The board works as a game controller with nothing installed. This library is
for making the panel react to the robot: a short script on the Driver Station
laptop reads robot state (from NetworkTables, in FRC) and sets key colours,
display text and pictures to match.

## Install

```sh
pip install bbr-buttonboard
```

Python 3.9 or newer. The only dependency is `pyserial`. Two extras:

```sh
pip install "bbr-buttonboard[pictures]"       # Pillow, to load images onto display tiles
pip install "bbr-buttonboard[networktables]"  # pyntcore, for the companion app
```

## A first script

```python
from buttonboard import Board

with Board.open() as board:          # finds the port by itself
    leds = board.led_layer()

    while True:
        arm_fault = read_from_networktables("arm_fault")
        in_range = read_from_networktables("in_scoring_range")

        leds.set(3, "red" if arm_fault else "off")
        leds.set(7, "green" if in_range else "off", fx="breathe")
        leds.flush()                 # sends only what changed
```

Display tiles take text the same way:

```python
board.screen(5).text(0, "ABORT", fg="black", bg="red").flush()
```

`MockBoard` is an in-process board, so a script can be written and tested
with no hardware attached:

```python
from buttonboard import MockBoard

board = MockBoard()
board.led(3, "red")
print(board.state.leds)              # {('btn', 3): 'led 3 FF0000'}
```

Only one program can have the board open at a time. Close the config app's
browser tab before running a script, and the other way round.

A `disp2` can draw lines, rectangles and text that move with the robot:

```python
canvas = board.canvas(6)
wheel = canvas.layer()
wheel.box(40, 14, 9, 19, heading, "lime")
canvas.flush()                       # sends only what changed
```

`examples/` has four complete programs: a swerve drive, the robot on the
field, and the REEFSCAPE reef from above and from the side. Each runs with `--demo` (no robot) and
`--mock --png out.png` (no board either).

It also has scripts for a board in desk mode on a computer, each runnable with `--mock` (no board):

| Script | What it does |
| --- | --- |
| `ds_volume.py` | The computer's volume as a bar on a disp2, and the Mute key red while muted |
| `ds_mic.py` | A microphone mute key, red while the mic is muted |
| `ds_focus.py` | A focus timer on one key, with the time on a seg4 or a text display |
| `ds_hourglass.py` | The same timer drawn on a disp2 |
| `ds_sysmon.py` | CPU, memory and network on a disp2 (needs `psutil`) |
| `ds_nowplaying.py` | The track playing in Spotify or Music on a disp1, disp2 or disp3 |
| `ds_midi_knob.py` | One enc1 as a four-control MIDI synth editor, shown on a disp2 |

## bbctl

Installing the package also installs `bbctl`, a console for the board's
config channel:

```sh
bbctl                       # interactive
bbctl hello stats           # run commands and exit
bbctl -p COM7 "led reset"   # explicit port
```

## Documentation

* [Install and first script](https://buttonboard.buildingblockrobotics.com/driver-station/install.html)
* [API summary](https://buttonboard.buildingblockrobotics.com/driver-station/api.html)
* [Config channel commands](https://buttonboard.buildingblockrobotics.com/reference/commands.html)

## Tests

```sh
python tests/test_buttonboard.py
```

No hardware and no pytest needed.

## FTC (Java)

[`ftc/`](https://github.com/BuildingBlockRobotics/BBRButtonBoard/tree/main/ftc) holds the Java helpers for an FTC OpMode: changing a screen
key's legend mid-match with `gamepad.rumble()`, and reading a knob through a
trigger. FTC teams copy the files into TeamCode; see [ftc/README.md](https://github.com/BuildingBlockRobotics/BBRButtonBoard/blob/main/ftc/README.md).

## About this repository

This is a published copy of the library. It is developed alongside the
Button Board firmware and exported here for each release, so a pull request
is welcome but will be applied upstream and come back in the next export.

The `§` references in the source point into the Button Board protocol
specification, which is not published yet.

## Licence

MIT. See [LICENSE](LICENSE).
