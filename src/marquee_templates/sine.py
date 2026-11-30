"""The sine table components draw angles with: 256 steps a turn, scaled by 1024.

The generator writes it into mt_types.h (mt::isin), and the previewer uses this list, so
the firmware and the previews compute exactly the same points. Rounded half up.
"""

from __future__ import annotations

import math

STEPS = 256
SCALE = 1024

SINE = [math.floor(SCALE * math.sin(2 * math.pi * i / STEPS) + 0.5) for i in range(STEPS)]


def isin(angle: int) -> int:
    """sin of angle (in 1/256 turns, any integer), times 1024."""
    return SINE[angle & (STEPS - 1)]


def icos(angle: int) -> int:
    return SINE[(angle + STEPS // 4) & (STEPS - 1)]


def rdiv(value: int, divisor: int) -> int:
    """value / divisor rounded half up (toward plus infinity at .5), as mt::rdiv does."""
    return (value + divisor // 2) // divisor
