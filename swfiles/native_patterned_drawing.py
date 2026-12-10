# SPDX-License-Identifier: LGPL-2.1-or-later
"""Open the measured Front diameter attached to a retained pattern bore."""

from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from math import asin, hypot, isclose, isfinite, pi
from pathlib import Path, PureWindowsPath
from struct import pack, unpack_from
from time import monotonic

from .native_drawing_copy_refs import _CLASSES, _path, _wide, _write_wide
from .native_drawing_radius_records import radius_annotation_slot
from .sldtree.archive import read_classes
from .sldtree.container import read_streams
from .sldtree.keywords import _parse_xml


DEFINITION = "Contents/Definition"
KEYWORDS = "swXmlContents/KeyWords"
PMI = "Contents/PMISemanticDataDB"
VERTICES = "Contents/VBLists"
MARKER = "FreeWorksNativePatternedDrawing"
SOURCE_HASH = "FreeWorksNativePatternedDrawingSourceHash"
MODEL_HASH = "FreeWorksNativePatternedDrawingModelHash"
TOP_MARKER = "FreeWorksNativePatternedTopView"
PROJECTED_TOP_MARKER = "FreeWorksNativePatternedProjectedTopView"


@dataclass(frozen=True)
class PatternedDiameter:
    sheet: str
    view: str
    model_leaf: str
    sheet_scale: float
    view_scale: float
    view_xy_mm: tuple[float, float]
    label_xy_mm: tuple[float, float]
    center_m: tuple[float, float, float | None]
    radius_m: float
    pattern_stamp: int
    cut_stamp: int
    cap_stamp: int
    occurrence: int | None = None
    mirror_stamp: int | None = None
    grid_cell: tuple[int, int] | None = None
    projection_center_m: tuple[float, float, float] | None = None


@dataclass(frozen=True)
class EdgeAttachment:
    edge: int
    footer: int
    owner: tuple[PureWindowsPath, int, int] | None
    occurrence: int
    pattern_stamp: int
    cut_stamp: int
    cap_stamp: int
    mirror_stamp: int | None = None


def require(value, reason):
    if not value:
        raise ValueError(reason)


def near(left, right, tol=2e-13):
    return isclose(left, right, rel_tol=0., abs_tol=tol)


def close_points(left, right, tol=2e-13):
    return all(near(a, b, tol) for a, b in zip(left, right, strict=True))


def _check_view_scale(scale):
    require(isfinite(scale) and scale > 0. and isfinite(1. / scale),
            "Expected a positive finite Front view scale with a representable inverse")


def view_scale_ratio(scale):
    """Choose the native ratio operands without rounding the requested scale."""
    _check_view_scale(scale)
    ratio = Fraction(scale).limit_denominator()
    if float(ratio) == scale:
        return float(ratio.numerator), float(ratio.denominator)
    return scale, 1.


def read_view_scale_ratio(record, offset, scale):
    """Read the stored numerator and denominator independently of the sheet ratio."""
    _check_view_scale(scale)
    numerator, denominator = unpack_from("<2d", record, offset)
    require(isfinite(numerator) and isfinite(denominator) and numerator > 0. and denominator > 0.
            and isclose(numerator / denominator, scale, rel_tol=1e-15, abs_tol=0.),
            "The native Front view ratio does not match its scale")
    return numerator, denominator


def declaration(name):
    return pack("<3H", 0xffff, 1, len(name)) + name.encode("ascii")


def unique(data, marker):
    require(data.count(marker) == 1, f"Expected one native drawing record {marker!r}")
    return data.index(marker)


def matches(streams):
    definition = streams.get(DEFINITION, b"")
    return all(declaration(name) in definition for name in
               ("moDisplayRadialDim_c", "moRefDim1E_c", "moLPatternSurfIdRep_c"))


