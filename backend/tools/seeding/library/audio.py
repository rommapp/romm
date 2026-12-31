import io
import math
import random
import wave
from collections.abc import Callable
from functools import cache

RATE = 8000
STEP = RATE * 60 // 137 // 4

# fmt: off
KICK  = "x.x....x..x....." "x.x.......x..x.." "x..x....x.x....." "..x...x...x....."
SNARE = "....x..o....x..." "....x.o..o..x..o" "....x..o.o..x..." "....x..o....x.xx"
HAT   = "x.x.x.x.x.x.x.x." "x.x.x.x.x.x.x.x." "x.x.x.x.x.x.x.x." "x.x.x.x.x.x....."
CRASH = "................" "................" "................" "............x..."
CUICA = "................" "..........u..d.." "................" "......u.u.d....."
# fmt: on

SECONDS = STEP * len(KICK) / RATE
PITCHES = (330, 370, 415, 294)

Voice = Callable[[float, random.Random], float]


def _kick(t: float, noise: random.Random) -> float:
    return 0.9 * math.sin(2 * math.pi * (110 - 200 * t) * t) * math.exp(-18 * t)


def _snare(t: float, noise: random.Random) -> float:
    return 0.5 * noise.uniform(-1, 1) * math.exp(-22 * t)


def _ghost(t: float, noise: random.Random) -> float:
    return 0.35 * _snare(t, noise)


def _hat(t: float, noise: random.Random) -> float:
    return 0.15 * noise.uniform(-1, 1) * math.exp(-90 * t)


def _crash(t: float, noise: random.Random) -> float:
    return 0.45 * noise.uniform(-1, 1) * math.exp(-4 * t)


def _cuica(start: float, end: float, length: float) -> Voice:
    def voice(t: float, noise: random.Random) -> float:
        phase = 2 * math.pi * (start * t + (end - start) * t * t / (2 * length))
        tone = math.sin(phase) + 0.5 * math.sin(2 * phase) + 0.25 * math.sin(3 * phase)
        return 0.2 * tone * math.sqrt(math.sin(math.pi * t / length))

    return voice


@cache
def breakbeat(variant: int) -> bytes:
    noise = random.Random(variant)  # nosec B311
    pitch = PITCHES[variant]
    lines: tuple[tuple[str, str, Voice, float], ...] = (
        (KICK, "x", _kick, 0.25),
        (SNARE, "x", _snare, 0.25),
        (SNARE, "o", _ghost, 0.15),
        (HAT, "x", _hat, 0.06),
        (CRASH, "x", _crash, 0.9),
        (CUICA, "u", _cuica(pitch, pitch * 2, 0.18), 0.18),
        (CUICA, "d", _cuica(pitch * 2, pitch, 0.22), 0.22),
    )
    mix = [0.0] * (STEP * len(KICK))
    for line, mark, voice, length in lines:
        for step_number, hit in enumerate(line):
            if hit != mark:
                continue
            start = step_number * STEP
            for i in range(min(int(length * RATE), len(mix) - start)):
                mix[start + i] += voice(i / RATE, noise)
    return encode_wav(mix, RATE)


def encode_wav(mix: list[float], rate: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(1)
        audio.setframerate(rate)
        audio.writeframes(bytes(round(127.5 + 127 * max(-1, min(1, v))) for v in mix))
    return buffer.getvalue()
