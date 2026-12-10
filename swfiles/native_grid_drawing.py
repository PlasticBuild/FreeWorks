# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read a native Front diameter attached to a linear-pattern instance."""

from dataclasses import replace
from json import dumps, loads
from math import asin, hypot, isfinite, pi
from pathlib import PureWindowsPath
import re
from struct import pack, unpack_from

from . import native_patterned_drawing as patterned
from .native_patterned_drawing import close_points, declaration, near, require, unique


MARKER = "FreeWorksNativeGridDrawing"
MODEL_STATE = "FreeWorksNativeGridDrawingModelState"
MODEL_STATE_VERSION = "FreeWorksNativeGridDrawingModelStateVersion"
ASSOCIATIVE_REFERENCE = "FreeWorksNativeGridDrawingAssociativeReference"
RIM_CELL = "FreeWorksNativeGridDrawingRimCell"
RIM_BINDINGS = "FreeWorksNativeGridDrawingRimBindings"
SUPPORT = "GridDiameterSupport"
_COUNT_PROPERTIES = ("Occurrences", "Occurrences2")
_GRID_PROPERTIES = (*_COUNT_PROPERTIES, "Offset", "Offset2", "Reversed2")
_STOCK_PROPERTIES = ("Constraints", "Geometry", "Length")


def _cap_record(definition, footer):
    tag = declaration("moEndFaceSurfIdRep_c")
    candidates = [at for at in (footer, footer + 44)
                  if 0 <= at <= len(definition) - 44 and definition.startswith(tag, at)
                  and unpack_from("<I", definition, at + 32)[0] == 33]
    require(len(candidates) == 1, "Expected one native grid upper cap")
    return candidates[0]


def _seed_attachment(definition, model_leaf, edge, start, footer, cap, pattern_stamp):
    """Read the original cut reference and the independent first-copy locator."""
    cut_tag = declaration("moFromSktEnt3IntSurfIdRep_c")
    cut_prefix = start + len(cut_tag)
    owner, cut = patterned._inline_or_counted_owner(definition, cut_prefix + 2, model_leaf,
                                                   trailer=pack("<QQ", 0, 1248))
    cut_id, cut_stamp, sense, entity, reserved = unpack_from("<3IiI", definition, cut)
    cap_at = cap + len(declaration("moEndFaceSurfIdRep_c"))
    cap_record = definition[cap_at:cap_at + 22]
    pad_prefix, pad_kind, subtype, pad, cap_stamp, side, tail = unpack_from("<3H4I", definition, cap_at)
    require(cut + 20 == cap == footer and definition[cut_prefix:cut_prefix + 2] == b"\0\0"
            and (cut_id, sense, entity, reserved) == (40, 5, -1, 0) and cut_stamp > 0
            and (pad_prefix, pad_kind, subtype, pad, side, tail) == (0, 0x80A8, 0xAA, 33, 1, 0)
            and cap_stamp > 0, "Invalid grid seed cut or upper cap producer")
    require(any(definition.startswith((pack("<H", alias) + cap_record) * 2, cap_at + 22)
                for alias in ((0x80AB, 0x80AC) if owner else (0x80AB,))),
            "Invalid repeated grid seed cap")

    if pattern_stamp is not None:
        return patterned.EdgeAttachment(edge, footer, owner, 0, pattern_stamp, cut_stamp, cap_stamp), (0, 0)
    backup = unique(definition, declaration("moDimBackupDef_c"))
    pattern_at = backup + 1154
    pattern_tag = declaration("moLPatternSurfIdRep_c")
    require(definition.startswith(pattern_tag, pattern_at), "Expected the independent grid pattern locator")
    operands = unpack_from("<3H2I4H2I", definition, pattern_at + len(pattern_tag))
    prefix, kind, subtype, pattern, stamp, alias, zero, surface, surface_type, seed, seed_stamp = operands
    require((prefix, kind, subtype, pattern, zero, surface, surface_type, seed, seed_stamp) ==
            (0, 0x80A8, 0xAA, 47, 0, 0x80A8, 0xAA, 40, cut_stamp)
            and alias in (0x80A6, 0x80A7) and stamp > 0, "The grid backup locator belongs to a different seed")
    return patterned.EdgeAttachment(edge, footer, owner, 0, stamp, cut_stamp, cap_stamp), (0, 0)