def external_model_slot(data, base, alias):
    nodes = tuple((pos, name) for pos, name in read_classes(data) if pos >= base)[:len(_CLASSES)]
    require(tuple(name for _, name in nodes) == _CLASSES and nodes[0][0] == base,
            "Unexpected external patterned drawing model record")
    end = nodes[4][0] + len(declaration(_CLASSES[4]))
    require(data[end:nodes[5][0]] == b"\x01\x00" and
            nodes[5][0] + len(declaration(_CLASSES[5])) == nodes[6][0],
            "Expected one external part in the drawing header")
    start = nodes[6][0] + len(declaration(_CLASSES[6]))
    raw, end = _wide(data, start)
    model = _path(raw, ".sldprt", permit_leaf=True)
    title, _ = _wide(data, end + 2)
    require(data[end:end + 2] == alias and title == model.stem, "Drawing model path and title disagree")
    return model, start, end


def external_model(data, base, alias):
    return external_model_slot(data, base, alias)[0]


def edge_owner_slot(definition, pattern, cut, model_leaf=None, *, owner_aliases=(0x802C, 0x802E)):
    """Read the optional native resave's edge-owner path and its exact frame."""
    fr = pattern + len(declaration("moLPatternSurfIdRep_c")) + 2
    tag = declaration("moFR_c")
    surface_alias, path_alias = (pack("<H", value) for value in owner_aliases)
    require(definition.startswith(tag + surface_alias, fr), "Missing patterned surface producer")
    start = fr + len(tag) + 2
    extra = cut - pattern - 126
    if extra == 0:
        owner, producer, version, flags = unpack_from("<3HB", definition, start)
        inline = {47, 59} if owner_aliases == (0x8038, 0x803A) else {47}
        require(owner in inline and producer == owner + 1 and (version, flags) == (2, 0),
                "Unexpected inline patterned surface owner")
        return None
    require(extra > 0 and definition.startswith(path_alias, start), "Invalid repeated patterned surface owner")
    start += 2
    raw, end = _wide(definition, start)
    owner = _path(raw, ".sldprt", permit_leaf=True)
    require(end - start == extra and (model_leaf is None or owner.name.casefold() == model_leaf.casefold()),
            "The native bore attachment references a different linked owner")
    return owner, start, end


def _inline_or_counted_owner(definition, fr, model_leaf, *, trailer=bytes(16)):
    """Read the common FR reference and return the first producer word after it."""
    tag = declaration("moFR_c")
    require(definition.startswith(tag + pack("<H", 0x802C), fr), "Missing native surface producer reference")
    start = fr + len(tag) + 2
    alias, = unpack_from("<H", definition, start)
    end = start + 2
    owner = None
    if alias != 47:
        require(alias == 0x802E, "Unexpected native surface producer owner")
        path, end = _wide(definition, start + 2)
        model = _path(path, ".sldprt", permit_leaf=True)
        require(model_leaf is None or model.name.casefold() == model_leaf.casefold(),
                "The native bore attachment references a different linked owner")
        owner = (model, start + 2, end)
    producer, version, flags, stamp = unpack_from("<HHBI", definition, end)
    default = b"\xff\xfe\xff\x07" + "Default".encode("utf-16-le")
    tail = b"\xff\xfe\xff\0" * 3 + pack("<BI", 0, 8) + bytes(13) + default + trailer
    require((producer, version, flags) == (48, 2, 0) and stamp > 0 and definition.startswith(tail, end + 9),
            "Unmeasured native surface producer reference")
    return owner, end + 9 + len(tail)


def _center_mark_pattern(definition, footer, cut_stamp):
    """Recover the first-copy producer when RD1 itself selects another bore role."""
    mark = unique(definition, declaration("moDisplayCmarkNode_c"))
    frame = mark + 576
    tag = declaration("moLPatternSurfIdRep_c")
    require(footer < mark and definition.startswith(tag, frame), "The bore's first-copy center mark is missing")
    root = frame + len(tag)
    _zero, surface, subkind, pattern, stamp = unpack_from("<3H2I", definition, root)
    _alias, _zero_cut, cut_surface, cut_subkind, cut, producer_stamp = unpack_from("<4H2I", definition, root + 14)
    require((_zero, surface, subkind, pattern, _zero_cut, cut_surface, cut_subkind, cut, producer_stamp) ==
            (0, 0x80A8, 0xAA, 47, 0, 0x80A8, 0xAA, 40, cut_stamp) and stamp > 0,
            "The center mark references a different pattern or seed cut")
    return stamp


