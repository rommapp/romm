import math
import random
from functools import cache

from tools.seeding.library.audio import (
    PITCHES,
    SECONDS,
    Voice,
    _crash,
    _cuica,
    _hat,
    _kick,
    _snare,
    breakbeat,
    encode_wav,
)

RATE = 22050
STEPS = 64
STEP_SECONDS = SECONDS / STEPS
NOTES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _choir(pitch: float) -> Voice:
    def voice(t: float, noise: random.Random) -> float:
        wobble = 0.004 * math.sin(2 * math.pi * 5 * t)
        phase = 2 * math.pi * pitch * t
        tone = math.sin(phase + wobble * pitch) + math.sin(phase * 1.006)
        return 0.5 * (tone + 0.4 * math.sin(2 * phase)) * min(1, t / 0.4)

    return voice


def _bell(pitch: float) -> Voice:
    def voice(t: float, noise: random.Random) -> float:
        phase = 2 * math.pi * pitch * t
        return (math.sin(phase) + 0.5 * math.sin(2.76 * phase)) * math.exp(-2 * t)

    return voice


def _pulse(pitch: float) -> Voice:
    def voice(t: float, noise: random.Random) -> float:
        return (1.0 if (t * pitch) % 1 < 0.25 else -0.33) * math.exp(-3 * t)

    return voice


def _triangle(pitch: float) -> Voice:
    def voice(t: float, noise: random.Random) -> float:
        return 4 * abs((t * pitch) % 1 - 0.5) - 1

    return voice


# fmt: off
ASHES = (
    (_choir, 0.16, "D3 - - - - - - - - - - - - - - - A#2 - - - - - - - - - - - - - - - "
                   "G2 - - - - - - - - - - - - - - - A2 - - - - - - - - - - - - - - -"),
    (_choir, 0.12, "F4 - - - - - - - E4 - - - - - - - D4 - - - - - - - - - - - - - - - "
                   "A#3 - - - - - - - D4 - - - - - - - C#4 - - - - - - - - - - - - - - -"),
    (_bell, 0.18,  "D5 . . . . . . . . . . . . . . . . . . . . . . . F5 . . . . . . . "
                   ". . . . . . . . . . . . . . . . E5 - - - - - - - . . . . . . . ."),
)

LULLABY = (
    (_pulse, 0.18, "A4 - - - C5 - - - G5 - - - - - E5 - F5 - - - E5 - C5 - D5 - - - - - - - "
                   "A#4 - - - D5 - - - F5 - - - E5 - D5 - C5 - - - - - - - - - - - . . . ."),
    (_triangle, 0.3, "F2 - C3 - A3 - C3 - C2 - G2 - E3 - G2 - D2 - A2 - F3 - A2 - A#1 - F2 - D3 - F2 - "
                     "G1 - D2 - A#2 - D2 - A#1 - F2 - D3 - F2 - C2 - G2 - E3 - G2 - F2 - - - - - - -"),
)

HOP = (
    (_pulse, 0.22, "G4 C5 . E5 G5 . E5 . F5 . D5 A#4 . . C5 . G4 C5 . E5 G5 . A#5 . A5 G5 . E5 . . D5 . "
                   "A4 D5 . F5 A5 . F5 . G5 . E5 C5 . . D5 . A#4 . D5 . F5 . A5 . G5 . C6 . . . . ."),
    (_triangle, 0.3, "C2 . C3 . C2 . C3 . A#1 . A#2 . A#1 . A#2 . C2 . C3 . C2 . C3 . F2 . F3 . G2 . G3 . "
                     "D2 . D3 . D2 . D3 . C2 . C3 . C2 . C3 . A#1 . A#2 . A#1 . A#2 . C2 . C3 . C2 . . ."),
)

DRUMS = {
    "ashes": ((_kick,  "x..............................x................x.........x.x.x."),),
    "lullaby": ((_hat, "........x...............x...............x...............x......."),),
    "hop": (
        (_kick,        "x.......x.x.....x.......x.x.....x.......x.x.....x.......x......."),
        (_snare,       "....x.......x.......x.......x.......x.......x.......x.......x.x."),
        (_hat,         "x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x.x."),
        (_crash,       "........................................................x......."),
    ),
}
# fmt: on

CUICA_STEPS = {"ashes": (60,), "lullaby": (61,), "hop": (59, 62)}
TUNES = {"ashes": ASHES, "lullaby": LULLABY, "hop": HOP}


def _frequency(note: str) -> float:
    semitone = NOTES[note[0]] + ("#" in note)
    midi = 12 * (int(note[-1]) + 1) + semitone
    return 440.0 * 2 ** ((midi - 69) / 12)


def _notes(line: str) -> list[tuple[int, int, str]]:
    tokens = line.split()
    notes = []
    for step_number, token in enumerate(tokens):
        if token in (".", "-"):
            continue
        length = 1
        while (
            step_number + length < len(tokens) and tokens[step_number + length] == "-"
        ):
            length += 1
        notes.append((step_number, length, token))
    return notes


def _add(
    mix: list[float],
    noise: random.Random,
    step_number: int,
    seconds: float,
    voice: Voice,
    volume: float,
) -> None:
    start = round(step_number * STEP_SECONDS * RATE)
    size = min(round(seconds * RATE), len(mix) - start)
    fade = round(0.008 * RATE)
    for i in range(size):
        edge = min(1.0, i / fade, (size - i) / fade)
        mix[start + i] += volume * edge * voice(i / RATE, noise)


@cache
def tune(name: str) -> bytes:
    noise = random.Random(name)  # nosec B311
    mix = [0.0] * round(SECONDS * RATE)
    for instrument, volume, line in TUNES[name]:
        for step_number, length, note in _notes(line):
            voice = instrument(_frequency(note))
            _add(mix, noise, step_number, length * STEP_SECONDS, voice, volume)
    for drum, line in DRUMS[name]:
        for step_number, hit in enumerate(line):
            if hit == "x":
                _add(mix, noise, step_number, 0.3, drum, 0.6)
    for step_number in CUICA_STEPS[name]:
        cuica = _cuica(PITCHES[0], PITCHES[0] * 2, 0.18)
        _add(mix, noise, step_number, 0.18, cuica, 1.0)
    return encode_wav(mix, RATE)


SOUNDS = len(PITCHES) + len(TUNES)


def track_audio(number: int) -> bytes:
    choice = number % SOUNDS
    if choice < len(PITCHES):
        return breakbeat(choice)
    return tune(list(TUNES)[choice - len(PITCHES)])
