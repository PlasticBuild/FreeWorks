# SPDX-License-Identifier: LGPL-2.1-or-later
"""Metric geometry shared by the measured cut, pattern, mirror and fillet writers."""

from dataclasses import dataclass
from math import hypot, isfinite


@dataclass(frozen=True)
class Layout:
    outer: float
    depth: float
    x: float
    y: float
    pitch: float
    fillet: float

    @property
    def bores(self):
        return self.bore_centers(2)

    def bore_centers(self, instances):
        return ((-self.x, self.y), *((self.x + index*self.pitch, self.y) for index in range(instances)))

    def check_radius(self, radius, *, instances=2):
        if not (all(map(isfinite, (self.outer, self.depth, self.x, self.y, self.pitch, self.fillet, radius))) and
                self.x > 0 and self.pitch > 0 and 0 < self.fillet < self.depth and instances >= 2):
            raise ValueError("Expected the measured blind boss, through bores, and top fillet")
        tolerance = 1e-9
        last = self.x + (instances - 1) * self.pitch
        clearance = min(self.x, self.pitch / 2, self.outer - self.fillet - hypot(last, self.y))
        if not tolerance < radius < clearance - tolerance:
            raise ValueError("The radius must keep the through bores separate and clear of the top fillet")


DEFAULT_LAYOUT = Layout(.024, .016, .005, 0., .010, .00235)
