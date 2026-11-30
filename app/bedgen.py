"""Procedurally generated music beds, so the music feature works out of the box with nothing to license.

They are simple, quiet pads that loop cleanly. Users can add their own tracks in the Music panel.
"""
from __future__ import annotations

import numpy as np

from .audio import SR

_NOTE = {n: i for i, n in enumerate(["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"])}


def _hz(name: str, octave: int) -> float:
    return 440.0 * 2 ** ((_NOTE[name] - 9 + 12 * (octave - 4)) / 12)


def _pad(chords: list[list[tuple[str, int]]], seconds_per_chord: float, vibrato: float, bright: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds_per_chord * SR)
    t = np.arange(n) / SR
    out = []
    for chord in chords:
        seg = np.zeros(n)
        for name, octv in chord:
            f = _hz(name, octv)
            for det in (-0.07, 0.0, 0.07):                  # three slightly detuned voices per note
                ph = rng.uniform(0, 2 * np.pi)
                lfo = 1 + vibrato * np.sin(2 * np.pi * rng.uniform(0.15, 0.4) * t + ph)
                seg += np.sin(2 * np.pi * f * (1 + det * 0.01) * t * lfo + ph)
                seg += bright * 0.35 * np.sin(4 * np.pi * f * t + ph)
        win = np.minimum(1.0, np.minimum(t, t[::-1]) / (seconds_per_chord * 0.35))       # chords overlap-ish
        out.append(seg * (0.5 - 0.5 * np.cos(np.pi * win)))
    x = np.concatenate(out)
    x = x / (np.max(np.abs(x)) or 1.0)
    fade = int(0.8 * SR)
    ramp = np.linspace(0, 1, fade)
    x[:fade] *= ramp
    x[-fade:] *= ramp[::-1]
    return (x * 0.5).astype(np.float32)


BEDS = {
    "ambient-pad": ("Ambient pad (generated)", lambda: _pad(
        [[("C", 3), ("G", 3), ("E", 4)], [("A", 2), ("E", 3), ("C", 4)], [("F", 2), ("C", 3), ("A", 3)], [("G", 2), ("D", 3), ("B", 3)]],
        7.0, 0.003, 0.4, 1)),
    "warm-drone": ("Warm drone (generated)", lambda: _pad(
        [[("D", 2), ("A", 2), ("D", 3), ("F#", 3)], [("B", 1), ("F#", 2), ("B", 2), ("D", 3)]], 10.0, 0.002, 0.2, 2)),
    "bright-bed": ("Bright bed (generated)", lambda: _pad(
        [[("G", 3), ("D", 4), ("B", 4)], [("E", 3), ("B", 3), ("G", 4)], [("C", 3), ("G", 3), ("E", 4)], [("D", 3), ("A", 3), ("F#", 4)]],
        5.0, 0.004, 0.9, 3)),
}