def attachment(definition, model_leaf, *, seed_pattern_stamp=None):
    edge = unique(definition, declaration("moEdgeRef_c"))
    favorite = unique(definition, declaration("moFavoriteHandle_c"))
    footer = favorite - 546
    cap = _cap_record(definition, footer)
    cut = cap - 67
    start = edge + 55
    if definition.startswith(declaration("moFromSktEnt3IntSurfIdRep_c"), start):
        return _seed_attachment(definition, model_leaf, edge, start, footer, cap, seed_pattern_stamp)
    require(start < cut and definition.startswith(declaration("moLPatternSurfIdRep_c"), start)
            and definition.startswith(declaration("moFromSktEnt3IntSurfIdRep_c"), cut),
            "Expected the original grid, cut and upper cap reference")
    pattern, pattern_stamp = unpack_from("<2I", definition, cut - 8)
    cut_id, cut_stamp = unpack_from("<2I", definition, cut + 39)
    column, row = unpack_from("<2I", definition, cut + 59)
    pad, cap_stamp, side = unpack_from("<3I", definition, cap + 32)
    require((pattern, cut_id, pad, side) == (47, 40, 33, 1) and column < 6 and row < 5 and (column or row)
            and all((pattern_stamp, cut_stamp, cap_stamp)), "Unmeasured grid cell and upper cap producers")
    owner = patterned.edge_owner_slot(definition, start, cut, model_leaf)
    return patterned.EdgeAttachment(edge, footer, owner, column, pattern_stamp, cut_stamp, cap_stamp), (column, row)


def matches(streams):
    if not patterned.matches(streams):
        return False
    definition = streams[patterned.DEFINITION]
    try:
        favorite = unique(definition, declaration("moFavoriteHandle_c"))
        _cap_record(definition, favorite - 546)
        return True
    except ValueError:
        return False


def rim_height(bucket, xy, radius):
    if xy[1] >= radius:
        return patterned.bucket_center(bucket, xy, radius)[2]
    require(bucket.startswith(pack("<I", 1) + declaration("uiViewBucket_c")), "Expected one native view bucket")
    token = pack("<2d", *xy)
    candidates = []
    start = 0
    while (index := bucket.find(token, start)) != -1:
        start = index + len(token)
        if index < 8 or index + 72 > len(bucket) or bucket[index - 8:index] != pack("<2I", 1, 12):
            continue
        center, first, last = (unpack_from("<3d", bucket, index + offset) for offset in (0, 24, 48))
        if (center[2] > 0 and not close_points(first, last) and all(near(point[2], center[2])
                and near(hypot(point[0] - xy[0], point[1] - xy[1]), radius) for point in (first, last))):
            candidates.append(center[2])
    require(len(candidates) == 1, "The drawing bucket did not identify one upper notch arc")
    return candidates[0]


def dimension_names(streams):
    return re.findall(rb"\xa7cadText[\xa3-\xbf](RD[0-9]+)\xa8dimItems", streams[patterned.PMI])


def read(streams):
    names = dimension_names(streams)
    require(len(names) == 1 and not names[0].startswith(b"RD0"),
            "The grid drawing uses an unsupported set of reference diameters")
    return read_primary(streams, ordinal=int(names[0][2:]))


