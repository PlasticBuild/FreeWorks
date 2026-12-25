# SPDX-License-Identifier: LGPL-2.1-or-later
"""Small 2D vector helpers on (x, y) tuples, for the snap engine."""

import math


def add(a, b):
    return (a[0] + b[0], a[1] + b[1])


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def mul(a, s):
    return (a[0] * s, a[1] * s)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def length(a):
    return math.hypot(a[0], a[1])


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def unit(a):
    n = length(a)
    return (a[0] / n, a[1] / n) if n > 0.0 else (0.0, 0.0)


def perp(a):
    """a turned 90 degrees counter-clockwise."""
    return (-a[1], a[0])


def xy(v):
    """(x, y) of a FreeCAD vector."""
    return (v.x, v.y)


class Gauge:
    """How far apart things look in the view, in sketch units. Looking square at the sketch (flat) these are
    the sketch's own distances. In a view that is tilted a pixel is worth more of the sketch in one direction
    than in the other: a snap must reach as far on the screen in both. right and up: what one pixel to the
    right and one up are in the sketch."""
    __slots__ = ("flat", "pixel", "m", "reach")

    def __init__(self, right=None, up=None):
        self.flat, self.pixel, self.m, self.reach = True, 0.0, None, 1.0
        if right is None or up is None:
            return
        a, b, area = length(right), length(up), abs(cross(right, up))
        if not area > 1e-6 * a * b or not a > 0.0 or not math.isfinite(area):
            return
        if abs(a - b) <= 0.02 * max(a, b) and abs(dot(right, up)) <= 0.02 * a * b:
            return
        self.flat = False
        p = self.pixel = math.sqrt(area)            # sketch units per pixel, as many as a square pixel of that area has
        k = p / cross(right, up)
        self.m = (up[1] * k, -up[0] * k, -right[1] * k, right[0] * k)
        # the circle round a point that holds all that looks no farther than r: radius r * reach
        half = 0.5 * (a * a + b * b)
        self.reach = math.sqrt(half + math.sqrt(max(half * half - area * area, 0.0))) / p

    def length(self, v):
        if self.flat:
            return math.hypot(v[0], v[1])
        m = self.m
        return math.hypot(m[0] * v[0] + m[1] * v[1], m[2] * v[0] + m[3] * v[1])

    def gap(self, a, b):
        return self.length((a[0] - b[0], a[1] - b[1]))

    def beside(self, direction, offset):
        """How far offset looks from the line through (0, 0) along direction."""
        n = self.length(direction)
        return abs(cross(direction, offset)) / n if n > 0.0 else self.length(offset)

    def along(self, direction, offset):
        """The multiple of direction that looks nearest to offset."""
        if self.flat:
            return dot(direction, offset) / dot(direction, direction)
        m = self.m
        d = (m[0] * direction[0] + m[1] * direction[1], m[2] * direction[0] + m[3] * direction[1])
        o = (m[0] * offset[0] + m[1] * offset[1], m[2] * offset[0] + m[3] * offset[1])
        return dot(d, o) / dot(d, d)


FLAT = Gauge()
