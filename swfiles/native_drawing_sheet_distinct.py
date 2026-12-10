# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save qualified two-sheet drawings with a separate part for each view."""

from pathlib import PureWindowsPath

from . import native_drawing_sheet_model_geometry as model
from . import native_drawing_sheet_positions as paper
from . import native_drawing_sheet_references as references
from . import native_drawing_sheet_view_fields as fields
from .native_drawing_sheet_model_edit import _omit_previews
from .native_drawing_sheets import note_length_changes, read_sheets

# Source-relative positions for the measured two-model Front classes. The
# enclosing view and model ownership are verified independently.
OFFSETS = (
    ((-5659, -4557, -4525), (-5683, -4650, -4501), (-4746, -4722, -4052), (-4658, -4060)),
    ((-5277, -4508, -4476), (-5301, -4601, -4452), (-4697, -4673, -4027), (-4609, -4035)),
)


def _inspection_mark_growth(definition, row, front):
    offset = row["config_at"] + 759
    model.require(definition[offset - 8:offset] == b"\xe4\x80\0\0\xe6\x80\x42\x80",
                  "The native Inspection mark has an unfamiliar model reference")
    tag = definition[offset:offset + 2]
    next_field = offset + 2
    if tag == b"\x44\x80":
        stored, next_field = references.wide_at(definition, next_field)
        path = PureWindowsPath(stored)
        model.require(path.is_absolute() and path.name.casefold() == row["leaf"].casefold(),
                      "The mark's historical model path conflicts with its owner")
    else:
        model.require(tag == b"\x48\x00", "Unknown native Inspection mark path record")
    growth = next_field - offset - 2
    model.require(definition[next_field:next_field + 5] == b"\x49\0\x02\0\0" and
                  front - row["config_at"] == 5798 + growth,
                  "The Inspection mark reference did not end at the verified native view fields")
    return growth


def _bindings(streams, owners, layout, sources):
    definition = streams[paper.DEFINITION]
    display = streams[paper.DISPLAY]
    buckets = [offset + len(paper.DISPLAY_TAG) for offset in paper.positions(display, paper.DISPLAY_TAG)]
    model.require(len(buckets) == len(owners) == len(layout.sheets) == 2
                  and len(display) == 7095 + 6 * sum(note_length_changes(layout)),
                  "Expected the measured pair of Front view display records")
    geometry = {}
    drawings = []
    for index, (sheet, row, bucket, relatives) in enumerate(zip(layout.sheets, owners, buckets, OFFSETS, strict=True)):
        view, = sheet.views
        leaf = row["leaf"].casefold()
        model.require(row["sheet"] == sheet.name and row["view"] == view.name and
                      row["leaf"].casefold() == view.model.casefold() and leaf in sources and leaf not in geometry,
                      "The Front view is not bound to its qualified part")
        radius, depth = sources[leaf]
        front = row["front_at"] + 4
        copies, rim_points, rims, symbols = (tuple(front + offset for offset in family) for family in relatives)
        if index == 1:
            growth = _inspection_mark_growth(definition, row, front)
            copies = copies[0] - growth, *copies[1:]
            rim_points = rim_points[0] - growth, *rim_points[1:]
        else:
            model.require(front - row["config_at"] == 6274, "Unexpected first model Front record range")
        local = model.View(view.name, row["view_id"], front, row["config_at"] - 90,
                           front - 410, bucket + 660, rim_points, rims)
        model.require(copies[0] - 24 == rim_points[0],
                      "The model and projected attachments are not paired")
        model.validate_view(streams, local, radius, depth)
        geometry[leaf] = local
        x, y = (value / 1000 for value in view.center)
        z, = model.doubles(definition, copies[0] + 16, 1)
        origin = depth - z / view.scale
        model.require(0 <= origin <= depth, "Unexpected native Front model origin")
        owned = paper.View(sheet.name, sheet.object_id, view.name, row["view_id"], x, y, view.scale,
                           radius, front, 0., 0., copies, bucket, ())
        arms = tuple((front + relative, sign) for relative, sign in
                     zip((-2021, -1879, -1745, -1603), (1, -1, -1, 1), strict=True))
        drawings.append(fields.Binding(owned, leaf, radius, depth, rim_points[0], copies, origin, arms, symbols))
    return tuple(drawings), geometry


def rewrite(payload, layout, positions, parts):
    sources = {leaf: tuple(value / 1000 for value in linked.original) for leaf, linked in parts.items()}
    changed = {leaf: tuple(value / 1000 for value in linked.updated)
               for leaf, linked in parts.items() if linked.changed}
    model.require(len(sources) == 2 and
                  all(.009 <= radius <= .0125 and .012 <= depth <= .018 for radius, depth in changed.values()),
                  "This native layout supports two cylinders with R9–12.5 mm and pads of 12–18 mm")
    codec = paper.archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: record.expanded for name, record in archive.streams.items()}
    owners = references.qualify(streams)["views"]
    bindings, geometry = _bindings(streams, owners, layout, sources)
    active = next(binding for binding in bindings if binding.view.page == layout.active_sheet)
    placements = {binding.view.view_id: tuple(value / 1000 for value in positions[binding.view.page])
                  for binding in bindings if binding.view.page in positions}
    model.require(all(.040 <= x <= .257 and .035 <= y <= .175 for x, y in placements.values()),
                  "Place the view center inside the supported A4 range")
    targets = {key: fields.ModelEdit(radius, depth, radius) for key, (radius, depth) in changed.items()}
    plan = fields.plan(streams, bindings, active.view.view_id, fields.locate_fit(streams, active),
                       targets=targets, placements=placements)
    for leaf, shape in changed.items():
        plan += model.plan_view(streams, geometry[leaf], sources[leaf], shape)
    replacements = model.apply(streams, plan)
    raw = codec["rewrite_archive"](archive, replacements, relocate=True)
    if changed:
        raw = _omit_previews(parse(raw), parse)
    reopened = {name: record.expanded for name, record in parse(raw).streams.items()}
    result_layout = read_sheets(reopened)
    result, _ = _bindings(reopened, references.qualify(reopened)["views"], result_layout, sources | changed)
    selected = next(binding for binding in result if binding.view.page == layout.active_sheet)
    model.require(not fields.plan(reopened, result, selected.view.view_id, fields.locate_fit(reopened, selected)),
                  "The native two-model edit did not preserve its verified view records")
    for binding in result:
        view = binding.view
        x, y = placements.get(view.view_id, next((row.view.x_m, row.view.y_m)
                                                 for row in bindings if row.view.view_id == view.view_id))
        model.require(model.near(x, view.x_m) and model.near(y, view.y_m),
                      "The native view coordinates did not reopen")
    return raw