def read_primary(streams, *, seed_pattern_stamp=None, ordinal=1):
    definition = streams[patterned.DEFINITION]
    pmi = streams[patterned.PMI]
    keywords = patterned._parse_xml(streams[patterned.KEYWORDS])
    sheet, = keywords.findall("Sheet")
    view, = sheet.findall("View")
    require(sheet.findtext("PaperSize") == "A4" and not keywords.findall("Note")
            and view.get("Description") == "Default", "Expected a plain A4 Front view of the grid")
    model = patterned.external_model(streams["Header2"], 0, b"\x2c\x80")
    embedded = patterned.external_model(definition, 53, b"\x2e\x80")
    view_class = declaration("moAbsoluteView")
    title, _ = patterned._wide(definition, unique(definition, view_class) + len(view_class) + 4)
    require(model.name.casefold() == embedded.name.casefold() == PureWindowsPath(view.text.strip()).name.casefold()
            and (model == embedded or not model.parent.parts or not embedded.parent.parts)
            and title == view.get("Name"), "The native grid drawing has conflicting view or model owners")

    orient = unique(definition, "*Front".encode("utf-16-le"))
    x, y, z, scale = unpack_from("<4d", definition, orient - 757)
    paper = unpack_from("<2d", definition, orient - 592)
    patterned.read_view_scale_ratio(definition, orient - 568, scale)
    require(0. < paper[0] < .297 and 0. < paper[1] < .210 and unpack_from(
        "<2d", definition, orient + 162) == (.210, .297)
        and all(isfinite(value) for value in (x, y, z)), "Unexpected native grid view position or sheet dimensions")
    origin_offset = ((paper[0] - x) / scale, (paper[1] - y) / scale, -z / scale)
    edge, cell = attachment(definition, model.name, seed_pattern_stamp=seed_pattern_stamp)
    xy, radius, label = patterned._read_edge_geometry(definition, model.name, edge, ordinal=ordinal)
    require(near(label[2], z) and 0. < label[0] < .297 and 0. < label[1] < .210,
            "The native grid label has an invalid view depth or sheet position")
    patterned.radius_annotation_slot(pmi, radius, ordinal=ordinal)
    elevation = rim_height(streams[patterned.VERTICES], xy, radius) if patterned.VERTICES in streams else None
    sheet_scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    require(isfinite(sheet_scale) and 0 < sheet_scale < 100, "Invalid native grid sheet scale")
    return patterned.PatternedDiameter(sheet.get("Name"), title, model.name, sheet_scale, scale,
        tuple(value * 1000 for value in paper), tuple(value * 1000 for value in label[:2]),
        (*xy, elevation), radius, edge.pattern_stamp, edge.cut_stamp, edge.cap_stamp,
        occurrence=edge.occurrence, grid_cell=cell, projection_center_m=origin_offset)


def verify_sidecar(snapshot, data):
    """Resolve the shape and its two native producers in the exact linked member."""
    from .native_linear_grid_save import HISTORY, PARTITION, frames, read_drivers, tools
    from .native_patterned_cut_radius_geometry import linked, xt

    kind, streams = patterned.read_streams(snapshot)
    require(kind == "modern", "Expected a modern grid drawing member")
    _, grid = read_drivers(streams[HISTORY])
    cell = data.grid_cell
    centers = grid.centers()
    require(cell in centers and close_points(centers[cell], data.center_m[:2]),
            "The companion grid has a different pattern cell or location")
    clipped = cell in grid.notches()
    _, codec = tools()
    graph = codec["decode"](xt, frames(streams[PARTITION], variable=True)[0][2])
    seed = [83, 40, data.cut_stamp, 0, 5, -1, 0]
    wall_path = seed if cell == (0, 0) else [57, 47, data.pattern_stamp, 0, *cell, *seed]
    cap_path = [40, 33, data.cap_stamp, 0, 1, 0]
    candidates = []
    for rim in graph.nodes.values():
        if rim.kind != 31 or not near(graph.value(rim, "radius"), data.radius_m):
            continue
        center = graph.value(rim, "centre")
        if not close_points(center[:2], data.center_m[:2]) or (data.center_m[2] is not None
                and not near(center[2], data.center_m[2])):
            continue
        edge = linked(graph, rim, "owner", 16)
        fin = linked(graph, edge, "fin", 17)
        other = linked(graph, fin, "other", 17)
        require(linked(graph, edge, "curve", 31) == rim and linked(graph, other, "other", 17) == fin
                and all(linked(graph, item, "edge", 16) == edge
                        and bool(graph.value(item, "vertex").target) == clipped for item in (fin, other)),
                "The native grid rim has different edge ownership or trims")
        faces = [linked(graph, linked(graph, item, "loop", 15), "face", 14) for item in (fin, other)]
        paths = [patterned.face_recipe(graph, face) for face in faces]
        if cap_path in paths and wall_path in paths:
            candidates.append(tuple(center))
    require(len(candidates) == 1, "The drawing rim did not resolve to its native patterned wall and upper cap")
    return replace(data, center_m=candidates[0])