def _seed_attachment(definition, edge, start, footer, model_leaf):
    cut_tag = declaration("moFromSktEnt3IntSurfIdRep_c")
    owner, cut = _inline_or_counted_owner(definition, start + len(cut_tag) + 2, model_leaf)
    cut_id, cut_stamp, sense, entity, remainder = unpack_from("<3IiI", definition, cut)
    cap_tag = declaration("moEndFaceSurfIdRep_c")
    cap = footer + len(cap_tag)
    prefix, surface, kind, cap_id, cap_stamp, side, cap_reserved = unpack_from("<3H4I", definition, cap)
    require(definition[start + len(cut_tag):start + len(cut_tag) + 2] == b"\0\0"
            and cut + 20 == footer and definition.startswith(cap_tag, footer)
            and (cut_id, sense, entity, remainder) == (40, 1, -1, 0) and cut_stamp > 0
            and (prefix, surface, kind, cap_id, side, cap_reserved) == (0, 0x80A8, 0xAA, 32, 1, 0)
            and cap_stamp > 0, "Invalid seed wall or upper cap producer")
    cap_record = definition[cap:cap + 22]
    aliases = (0x80AB, 0x80AC) if owner else (0x80AB,)
    require(any(definition.startswith((pack("<H", alias) + cap_record) * 2, cap + 22) for alias in aliases),
            "Invalid repeated upper cap in the seed attachment")
    return EdgeAttachment(edge, footer, owner, 0, _center_mark_pattern(definition, footer, cut_stamp), cut_stamp, cap_stamp)


def _mirror_attachment(definition, edge, start, footer, model_leaf):
    cap_tag = declaration("moEndFaceSurfIdRep_c")
    owner, cap = _inline_or_counted_owner(definition, start + len(cap_tag) + 2, model_leaf)
    mirror_tag = declaration("moMirPatternSurfIdRep_c")
    cut_tag = declaration("moFromSktEnt3IntSurfIdRep_c")
    mirror = cap + 16 + len(mirror_tag)
    cut = mirror + 14 + len(cut_tag)
    cap_id, cap_stamp, side, cap_reserved = unpack_from("<4I", definition, cap)
    require(definition[start + len(cap_tag):start + len(cap_tag) + 2] == b"\0\0"
            and definition.startswith(mirror_tag, cap + 16) and definition.startswith(cut_tag, mirror + 14)
            and (cap_id, side, cap_reserved) == (32, 1, 0) and cap_stamp > 0,
            "Missing reflected wall and upper cap producers")
    zero, surface, kind, mirror_id, mirror_stamp = unpack_from("<3H2I", definition, mirror)
    cut_prefix, cut_surface, cut_kind, cut_id, cut_stamp, sense, entity, remainder = unpack_from("<3H3IiI", definition, cut)
    require((zero, surface, kind, mirror_id) == (0, 0x80A8, 0xAA, 48) and mirror_stamp > 0
            and (cut_prefix, cut_surface, cut_kind, cut_id, sense, entity, remainder) == (0, 0x80A8, 0xAA, 40, 1, -1, 0)
            and cut_stamp > 0 and cut + 26 == footer + 8, "Invalid reflected wall or cut producer")
    mirror_record = definition[mirror:mirror + 14]
    cut_record = definition[cut:cut + 26]
    alias_shifts = (0, 1) if owner else (0,)
    require(any(definition.startswith((pack("<H", 0x80AB + shift) + mirror_record +
            pack("<H", 0x80AE + shift) + cut_record) * 2, cut + 26) for shift in alias_shifts),
            "Invalid repeated mirror and seed producers")
    return EdgeAttachment(edge, footer, owner, -1, _center_mark_pattern(definition, footer, cut_stamp),
                          cut_stamp, cap_stamp, mirror_stamp)


