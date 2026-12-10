# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update both native projections when the driving cylinder changes."""

from math import hypot, isclose
from struct import pack, pack_into, unpack_from

from . import native_drawing_sheet_model_geometry as model
from . import native_drawing_sheet_positions as paper

CACHES = {"Contents/VBLists", "Images/Sheet_0", "Images/Sheet_1", "Preview", "PreviewPNG"}


def _bounds(view, radius):
    x, y, span = view.x_m, view.y_m, radius * view.scale
    return x - span, y - span, x + span, y + span


def _outline(view, radius):
    left, low, right, high = _bounds(view, radius)
    margin = paper.OUTLINE_MARGIN
    return left - margin, low - margin, right + margin, high + margin


def _projection_fields(layout, radius):
    for view in layout.views:
        outer, inner = _outline(view, radius), _bounds(view, radius)
        for stream, address, coordinates in (
            (paper.DEFINITION, view.orientation - 656, outer),
            (paper.DEFINITION, view.orientation - 624, inner),
            (paper.DEFINITION, view.orientation - 74, inner),
            (paper.DISPLAY, view.display_start + 562, outer),
            (paper.DISPLAY, view.display_start + 594, inner),
        ):
            for index, value in enumerate(coordinates):
                yield stream, address + 8 * index, value

        x, y = view.x_m, view.y_m
        end = view.scale * (radius + .0025)
        for offset, value in ((302, y + end), (351, x - end), (416, y - end), (465, x + end)):
            yield paper.DISPLAY, view.display_start + offset, value

    selected = layout.views[layout.active]
    left, low, right, high = _outline(selected, radius)
    span = radius * selected.scale + paper.OUTLINE_MARGIN
    for stream, anchor in ((paper.HEADER, 2523), (paper.DEFINITION, 2576)):
        for offset, value in zip((24, 32, 48, 56, 72), (right, high, left, low, hypot(span, span)), strict=True):
            yield stream, anchor + layout.header_growth + offset, value


def _paper_plan(streams, layout, old, new):
    edits = []
    for (stream, offset, previous), (_, _, updated) in zip(
        _projection_fields(layout, old[0]), _projection_fields(layout, new[0]), strict=True
    ):
        paper.check(streams[stream], offset, previous)
        if previous != updated:
            edits.append(model.Field(stream, offset, "projected cylinder", streams[stream][offset:offset + 8],
                                     pack("<d", updated)))

    definition = streams[paper.DEFINITION]
    for sheet_index, view in enumerate(layout.views):
        x, y, z = unpack_from("<3d", definition, view.label_slots[0] - 24)
        model.require(model.near(hypot(x, y), old[0]) and model.near(z, old[1]),
                      "A projected rim attachment disagrees with the source cylinder")
        before = (view.x_m + view.scale * x, view.y_m + view.scale * y, view.scale * (z - .0075))
        after = (view.x_m + view.scale * (x / old[0] * new[0]),
                 view.y_m + view.scale * (y / old[0] * new[0]), view.scale * (new[1] - .0075))
        for anchor in view.label_slots:
            paper.check(definition, anchor, *before)
            for index, (previous, updated) in enumerate(zip(before, after, strict=True)):
                if previous != updated:
                    offset = anchor + 8 * index
                    edits.append(model.Field(paper.DEFINITION, offset, "projected rim attachment",
                                             definition[offset:offset + 8], pack("<d", updated)))
        local_fields = [
            (offset, polarity * (old[0] + .0025), polarity * (new[0] + .0025))
            for offset, polarity in zip((-2021, -1879, -1745, -1603), (1, -1, -1, 1), strict=True)
        ]
        for offset in ((-4658, -4060) if sheet_index == 0 else (-4609, -4035)):
            local_fields.append((offset, old[1] - .0075, new[1] - .0075))
        for relative, previous, updated in local_fields:
            offset = view.orientation + relative
            paper.check(definition, offset, previous)
            if previous != updated:
                edits.append(model.Field(paper.DEFINITION, offset, "local projection support",
                                         definition[offset:offset + 8], pack("<d", updated)))
    return tuple(edits)


def _omit_previews(archive, parse, *, names=CACHES):
    """Discard the measured vertex cache and raster previews after a geometry edit."""
    omitted = names & archive.streams.keys()
    if not omitted:
        return archive.data
    source = archive.data
    result = bytearray(source)
    directory = bytearray()
    count = len(archive.streams)
    model.require(unpack_from("<HH", source, archive.footer + 8) == (count, count),
                  "Unmeasured drawing cache footer")
    retained = {}
    for name, entry in archive.streams.items():
        name_size, extra, comment = unpack_from("<HHH", source, entry.central + 28)
        end = entry.central + 46 + name_size + extra + comment
        record = source[entry.central:end]
        if name in omitted:
            model.require(not extra and not comment and
                          source[entry.local + 30:entry.payload] == record[46:],
                          "Unmeasured drawing cache member")
            result[entry.local:entry.end] = bytes(entry.end - entry.local)
        else:
            retained[name] = record
            directory.extend(record)
    result[archive.central:archive.central_entries_end] = directory.ljust(
        archive.central_entries_end - archive.central, b"\0")
    count -= len(omitted)
    pack_into("<HH", result, archive.footer + 8, count, count)
    result = bytes(result)

    checked = parse(result)
    model.require(tuple(checked.streams) == tuple(retained), "Drawing cache removal changed the native roster")
    for name, entry in checked.streams.items():
        old = archive.streams[name]
        record = retained[name]
        model.require(entry.local == old.local and
                      result[entry.local:entry.end] == source[old.local:old.end] and
                      result[entry.central:entry.central + len(record)] == record,
                      f"Drawing cache removal changed {name}")
    return result


def rewrite(payload, original_mm, updated_mm):
    codec = paper.archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    current = model.inspect(streams)
    old = current.radius_mm / 1000, current.depth_mm / 1000
    new = tuple(value / 1000 for value in updated_mm)
    model.require(all(isclose(a, b, rel_tol=0, abs_tol=1e-8)
                      for a, b in zip((current.radius_mm, current.depth_mm), original_mm, strict=True)),
                  "The native drawing's projected geometry disagrees with its adjacent model")
    layout = paper.inspect(streams, old[0])
    fields = (*model.plan(streams, *updated_mm), *_paper_plan(streams, layout, old, new))
    replacements = model.apply(streams, fields)
    edited = codec["rewrite_archive"](archive, replacements, relocate=True)
    checked = parse(edited)
    readback = {name: entry.expanded for name, entry in checked.streams.items()}
    model.require(readback == streams | replacements, "The native drawing rewrite changed an unrelated member")
    geometry = model.inspect(readback)
    model.require(model.near(geometry.radius_mm / 1000, new[0]) and
                  model.near(geometry.depth_mm / 1000, new[1]), "The edited native cylinder bounds did not reopen")
    paper.inspect(readback, new[0])
    return _omit_previews(checked, parse)