def rim_edges(body, center_m, radius_m):
    """Find the upper patterned rim, including pieces split by the circle seam."""
    from FreeCAD import Vector
    from Part import Circle

    center = Vector(*(value * 1000 for value in center_m))
    radius = radius_m * 1000
    clipped = center_m[1] < radius_m
    edges = {}
    for index, edge in enumerate(body.Shape.Edges, 1):
        curve = edge.Curve
        if (isinstance(curve, Circle) and (curve.Center - center).Length < 1e-6
                and near(curve.Radius, radius, 1e-6) and near(abs(curve.Axis.z), 1.)
                and edge.isClosed() != clipped):
            edges[f"Edge{index}"] = edge.Length
    sweep = pi + 2 * asin(center_m[1] / radius_m) if clipped else 2 * pi
    require(edges and near(sum(edges.values()), radius * sweep, 1e-6),
            "The body does not have the upper pattern rim")
    return edges


def attach(page, view, data):
    import FreeCAD as App
    from swstyle import drawannot
    from .native_drawing_diameter import DIMENSION_FORMAT

    body, = view.Source
    rims = rim_edges(body, data.center_m, data.radius_m)
    doc = page.Document
    # A single-edge binder keeps the dimension's own link stable even when
    # undo restores its text position in the same transaction as a part edit.
    support = doc.addObject("PartDesign::SubShapeBinder", SUPPORT)
    support.Support = [(body, (max(rims, key=rims.get),))]
    support.Visibility = False
    if App.GuiUp:
        support.ViewObject.ShowInTree = False
    doc.recompute()
    if App.GuiUp:
        # The GUI computes the Front projection asynchronously.
        patterned.projected_bore(view, data)

    offset = tuple(a - b for a, b in zip(data.label_xy_mm, data.view_xy_mm, strict=True))
    # Keep the projected view owner and use the bound model edge for geometry.
    dimension = drawannot.dimension(page, view, "Diameter", [""], offset, fmt=DIMENSION_FORMAT,
                                    refs3d=[(support, ("Edge1",))])
    dimension.Label = "Reference Diameter"
    doc.recompute()
    check_reference(view, dimension, data)
    return dimension


def _dimension_links(view, dimension, support):
    return (dimension.References2D == [(view, ("",))]
            and dimension.References3D == [(support, ("Edge1",))])


def dimension_support(dimension):
    refs = dimension.References3D
    if len(refs) == 1 and refs[0][0] is not None:
        support = refs[0][0]
        if support.TypeId == "PartDesign::SubShapeBinder" and support.Name.startswith(SUPPORT):
            return support
    return None