def edge_attachment(definition, model_leaf=None, *, owner_aliases=(0x802C, 0x802E)):
    """Read the RD1 producer role and common offsets relative to its geometry footer."""
    edge = unique(definition, declaration("moEdgeRef_c"))
    favorite = unique(definition, declaration("moFavoriteHandle_c"))
    backup = unique(definition, declaration("moDimBackupDef_c"))
    footer, start = favorite - 546, edge + 55
    require(edge < start <= footer and backup - favorite == 284, "Unexpected reference diameter attachment frame")
    copy_tag = declaration("moLPatternSurfIdRep_c")
    cut_tag = declaration("moFromSktEnt3IntSurfIdRep_c")
    cap_tag = declaration("moEndFaceSurfIdRep_c")
    if definition.startswith(cut_tag, start):
        return _seed_attachment(definition, edge, start, footer, model_leaf)
    if definition.startswith(cap_tag, start):
        return _mirror_attachment(definition, edge, start, footer, model_leaf)
    require(definition.startswith(copy_tag, start), "Unexpected patterned bore producer")
    cut = footer - 67
    require(definition.startswith(cut_tag, cut) and definition.startswith(cap_tag, footer),
            "Unmeasured copied bore and upper cap layout")
    owner = edge_owner_slot(definition, start, cut, model_leaf, owner_aliases=owner_aliases)
    pattern_id, pattern_stamp = unpack_from("<2I", definition, cut - 8)
    cut_id, cut_stamp = unpack_from("<2I", definition, cut + 39)
    occurrence, = unpack_from("<I", definition, cut + 59)
    cap_id, cap_stamp, cap_side = unpack_from("<3I", definition, footer + 32)
    require((pattern_id, cut_id, cap_id, cap_side) == (47, 40, 32, 1) and 1 <= occurrence <= 3,
            "Expected the original pattern seed and upper boss cap producers")
    return EdgeAttachment(edge, footer, owner, occurrence, pattern_stamp, cut_stamp, cap_stamp)


def _read_edge_geometry(definition, model_leaf, attachment, *, ordinal=1, parameter_count=2,
                        edge_selectors=(0x200,)):
    labels = ("moAbsoluteView", "moDisplayRadialDim_c", "moRefDimHandle_c", "moRefDim1E_c", "moCompEdge_c",
              "moDimBackupDef_c")
    positions = tuple(unique(definition, declaration(name)) for name in labels)
    require(positions == tuple(sorted(positions)), "The patterned diameter has no ordered native edge attachment")
    view, radial, handle, dim, component, backup = positions
    edge, footer = attachment.edge, attachment.footer
    view_name = view + len(declaration(labels[0])) + 4
    _, view_end = _wide(definition, view_name)
    view_shift = view_end - view_name - 30
    component_shift = 0
    if dim - handle != 888:
        alias = PureWindowsPath(model_leaf).stem + "-1" if model_leaf is not None else None
        for tag, relative in (("moExtFeature_c", 59), ("moReferenceInternal_c", 29)):
            owner_at = unique(definition, declaration(tag)) + relative
            owner, owner_end = _wide(definition, owner_at)
            require(handle < owner_at < owner_end < dim and owner == alias,
                    "The annotation references a different view component")
            component_shift += owner_end - owner_at - 34
    name = _write_wide(f"RD{ordinal}")
    name_shift = len(name) - len(_write_wide("RD1"))
    require((radial - view - view_shift, handle - radial, dim - handle - component_shift,
             component - dim - name_shift, edge - component, backup - footer) == (277, 578, 888, 198, 109, 830),
            "Unmeasured reference diameter and patterned edge layout")
    selector, edge_handle, first_ns, second_ns = unpack_from("<IIQQ", definition, edge + 29)
    # The edge handle is allocated on each SOLIDWORKS resave. The surface
    # producers and attributed physical rim validate the actual attachment.
    require(selector in edge_selectors and edge_handle > 0 and first_ns == second_ns == 0x54b249ad2594c37d,
            "Unexpected reference diameter edge selector or namespace")
    parameter = dim + len(declaration("moRefDim1E_c")) + 4
    require(definition[parameter - 4:parameter] == pack("<I", parameter_count) and
            definition.startswith(declaration("moLengthParameter_c"), parameter) and
            definition.startswith(name, parameter + 27),
            f"The selected edge is not owned by native RD{ordinal}")
    diameter, = unpack_from("<d", definition, dim + 81 + name_shift)
    require(isfinite(diameter) and diameter > 0 and all(
        near(unpack_from("<d", definition, at)[0], diameter)
        for at in (footer + 276, footer + 534, backup + 26)),
        "Native diameter value copies disagree")
    center = unpack_from("<3d", definition, dim - 100)
    require(all(close_points(unpack_from("<3d", definition, at), center)
                for at in (dim - 76, dim - 52, dim - 28, footer + 292, footer + 340)) and near(center[2], 0.),
            "Native diameter center operands disagree")
    label = unpack_from("<3d", definition, radial + 446)
    require(all(isfinite(value) for value in (*center, *label)), "Invalid point in native drawing dimension")
    return center[:2], diameter / 2, label


