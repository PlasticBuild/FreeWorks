"""Bind Exercise 18 boss display coordinates independently of the sketch seam."""

from math import cos, radians, sin
from pathlib import Path
from runpy import run_path


HERE = Path(__file__).resolve().parent
BOSS = run_path(str(HERE.parent / "four-loop-analysis/relocate-boss-layout.py"))


def anchor_xy(span, bore, offset, angle):
    """Return the first quadrant bore's +X anchor in meters."""
    phase = radians(angle)
    arm = offset / 1000
    return span / 2000 + arm * cos(phase) + bore / 1000, arm * sin(phase)


def relocate(suffix, dimensions):
    """Keep the existing constrained archive roster and bind live dimensions."""
    parameters = BOSS["EXACT_CONSTRAINED_CASES"][1 if dimensions.bore == 9 else 0]
    anchor = anchor_xy(dimensions.span, dimensions.bore, dimensions.offset, dimensions.angle)
    return BOSS["relocate"](suffix, **dict(parameters, anchor_xy=anchor))