def check_reference(view, dimension, data):
    from Part import Circle

    body, = view.Source
    support = dimension_support(dimension)
    require(support is not None and support.TypeId == "PartDesign::SubShapeBinder"
            and _dimension_links(view, dimension, support)
            and len(support.Shape.Edges) == 1, "The drawing lost the bound pattern edge")
    rims = rim_edges(body, data.center_m, data.radius_m)
    ref = next((edge for edge in rims if support.Support == [(body, (edge,))]), None)
    require(ref is not None, "The drawing diameter no longer references the selected pattern cell")
    bound = support.Shape.Edge1
    source = body.Shape.getElement(ref)
    require(isinstance(bound.Curve, Circle) and near(bound.Length, source.Length, 1e-6)
            and near(bound.Curve.Radius, source.Curve.Radius, 1e-6)
            and (bound.Curve.Center - source.Curve.Center).Length < 1e-6
            and "Up-to-date" in dimension.State
            and near(dimension.getRawValue(), data.radius_m * 2000, 1e-6),
            "The pattern-cell diameter did not recompute")
    return ref


class _RimTracking:
    """Keep a count edit on the original cell, including remaps to a valid but wrong edge."""

    def __init__(self, doc, cell, _height, radius, dimension=None, support=None):
        from .native_linear_grid_save import PATTERN_NAME

        self.pattern, = doc.getObjectsByLabel(PATTERN_NAME)
        self.plane, = doc.getObjectsByLabel("Plane-Mid")
        self.plate, = doc.getObjectsByLabel("Boss-Plate")
        self.outline, = doc.getObjectsByLabel("SK_Plate")
        self.view, = (obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawViewPart")
        if dimension is None:
            dimension, = (obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawViewDimension")
        self.dimension = dimension
        self.body, = self.view.Source
        self.support = support if support is not None else doc.getObject(SUPPORT)
        require(self.support and self.support.TypeId == "PartDesign::SubShapeBinder",
                "The grid drawing has no pattern rim binder")
        self.cell, self.radius = tuple(cell), radius
        self.pending = False
        self.rebound = False
        self.center = self.current_center()

    def current_center(self):
        from .native_linear_grid_save import grid_values

        xy = grid_values(self.pattern, self.plane).centers().get(self.cell)
        return (*xy, self.plate.Length.Value / 1000) if xy is not None else None

    def follows_original(self):
        from FreeCAD import Vector
        from Part import Circle

        if self.center is None or not _dimension_links(self.view, self.dimension, self.support):
            return False
        links = self.support.Support
        if len(links) != 1 or links[0][0] != self.body or len(links[0][1]) != 1:
            return False
        _, (name,) = links[0]
        if not name.startswith("Edge"):
            return False
        curve = self.body.Shape.getElement(name).Curve
        center = Vector(*(value * 1000 for value in self.center))
        return (isinstance(curve, Circle) and near(curve.Radius, 1000 * self.radius, 1e-6)
                and (curve.Center - center).Length < 1e-6)

    def advance(self):
        center = self.current_center()
        pending, self.pending = self.pending, False
        self.center = center
        if not pending or center is None or tuple(self.view.Source) != (self.body,):
            return
        if not _dimension_links(self.view, self.dimension, self.support):
            return
        rims = rim_edges(self.body, center, self.radius)
        if not any(self.support.Support == [(self.body, (edge,))] for edge in rims):
            # The Body is rebuilt, but TechDraw and the binder still need to recompute.
            self.support.Support = [(self.body, (max(rims, key=rims.get),))]
            self.rebound = True

    def repair_dimension(self):
        self.rebound = False
        # A new binder shadow name can mark the original Edge1 as missing.
        if (self.dimension.References2D == [(self.view, ("",))]
                and self.dimension.References3D == [(self.support, ("?Edge1",))]
                and len(self.support.Shape.Edges) == 1):
            self.dimension.References3D = [(self.support, ("Edge1",))]


class _RimObserver:
    def __init__(self):
        self.drawings = {}

    def track(self, doc):
        value = doc.Meta.get(RIM_CELL)
        bindings = doc.Meta.get(RIM_BINDINGS)
        if doc.Meta.get(MARKER) and (value or bindings):
            try:
                if bindings:
                    states = tuple(_RimTracking(doc, cell, height, radius, doc.getObject(dim), doc.getObject(support))
                                   for dim, support, cell, height, radius in loads(bindings))
                else:
                    states = (_RimTracking(doc, *loads(value)),)
            except (AttributeError, RuntimeError, TypeError, ValueError):
                # An edited or incomplete FCStd can still open in stock FreeCAD.
                return None
            self.drawings[doc.Name] = states
            return states
        return ()

    def slotDeletedDocument(self, doc):
        self.drawings.pop(doc.Name, None)

    def slotDeletedObject(self, obj):
        states = self.drawings.get(obj.Document.Name, ())
        for state in states:
            if obj in (state.body, state.pattern, state.plane, state.plate, state.outline,
                       state.support, state.view, state.dimension):
                self.drawings.pop(obj.Document.Name, None)
                break

    def slotBeforeChangeObject(self, obj, prop):
        if prop not in (*_GRID_PROPERTIES, *_STOCK_PROPERTIES, "Support"):
            return
        doc = obj.Document
        states = self.drawings.get(doc.Name)
        if states is None and obj.Label in ("SK_Plate", "Boss-Plate", "LPattern-Holes"):
            # FCStd restores metadata before objects and may resume without recomputing.
            states = self.track(doc)
        for state in states or ():
            if obj == state.support and prop == "Support" and not doc.Recomputing:
                # Explicit user changes take priority. Undo and redo already restore the binder.
                state.pending = False
                state.rebound = False
            elif not state.pending and ((obj == state.pattern and prop in _GRID_PROPERTIES)
                                        or (obj == state.plate and prop == "Length")
                                        or (obj == state.outline and prop in ("Constraints", "Geometry"))):
                try:
                    state.pending = state.follows_original()
                except (AttributeError, RuntimeError, ValueError):
                    state.pending = False

    def slotRecomputedObject(self, obj):
        if obj.TypeId not in ("PartDesign::Body", "PartDesign::SubShapeBinder"):
            return
        for state in self.drawings.get(obj.Document.Name, ()):
            try:
                if obj == state.body:
                    state.advance()
                elif obj == state.support and state.rebound:
                    state.repair_dimension()
            except (AttributeError, RuntimeError, ValueError):
                state.pending = False
                state.rebound = False


_observer = None


def install():
    import FreeCAD as App

    global _observer
    if _observer is None:
        _observer = _RimObserver()
        App.addDocumentObserver(_observer)
    return _observer


def remember_rim(doc, data):
    doc.Meta = {**doc.Meta, RIM_CELL: dumps((data.grid_cell, data.center_m[2], data.radius_m))}
    install().track(doc)


def remember_rims(doc, dimensions, data):
    rows = [(dim.Name, dimension_support(dim).Name, item.grid_cell, item.center_m[2], item.radius_m)
            for dim, item in zip(dimensions, data, strict=True)]
    doc.Meta = {**doc.Meta, RIM_BINDINGS: dumps(rows)}
    install().track(doc)


def model_state(doc, view, dimension, *, associative=False, tracked=False, restored=False, editable_stock=False):
    from .native_linear_grid_save import live_model

    body, = view.Source
    # Recomputing the TechDraw view can clear the transient body group flag.
    editable = {view.Name: {"X", "Y", "Scale"}, body.Name: {"_GroupTouched"}}
    dims = dimension if isinstance(dimension, tuple) else (dimension,)
    for dim in dims:
        editable[dim.Name] = {"X", "Y", "SavedGeometry", "BoxCorners"}
        if associative:
            support = dimension_support(dim)
            require(support is not None, "Keep the original drawing support")
            editable[support.Name] = {"Shape"}
            if tracked:
                # Save validates both links against each source cell and exact live rim.
                editable[support.Name].add("Support")
                editable[dim.Name].add("References3D")
    stable = {SUPPORT: {"Support": "Edge"}} if associative and not tracked else None
    return live_model(doc, reindexed_cap=True, stable_subelements=stable, additional_editable=editable, restored=restored,
                      restored_drawing_view=view if restored else None, editable_stock=editable_stock)