def read_edge_selection(definition, model_leaf=None):
    attachment = edge_attachment(definition, model_leaf)
    geometry = _read_edge_geometry(definition, model_leaf, attachment)
    return *geometry, attachment.pattern_stamp, attachment.cut_stamp, attachment.cap_stamp


def bucket_center(data, xy, radius):
    require(data.startswith(pack("<I", 1) + declaration("uiViewBucket_c")), "Expected one native drawing view bucket")
    marker = pack("<2d", *xy)
    matches = []
    at = data.find(marker)
    while at >= 0:
        if at >= 8 and data[at - 8:at] == pack("<2I", 1, 12):
            center = unpack_from("<3d", data, at)
            endpoint = unpack_from("<3d", data, at + 24)
            ending = unpack_from("<3d", data, at + 48)
            if (center[2] > 0 and close_points(endpoint, ending) and near(endpoint[2], center[2]) and
                    near(hypot(endpoint[0] - center[0], endpoint[1] - center[1]), radius)):
                matches.append(center)
        at = data.find(marker, at + len(marker))
    require(len(matches) == 1, "The native drawing bucket does not identify one selected model-space circle")
    return matches[0]


def read(streams):
    definition = streams[DEFINITION]
    keywords = _parse_xml(streams[KEYWORDS])
    sheet, = keywords.findall("Sheet")
    view, = sheet.findall("View")
    require(sheet.findtext("PaperSize") == "A4" and not keywords.findall("Note") and
            view.get("Description") == "Default", "Expected one plain A4 Front view with a linked diameter")
    model = external_model(streams["Header2"], 0, b"\x2c\x80")
    view_class = declaration("moAbsoluteView")
    native_view, _ = _wide(definition, unique(definition, view_class) + len(view_class) + 4)
    embedded = external_model(definition, 53, b"\x2e\x80")
    matching_owner = (model == embedded or model.name.casefold() == embedded.name.casefold()
                      and (not model.parent.parts or not embedded.parent.parts))
    require(matching_owner and
            native_view == view.get("Name") and PureWindowsPath(view.text.strip()).name.casefold() == model.name.casefold(),
            "The drawing's native model owners disagree")
    orient = unique(definition, "*Front".encode("utf-16-le"))
    x, y, view_z, scale = unpack_from("<4d", definition, orient - 757)
    xy = (x, y)
    read_view_scale_ratio(definition, orient - 568, scale)
    require(xy == unpack_from("<2d", definition, orient - 592) and all(0 < value < .3 for value in xy)
            and unpack_from("<2d", definition, orient + 162) == (.210, .297),
            "Unexpected native Front view placement, scale or sheet dimensions")
    attachment = edge_attachment(definition, model.name)
    center_xy, radius, label = _read_edge_geometry(definition, model.name, attachment)
    # The two-coordinate diameter attachment and scaled label-Z relation survive
    # removal of stale projection caches. Open separately checks the attributed
    # rim and the upper cap at the recovered height in the linked part.
    center = (bucket_center(streams[VERTICES], center_xy, radius) if VERTICES in streams
              else (*center_xy, -2*label[2] / scale))
    radius_annotation_slot(streams[PMI], radius)
    require(center[2] > 0 and near(label[2], view_z) and near(label[2], -center[2] * scale / 2)
            and all(0 < value < .3 for value in label[:2]),
            "Reference diameter position disagrees with the measured Front view")
    sheet_scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    require(isfinite(sheet_scale) and 0 < sheet_scale < 100, "Invalid native sheet scale")
    return PatternedDiameter(sheet.get("Name"), view.get("Name"), model.name, sheet_scale, scale,
                             tuple(value * 1000 for value in xy), tuple(value * 1000 for value in label[:2]),
                             center, radius, attachment.pattern_stamp, attachment.cut_stamp, attachment.cap_stamp,
                             attachment.occurrence, attachment.mirror_stamp)


