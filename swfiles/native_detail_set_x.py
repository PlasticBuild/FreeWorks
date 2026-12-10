# SPDX-License-Identifier: LGPL-2.1-or-later
"""Horizontal placement for the measured two-Detail drawing."""

from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into

from .native_detail_set import DEFINITION, DISPLAY, HEADER, inspect, require, same, values


START = (.18921528239130653, .13096841305186915)
END = (.19525, .1375)
PAPER_X = (.22121528571428561, .09496842857142854)
PAPER_Y = (.03972160313228199, .04932167399624417)
TITLE_X = (.2115319533083012, .08567155405571628)
SUBTITLE_X = (.20893125830175185, .08268440115889478)
CODEC = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"


def _expect(payload, offset, *expected):
    require(same(values(payload, offset, len(expected)), expected),
            f"Inconsistent Detail placement at byte {offset}")


def _offsets(frame, symbol):
    xy = frame.child_xy
    # The first label attach class appears as a declaration for A and an alias for B.
    local = frame.attach + (26 if symbol == "A" else 2)
    return (
        (xy, xy + 2067, xy + 2232),
        (xy + 49, xy + 777),
        (xy + 2168, xy + 2184, xy + 2200, xy + 2216, frame.producer + 209, frame.producer + 225),
        (local + 24, local + 251, xy - 2023, xy - 1991),
        (local, xy - 1967),
        (frame.display_model - 384, frame.display_model),
        (frame.display_model - 347, frame.display_model - 331, frame.display_model - 315, frame.display_model - 299),
        (frame.display_title - 40, frame.display_title + 254),
    )


def _local(paper_x, paper_y, x, y):
    return (paper_x - x) / 4, (paper_y - y) / 4, .0075


def _check_members(members):
    drawing = inspect(members)
    require(len(drawing.children) == 2 and drawing.sheet_range is not None, "Expected two native Detail views")
    definition, display = members[DEFINITION], members[DISPLAY]
    for i, child in enumerate(drawing.children):
        x, y = (value / 1000 for value in child.child_xy_mm)
        delta = x - START[i]
        require(START[i] - 1e-12 <= x <= END[i] + 1e-12,
                f"Source Detail {child.symbol} X is outside the measured range")
        _, _, box, paper, local, centers, draw_box, titles = _offsets(child.frame, child.symbol)
        px = PAPER_X[i] + delta
        for offset in paper:
            _expect(definition, offset, px, PAPER_Y[i], 0.)
        attachment = values(definition, local[0], 3)
        stock = (px, .06919657142857144, 0.)
        require(same(attachment, _local(px, PAPER_Y[i], x, y)) or
                (abs(delta) <= 1e-12 and same(attachment, stock)),
                f"Detail {child.symbol} label lost its attachment")
        _expect(definition, local[1], *attachment)
        for offset in centers:
            _expect(display, offset, x, y)
        for source, cache in zip(box[:4], draw_box, strict=True):
            _expect(display, cache, *values(definition, source, 2))
        for offset, expected in zip(titles, (TITLE_X[i], SUBTITLE_X[i]), strict=True):
            _expect(display, offset, expected + delta)

    a, b = drawing.children
    left, bottom, right, top = (b.outline_mm[0] / 1000, a.outline_mm[1] / 1000,
                               a.outline_mm[2] / 1000, a.outline_mm[3] / 1000)
    expected = ((left + right) / 2, (bottom + top) / 2, 0., right, top, 0., left, bottom, 0.,
                hypot(right - left, top - bottom) / 2)
    for name, offset in zip((DEFINITION, HEADER), drawing.sheet_range, strict=True):
        _expect(members[name], offset, *expected)
    return drawing, drawing.sheet_range


def rewrite(raw, positions_mm, *, codec=None):
    targets = tuple(value / 1000 for value in positions_mm)
    require(len(targets) == 2 and all(isfinite(x) and first - 1e-12 <= x <= last + 1e-12
                                    for x, first, last in zip(targets, START, END, strict=True)),
            "Detail A and B X must be in their independently measured intervals")
    if codec is None:
        codec = run_path(str(CODEC))
    archive = codec["parse_archive"](raw)
    original = {name: entry.expanded for name, entry in archive.streams.items()}
    drawing, aggregate = _check_members(original)
    initial = tuple(child.child_xy_mm[0] / 1000 for child in drawing.children)
    if same(initial, targets):
        return raw

    definition, display, header = (bytearray(original[name]) for name in (DEFINITION, DISPLAY, HEADER))
    for i, (child, old_x, x) in enumerate(zip(drawing.children, initial, targets, strict=True)):
        if same((x,), (old_x,)):
            continue
        delta = x - old_x
        direct, inverse, outline, paper, local, centers, draw_box, titles = _offsets(child.frame, child.symbol)
        for offset in direct:
            pack_into("<d", definition, offset, x)
        for offset in inverse:
            pack_into("<d", definition, offset, -x / 4)
        for offset in (*outline, *paper):
            pack_into("<d", definition, offset, values(original[DEFINITION], offset, 1)[0] + delta)
        px, = values(definition, paper[0], 1)
        y = child.child_xy_mm[1] / 1000
        for offset in local:
            pack_into("<3d", definition, offset, *_local(px, PAPER_Y[i], x, y))
        for offset in centers:
            pack_into("<d", display, offset, x)
        for offset in (*draw_box, *titles):
            pack_into("<d", display, offset, values(original[DISPLAY], offset, 1)[0] + delta)

    a, b = drawing.children
    left = values(definition, b.frame.child_xy + 2168, 1)[0]
    right = values(definition, a.frame.child_xy + 2184, 1)[0]
    bottom, top = a.outline_mm[1] / 1000, a.outline_mm[3] / 1000
    for payload, start in zip((definition, header), aggregate, strict=True):
        for offset, value in ((0, (left + right) / 2), (24, right), (48, left),
                              (72, hypot(right - left, top - bottom) / 2)):
            pack_into("<d", payload, start + offset, value)
    changed = dict(zip((DEFINITION, DISPLAY, HEADER), map(bytes, (definition, display, header)), strict=True))
    updated, _ = _check_members({**original, **changed})
    require(same(tuple(child.child_xy_mm[0] / 1000 for child in updated.children), targets),
            "The encoded Detail views have unexpected placements")
    result = codec["rewrite_archive"](archive, changed, relocate=True)
    output = codec["parse_archive"](result)
    require(archive.streams.keys() == output.streams.keys(), "Detail archive inventory changed")
    for name, entry in output.streams.items():
        before = archive.streams[name]
        require(entry.expanded == changed.get(name, original[name]), f"Detail stream {name} changed unexpectedly")
        if name not in changed:
            require(result[entry.payload:entry.end] == raw[before.payload:before.end],
                    f"Packed Detail stream {name} changed unexpectedly")
    return result
