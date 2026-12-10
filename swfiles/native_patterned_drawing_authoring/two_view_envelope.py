# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the shared header and archive around two native views."""

from copy import deepcopy
from dataclasses import dataclass, replace
from math import hypot, isfinite
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import Element, fromstring, tostring
from xml.sax.saxutils import escape

from .. import native_front_drawing, native_patterned_drawing as drawing, native_patterned_pmi
from .. import native_patterned_two_view_drawing as two_view
from .emit_definition_prefix import (
    DrawingIdentity, _header, _sheet_support, _text, _typed_front, _view_owners, front_header_summary,
)
from .envelope import Book, EVENT_IDS, INDEX, _keywords, _standard_front, author_sheet_index


EXTERNAL_ALIAS_SHIFT = 12
DEFINITION_OWNER_ALIASES = two_view.OWNER_ALIASES
HEADER_MODEL_ALIAS = DEFINITION_OWNER_ALIASES[0]
_TOP_EVENTS = ((18, "Detail Folder3"), (19, None), (20, "Plane4"), (21, "Sketch4"),
               (22, "Plane5"), (23, "Sketch5"))
_EVENTS = EVENT_IDS + tuple(object_id for object_id, _ in _TOP_EVENTS)
_EMPTY_PATH = b"\xff\xfe\xff\0"


def _drawing_path(payload, at):
    if payload.startswith(_EMPTY_PATH, at):
        return "", at + len(_EMPTY_PATH)
    return drawing._wide(payload, at)


@dataclass(frozen=True)
class TopView:
    name: str
    xy_m: tuple[float, float]
    scale: float = 1.0
    projected: bool = False

    def validate(self, book):
        replace(book, view=self.name, view_scale=self.scale).validate()
        drawing.require(type(self.projected) is bool and self.name.casefold() != book.view.casefold()
                        and len(self.xy_m) == 2 and all(isfinite(value) for value in self.xy_m)
                        and 0 < self.xy_m[0] < .297 and 0 < self.xy_m[1] < .210,
                        "Expected a differently named Top view inside the A4 sheet")


def _sheet_summary(book, top, outer_m, depth_m, view_xy_m):
    margin = .0042
    top_width, top_height = outer_m * top.scale + margin, depth_m * top.scale / 2 + margin
    if top.projected:
        from ..native_patterned_two_view_save import _summary

        return _summary(view_xy_m, top.xy_m, outer_m * book.view_scale + margin,
                        top_width, top_height, aligned=True)

    front = front_header_summary(view_xy_m, outer_m * book.view_scale)
    tx, ty = top.xy_m
    delta_x, delta_y = tx - front[0], ty - front[1]
    distance = hypot(delta_x, delta_y)
    front_radius, top_radius = front[-1], hypot(top_width, top_height)
    if front_radius >= distance + top_radius:
        cx, cy, radius = front[0], front[1], front_radius
    elif top_radius >= distance + front_radius:
        cx, cy, radius = tx, ty, top_radius
    else:
        radius = (distance + front_radius + top_radius) / 2
        weight = (radius - front_radius) / distance
        cx, cy = front[0] + delta_x * weight, front[1] + delta_y * weight
    return (cx, cy, 0., max(front[3], tx + top_width), max(front[4], ty + top_height), 0.,
            min(front[6], tx - top_width), min(front[7], ty - top_height), 0., radius)


def _emit_header(front, fixed, book, identity, top, outer_m, depth_m, view_xy_m,
                 *, model_path, drawing_path, top_created, front_support_created):
    wide = front["WIDE"]
    header = bytearray(_header(fixed, wide, book, identity, model_path=model_path, drawing_path=drawing_path,
                               outer_m=outer_m*book.view_scale, view_xy_m=view_xy_m))
    journal = drawing.unique(header, drawing.declaration("suObList")) + len(drawing.declaration("suObList"))
    pack_into("<H", header, journal, len(_EVENTS))
    external = drawing.unique(header, drawing.declaration("moExtObjectList_c"))
    stamp = drawing.unique(header, drawing.declaration("moStamp_c")) + len(drawing.declaration("moStamp_c"))
    created = stamp + 10
    for object_id in EVENT_IDS:
        _, event_end = drawing._wide(header, created)
        _, title_end = drawing._wide(header, event_end + 4)
        if object_id in (14, 15):
            pack_into("<I", header, created - 4, front_support_created)
        created = title_end + 16
    extra = b"".join(pack("<4H2I", 0x800a, 1, 0x800c, 0, 1, top_created) + wide("Created")
                     + pack("<I", object_id) + wide(top.name if name is None else name)
                     for object_id, name in _TOP_EVENTS)
    pack_into("<I", header, external - 4, 24)
    header[external - 8:external - 8] = extra

    _, _, model_end = drawing.external_model_slot(header, 53, pack("<H", 0x802e))
    _, title_end = drawing._wide(header, model_end + 2)
    _, drawing_end = _drawing_path(header, title_end + 65)
    surface, path = DEFINITION_OWNER_ALIASES
    for at, alias in ((model_end, path), (title_end + 61, surface), (title_end + 63, path), (drawing_end, path)):
        pack_into("<H", header, at, alias)
    # The shared external part has two independent view instances.
    pack_into("<I", header, title_end + 25, 2)
    pack_into("<10d", header, len(header) - 168, *_sheet_summary(book, top, outer_m, depth_m, view_xy_m))
    return header


def _emit_prefix(front, book, top, identity, outer_m, depth_m, view_xy_m, *,
                 model_path, drawing_path, top_created, front_support_created):
    book.validate()
    top.validate(book)
    for label in (identity.title, identity.initial_title or identity.title, *identity.authors):
        _text(label)
    drawing.require(len(identity.authors) == 2 and all(0 < stamp < 0xffffffff
                    for stamp in (identity.created, identity.view_created, identity.model_created, identity.model_saved,
                                  identity.drawing_saved, front_support_created, top_created)),
                    "Expected two drawing authors and native creation and modification stamps")
    drawing.require(isfinite(outer_m) and isfinite(depth_m) and outer_m > 0 and depth_m > 0
                    and len(view_xy_m) == 2 and all(isfinite(value) for value in view_xy_m),
                    "Expected finite Front placement and a positive linked part envelope")
    for xy, half_width, half_height in ((view_xy_m, outer_m*book.view_scale, outer_m*book.view_scale),
                                       (top.xy_m, outer_m*top.scale, depth_m*top.scale/2)):
        x, y = xy
        drawing.require(0 < x-half_width < x+half_width < .297 and 0 < y-half_height < y+half_height < .210,
                        "Both native view outlines must fit the A4 sheet")

    fixed, wide = _typed_front(front), front["WIDE"]
    header = _emit_header(front, fixed, book, identity, top, outer_m, depth_m, view_xy_m, model_path=model_path,
                          drawing_path=drawing_path, top_created=top_created, front_support_created=front_support_created)
    support = bytearray(_sheet_support(fixed, wide, book, identity))
    units = drawing.unique(support, drawing.declaration("moUnitsTable_c"))
    sheet = drawing.unique(support, drawing.declaration("moDrSheet"))
    plane = drawing.unique(support, drawing.declaration("moRefPlane_c"))
    component = drawing.unique(support, drawing.declaration("moCompRefPlane_c"))
    for at, alias in (
        (units + 111, 0x8045), (sheet + 15, 0x8041), (plane + 18, 0x8041), (plane + 530, 0x8041),
        (component + 22, 0x8068), (component + 115, 0x82),
        *((units + at, 0x8041) for at in (1763, 1957, 2146, 2352, 2580, 2780)),
    ):
        pack_into("<H", support, at, alias)
    pack_into("<H", support, plane - 2, 5)
    owners = bytearray(_view_owners(fixed, wide, book))
    absolute_view = drawing.unique(owners, drawing.declaration("moAbsoluteView"))
    _, view_end = drawing._wide(owners, absolute_view + 24)
    for at, alias in ((22, 0x8041), (absolute_view + 22, 0x8041),
                      (view_end + 28, 0x8090), (view_end + 30, 0x8041)):
        pack_into("<H", owners, at, alias)
    return bytes(header + support + owners)


def emit_two_view_prefix(front, book, *, top, outer_m, depth_m, view_xy_m, identity=None):
    """Emit the shared prefix up to the Front's diameter declaration."""
    identity = identity or DrawingIdentity(PureWindowsPath(book.drawing_leaf).stem)
    identity = replace(identity, model_saved_flag=8, saved_sheet_value=.34, plane_support_word=0x74)
    return _emit_prefix(front, book, top, identity, outer_m, depth_m, view_xy_m,
                        model_path=book.model_leaf, drawing_path="", top_created=identity.view_created + 1,
                        front_support_created=identity.view_created)


def header_from_two_view_definition(definition, book, top):
    """Detach Header2 from the generated Definition and translate its owner aliases."""
    embedded_at = 53
    path_alias = DEFINITION_OWNER_ALIASES[1]
    owner, _, path_end = drawing.external_model_slot(definition, embedded_at, pack("<H", path_alias))
    drawing.require(owner == PureWindowsPath(book.model_leaf), "Expected the generated relative model leaf")
    aliases = []

    def record(at, token):
        drawing.require(unpack_from("<H", definition, at)[0] == token, "Unexpected generated Header2 alias")
        aliases.append((at, token))

    declaration = drawing.declaration
    journal_class = declaration("suObList")
    journal_at = drawing.unique(definition, journal_class)
    author_array = b"su_CStringArray\x02\x00"
    author = drawing.unique(definition[:journal_at], author_array) + len(author_array)
    _, first_author_end = drawing._wide(definition, author)
    _, author_end = drawing._wide(definition, first_author_end)
    record(author_end, 0x8005)
    journal = journal_at + len(journal_class)
    drawing.require(unpack_from("<H", definition, journal)[0] == len(_EVENTS), "Unexpected two-view journal size")
    stamp = drawing.unique(definition, declaration("moStamp_c")) + len(declaration("moStamp_c"))
    creation_id, = unpack_from("<I", definition, stamp + 6)
    created = stamp + 10
    for object_id in _EVENTS:
        event, event_end = drawing._wide(definition, created)
        title, title_end = drawing._wide(definition, event_end + 4)
        expected = {4: book.sheet, 11: book.view, 19: top.name}.get(object_id)
        drawing.require(event == "Created" and unpack_from("<I", definition, event_end)[0] == object_id
                        and (expected is None or title == expected),
                        "Generated two-view journal does not match its typed owner")
        if object_id != _EVENTS[-1]:
            record(title_end, 0x800a)
            record(title_end + 4, 0x800c)
            created = title_end + 16
    drawing.require(unpack_from("<I", definition, title_end + 4)[0] == 24,
                    "Unexpected final two-view journal object ID")
    record(path_end, path_alias)
    _, owner_end = drawing._wide(definition, path_end + 2)
    drawing.require(unpack_from("<I", definition, owner_end + 25)[0] == 2, "Expected two model occurrences")
    record(owner_end + 61, DEFINITION_OWNER_ALIASES[0])
    record(owner_end + 63, path_alias)
    drawing_path, drawing_path_end = _drawing_path(definition, owner_end + 65)
    drawing.require(not drawing_path or PureWindowsPath(drawing_path).name == book.drawing_leaf,
                    "The embedded drawing path differs from the output leaf")
    record(drawing_path_end, path_alias)
    _, drawing_title_end = drawing._wide(definition, drawing_path_end + 2)
    last = drawing_title_end + 99
    record(last, 0x8008)
    end = last + 176
    node = declaration("moNodeName_c")
    drawing.require(definition.startswith(bytes(8) + node, end), "Missing embedded two-view header boundary")
    title, _ = drawing._wide(definition, end + 8 + len(node))
    drawing.require(title and creation_id and len(aliases) == 46, "Incomplete generated two-view header")
    detached = bytearray(definition[embedded_at:end])
    for at, token in aliases:
        pack_into("<H", detached, at - embedded_at, token - 2)
    return bytes(detached), title, creation_id


def _two_view_index(book, top):
    shared = f"@Default@0@{book.model_leaf}@"
    front_index = f"1:@{shared}{book.view}@{book.sheet}"
    both = f"2:@{shared}{book.view}@{book.sheet}{shared}{top.name}@{book.sheet}"
    index = author_sheet_index(book)
    old, new = (escape(value).encode("utf-8") for value in (front_index, both))
    at = drawing.unique(index, old)
    return index[:at] + new + index[at + len(old):]


def _two_view_keywords(front, title, stamp, book, top):
    root = fromstring(_keywords(front, title, stamp, book)[1:])
    sheet, = root.findall("Sheet")
    for owner in (root, sheet):
        view, = owner.findall("View")
        top_view = deepcopy(view)
        top_view.set("Name", top.name)
        owner.insert(list(owner).index(view), top_view)
    extra = {
        "Feature": [(18, "Detail Folder3", "Detail Folder"), (20, "Plane4", "Plane"), (22, "Plane5", "Plane")],
        "Reference": [(17, PureWindowsPath(book.model_leaf).stem + "-2",
                       PureWindowsPath(book.model_leaf).stem + "-")],
        "Sketch": [(21, "Sketch4", "Sketch"), (23, "Sketch5", "Sketch")],
    }
    for tag, items in extra.items():
        group = root.findall(tag)
        at = list(root).index(group[0])
        for child in group:
            root.remove(child)
        group += [Element(tag, {"id": str(object_id), "Name": name, "Type": kind})
                  for object_id, name, kind in items]
        root[at:at] = sorted(group, key=lambda child: child.get("id"))
    return b"\x86" + tostring(root, encoding="utf-8", xml_declaration=True) + b"\r\n"


def two_view_streams(definition, *, drawing_leaf, model_leaf, sheet, view, radius_m, top, identity=None):
    """Build the source-free archive streams from the assembled typed Definition."""
    book = Book(drawing_leaf, model_leaf, sheet, view)
    book.validate()
    top.validate(book)
    header, title, stamp = header_from_two_view_definition(definition, book, top)
    front = native_front_drawing._writer()
    streams = _standard_front(front, book)
    streams.update({drawing.DEFINITION: definition, "Header2": header,
                    drawing.KEYWORDS: _two_view_keywords(front, title, stamp, book, top),
                    INDEX: _two_view_index(book, top),
                    drawing.PMI: native_patterned_pmi.drawing_database(identity or drawing_leaf, radius_m)})
    data = two_view.read(streams)
    if top.projected:
        from .. import native_patterned_projected_drawing as projected
        from .patterned_projected_top import compile_definition

        streams[drawing.DEFINITION] = compile_definition(definition, data)
        compiled = projected.read(streams)
        drawing.require(compiled.front == data.front, "The projected view changed its Front and bore attachment")
        data = compiled
    drawing.require((data.front.sheet, data.front.view, data.front.model_leaf, data.top.name) == (sheet, view, model_leaf, top.name)
                    and drawing.near(data.front.radius_m, radius_m) and drawing.near(data.top.scale, top.scale)
                    and drawing.close_points(data.top.xy_mm, tuple(value*1000 for value in top.xy_m), tol=1e-9),
                    "The authored two-view envelope disagrees with the drawing parameters")
    return streams


def build_two_view_envelope(definition, **parameters):
    front = native_front_drawing._writer()
    return front["EMPTY"]["NATIVE"]["build"](two_view_streams(definition, **parameters))