def face_recipe(graph, face):
    from .native_patterned_cut_radius_geometry import linked

    ref = graph.value(face, "attributes_groups").target
    visited = set()
    while ref and ref not in visited:
        visited.add(ref)
        row = graph.nodes[ref]
        require(row.kind == 81, "Invalid linked native face attribute chain")
        name = linked(graph, linked(graph, row, "definition", 80), "identifier", 79)
        if graph.value(name, "string") == "FACE_ID_2001":
            source = graph.nodes.get(graph.value(row, "fields")[2].target)
            return graph.value(source, "values") if source is not None and source.kind == 82 else None
        ref = graph.value(row, "next").target
    return None


def verify_sidecar(snapshot, data):
    from . import native_patterned_cut_count_records
    from .native_patterned_cut_radius_geometry import linked, reader, xt
    from .sw2fc import partition

    kind, streams = read_streams(snapshot)
    require(kind == "modern", "Expected a measured modern SOLIDWORKS sibling")
    count = native_patterned_cut_count_records.inspect_count(streams)
    bodies = partition.candidates({"Contents/Config-0-Partition": streams["Contents/Config-0-Partition"]})
    require(len(bodies) == 1 and bodies[0][2] == "partition", "The linked part needs one active body partition")
    graph = reader()["decode"](xt, bodies[0][3])
    require(sum(node.kind == 12 for node in graph.nodes.values()) == 1, "Expected one solid in the linked patterned part")
    rims = [node for node in graph.nodes.values() if node.kind == 31 and
            close_points(graph.value(node, "centre"), data.center_m) and near(graph.value(node, "radius"), data.radius_m)]
    require(len(rims) == 1, "The linked part does not have one exact upper bore rim")
    rim = rims[0]
    edge = linked(graph, rim, "owner", 16)
    fin = linked(graph, edge, "fin", 17)
    other = linked(graph, fin, "other", 17)
    faces = [linked(graph, linked(graph, node, "loop", 15), "face", 14) for node in (fin, other)]
    require(linked(graph, edge, "curve", 31) == rim and linked(graph, other, "other", 17) == fin and
            all(linked(graph, item, "edge", 16) == edge for item in (fin, other)),
            "The native bore rim has no qualified two-face edge ownership")
    by_surface = {graph.nodes[graph.value(face, "surface").target].kind: face for face in faces}
    require(by_surface.keys() == {50, 51}, "The linked rim must join a cylindrical bore and planar cap")
    wall = linked(graph, by_surface[51], "surface", 51)
    plane = linked(graph, by_surface[50], "surface", 50)
    axis = graph.value(wall, "axis")
    front_normal = (0., 0., 1.)
    rim_normal = graph.value(rim, "normal")
    if data.occurrence == -1:
        rim_normal = (*rim_normal[:2], abs(rim_normal[2]))
    require(close_points(graph.value(wall, "pvec")[:2], data.center_m[:2]) and
            near(graph.value(wall, "radius"), data.radius_m) and near(graph.value(plane, "pvec")[2], data.center_m[2]) and
            close_points((*axis[:2], abs(axis[2])), front_normal) and
            close_points(rim_normal, front_normal) and close_points(graph.value(plane, "normal"), front_normal) and
            linked(graph, wall, "owner", 14) == by_surface[51] and linked(graph, plane, "owner", 14) == by_surface[50],
            "The linked circular rim no longer connects the measured bore and upper plane")
    wall_recipe = face_recipe(graph, by_surface[51])
    cap = face_recipe(graph, by_surface[50])
    require(cap == [40, 32, data.cap_stamp, 0, 1, 0], "The selected bore no longer joins the original upper cap")
    seed = [83, 40, data.cut_stamp, 0, 1, -1, 0]
    occurrence = data.occurrence
    if occurrence == 0:
        require(wall_recipe == seed, "The linked edge no longer joins the original seed cut")
    elif occurrence == -1:
        require(data.mirror_stamp is not None and wall_recipe == [59, 48, data.mirror_stamp, 0, *seed],
                "The linked edge no longer joins the selected reflection of the seed cut")
    else:
        require(wall_recipe is not None and len(wall_recipe) == 13, "Missing native attributed patterned wall")
        actual = wall_recipe[4]
        require(1 <= actual < count.count and (occurrence is None or occurrence == actual) and
                wall_recipe == [57, 47, data.pattern_stamp, 0, actual, 0, *seed],
                "The linked edge no longer joins the selected patterned copy")
        occurrence = actual
    return occurrence


def projected_bore(view, data, *, selected=None):
    import FreeCAD as App
    from PySide import QtCore
    from swstyle import drawannot

    expected = App.Vector(*(value * 1000 for value in data.center_m))
    clipped = getattr(data, "grid_cell", None) is not None and data.center_m[1] < data.radius_m

    def qualified_edge():
        projected = drawannot._project(view, expected)
        found = [index for index, point, radius in drawannot.circles(view)
                 if (projected - point).Length < 1e-6 and near(radius, data.radius_m * 1000, 1e-6)
                 and view.getEdgeByIndex(index).isClosed() != clipped]
        if clipped and found:
            lengths = {index: view.getEdgeByIndex(index).Length for index in found}
            # TechDraw can split the visible notch at the circle's parameter seam.
            sweep = pi + 2 * asin(data.center_m[1] / data.radius_m)
            if near(sum(lengths.values()), 1000 * data.radius_m * sweep, 1e-6):
                if selected is not None:
                    return selected if selected in lengths else None
                return max(found, key=lengths.get)
            return None
        return found[0] if len(found) == 1 else None

    index = qualified_edge()
    app = QtCore.QCoreApplication.instance()
    deadline = monotonic() + 2.
    while index is None and app is not None and monotonic() < deadline:
        app.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents | QtCore.QEventLoop.ExcludeSocketNotifiers)
        index = qualified_edge()
        if index is None:
            QtCore.QThread.msleep(2)
    require(index is not None, "Cannot identify one projected edge for the native patterned bore diameter")
    return index


def attach(page, view, data):
    from swstyle import drawannot
    from .native_drawing_diameter import DIMENSION_FORMAT

    index = projected_bore(view, data)
    offset = tuple(a - b for a, b in zip(data.label_xy_mm, data.view_xy_mm, strict=True))
    dimension = drawannot.dimension(page, view, "Diameter", [f"Edge{index}"], offset, fmt=DIMENSION_FORMAT)
    dimension.Label = "Reference Diameter"
    page.Document.recompute()
    require("Up-to-date" in dimension.State, "The patterned bore diameter did not recompute")
    return dimension


def open_drawing(path, model, data, drawing_snapshot=None, *, top=None, projected=False, grid_peers=()):
    import FreeCAD as App
    from . import doc_name, part
    from .native_drawing import _projection_group

    require(not model.is_symlink() and model.name.casefold() == data.model_leaf.casefold(),
            "Expected the exact linked leaf as one physical adjacent part")
    if drawing_snapshot is None:
        drawing_snapshot = path.read_bytes()
    snapshot = model.read_bytes()
    marker = MARKER
    if data.grid_cell is None:
        occurrence = verify_sidecar(snapshot, data)
    else:
        from . import native_grid_drawing

        data = native_grid_drawing.verify_sidecar(snapshot, data)
        grid_peers = tuple(native_grid_drawing.verify_sidecar(snapshot, peer) for peer in grid_peers)
        marker = native_grid_drawing.MARKER
        occurrence = data.occurrence
    doc = App.newDocument(doc_name(path.stem))
    try:
        _, how = part.open_part(str(model), doc, read_tree=True)
        require(how == "tree", "The patterned drawing's linked part did not open with its editable tree")
        body, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
        page = doc.addObject("TechDraw::DrawPage", "Sheet")
        page.Label, page.Scale = data.sheet, data.sheet_scale
        template = doc.addObject("TechDraw::DrawSVGTemplate", "DrawingTemplate")
        template.Template = str(Path(App.getResourceDir()) / "Mod/TechDraw/Templates/ISO/A4_Landscape_blank.svg")
        page.Template = template
        if top is not None:
            bound = body.Shape.optimalBoundingBox(False, False)
            require(close_points((bound.XLength, bound.ZLength), top.size_mm, 1e-6),
                    "The native Top outline does not match the adjacent editable part")
        if projected:
            page.ProjectionType = "Third angle"
            group = _projection_group(doc, page, body, data, aligned_top=top)
            view = group.Anchor
        else:
            view = doc.addObject("TechDraw::DrawViewPart", "FrontView")
            view.Label, view.Source = data.view, [body]
            view.Direction, view.XDirection = App.Vector(0, 0, 1), App.Vector(1, 0, 0)
            view.ScaleType, view.Scale = "Custom", data.view_scale
            page.addView(view)
            view.X, view.Y = data.view_xy_mm
        if top is not None and not projected:
            top_view = doc.addObject("TechDraw::DrawViewPart", "TopView")
            top_view.Label, top_view.Source = top.name, [body]
            top_view.Direction, top_view.XDirection = App.Vector(0, 1, 0), App.Vector(1, 0, 0)
            top_view.ScaleType, top_view.Scale = "Custom", top.scale
            page.addView(top_view)
            top_view.X, top_view.Y = top.xy_mm
        body.Visibility = False
        doc.recompute()
        if data.grid_cell is None:
            dimension = attach(page, view, data)
        else:
            dimension = native_grid_drawing.attach(page, view, data)
            if grid_peers:
                dimension = (dimension, *(native_grid_drawing.attach(page, view, peer) for peer in grid_peers))
        require(model.read_bytes() == snapshot and path.read_bytes() == drawing_snapshot,
                "The native drawing or adjacent part changed during Open")
        metadata = {**doc.Meta, "FreeWorksSource": str(path.resolve()), "FreeWorksSourceKind": "slddrw",
                    marker: str(occurrence), SOURCE_HASH: sha256(drawing_snapshot).hexdigest(),
                    MODEL_HASH: sha256(snapshot).hexdigest()}
        if top is not None:
            metadata[PROJECTED_TOP_MARKER if projected else TOP_MARKER] = top.name
        if data.grid_cell is not None:
            metadata[native_grid_drawing.ASSOCIATIVE_REFERENCE] = "1"
            metadata[native_grid_drawing.MODEL_STATE_VERSION] = "3"
            metadata[native_grid_drawing.MODEL_STATE] = native_grid_drawing.model_state(
                doc, view, dimension, associative=True, tracked=True, restored=True, editable_stock=True)[0]
        doc.Meta = metadata
        if data.grid_cell is not None:
            if grid_peers:
                native_grid_drawing.remember_rims(doc, dimension, (data, *grid_peers))
            else:
                native_grid_drawing.remember_rim(doc, data)
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise
