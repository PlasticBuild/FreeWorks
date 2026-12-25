# SPDX-License-Identifier: LGPL-2.1-or-later
"""Class layouts of drawings from daily work, for READING them.

grammar.py and grammar_more.py were measured on our own test drawings, and every edit checks that they fit a drawing before
it changes one. This module starts from their layouts and replaces or adds the ones drawings from daily work need: sheet
formats with title blocks, section and broken-out section views of assemblies, notes with formatted text, chamfer
dimensions, more kinds of face and edge references, model dimensions, and files saved by SOLIDWORKS 2022 (r.s24: a u32
that SOLIDWORKS 2024 added to many records). Its layouts live in G here, not in grammar.G, so the edits still refuse the
drawings they were never tested on. Measured on 15 drawings of SOLIDWORKS 2022 and 20 of SOLIDWORKS 2024."""
import math
import re
import struct

from . import grammar, grammar_dims, grammar_more
from .grammar import raise_unknown

G = dict(grammar.G)


def cls(*names):
    def deco(fn):
        for n in names:
            G[n] = fn
        return fn
    return deco


STANDARDS = ("moISO_c", "moANSI_c", "moDIN_c", "moJIS_c", "moBSI_c", "moGOST_c", "moGB_c")   # drafting standards
CUT_ASSEMBLIES = ("moSectionAssem_c", "moBreakoutSectionAssem_c")   # a section view's, a broken-out section's


@cls("moDrawing_c")
def drawing(r):
    r.ptr(want=("moHeader_c",))
    r.ptr(want=("moNodeName_c",))
    r.ptr()                              # (NULL in all measured drawings)
    r.ptr(want=("moUnitsTable_c",))
    r.ptr(want=("moUnitComponent_c",))
    r.ptr(want=("moTransRefPlaneData_c",))
    for _ in range(r.u16()):             # top-level features: folders, then sheets
        r.ptr()
    r.note("sheets_end")                 # nothing drawn after this
    r.ptr(want=("moRelMgr_c",))
    r.ptr(want=("suObList",))
    while r.is_tag(r.p) and r.classes.get(r.peek16() & 0x7fff) == "moView_c" \
            or r.d[r.p:r.p + 2] == b"\xff\xff" and r.d[r.p + 6:r.p + 14] == b"moView_c":
        r.ptr(want=("moView_c",))        # named views (*Full Sheet, Unused, ...)
    r.note("after_named_views")
    r.raw(25)
    x = r.ptr(want=("moSketchBlockMgr_c",))
    if x and x[0] == "ref":              # written before, with the first block
        block_list(r)
    r.ptr(want=("moLayerMgr_c",))
    r.ptr(want=("moDrwCompPropMgr_c",))
    r.ptr(want=("uoSketch",))
    r.ptr(want=STANDARDS)  # the drafting standard
    r.ptr(want=("uiLineFontMgr_c",))
    r.ptr(want=("uiUserModelEnv_c",))
    r.ptr(want=("moBomInfoMgr_c",))
    r.ptr(want=("uoJournal_c",))
    if r.p != len(r.d):
        raise_unknown(r, "moDrawing_c: bytes after the journal")
    while r.p < len(r.d) - 1:            # rest of the drawing: walked object by object
        if not r.is_tag(r.p) and r.peek16() != 0:
            raise_unknown(r, "moDrawing_c body")
        if r.peek16() == 0:
            a = r.p; r.skip_to_tag(1 << 22); r.skipped.append((a, r.p)); continue
        r.ptr()


def feature_base(r):
    """Every tree feature: its node name, a u16, the features inside it (a folder's), then 47 bytes, a CString and 66 bytes
    of settings."""
    r.ptr(want=("moNodeName_c",)); r.raw(2)
    for _ in range(r.u16()):
        r.ptr()
    r.raw(47); r.cstr(); r.raw(66)


@cls("moCommentsFolder_c", "moBlockFolder_c", "moDocsFolder_c", "moInkMarkupFolder_c", "moMarkupCommentFolder_c",
     "moEqnFolder_c")
def folder(r):
    feature_base(r); r.raw(6)


@cls("moDetailCabinet_c")
def detail_cabinet(r):
    feature_base(r); r.raw(30)


@cls("moRefPlane_c")
def ref_plane(r):
    """grammar_more.py's layout (an unnamed plane is a section cut's)."""
    if r.peek16() == 0:
        r.ptr(); r.raw(16); r.cstr(); r.raw(4)
        r.raw(51); r.cstr(); r.raw(66)
    else:
        feature_base(r)
    r.raw(56); f = r.u32()
    if f not in (0, 1):
        raise_unknown(r, "moRefPlane_c flag %d" % f)
    r.raw(92 if f else 74)               # flag 1: plus a size (two doubles)
    r.ptr(want=("moAbsoluteRefPlnData_c", "moDrawingRefPlnData_c", "moDefaultRefPlnData_c"))


@cls("moProfileFeature_c", "moOriginProfileFeature_c", "moGhostProfileFeature_c")
def profile_feature(r):
    """A sketch, or a jagged Crop View's outline sketch."""
    feature_base(r)
    dims = struct.unpack_from("<H", r.d, r.p - 2)[0]
    if dims:                             # with ordinate dimensions: their handles, the first with the sketch in it
        for _ in range(dims):
            r.ptr(want=("moSkDimHandleValG2_c",))
        r.raw(82); feature_base(r)
    r.raw(12)
    before = r.count
    r.ptr(want=("sgSketch", "sgGhostSketch"))
    if dims or r.count == before:        # written before, with one of its dimensions or leaders
        r.raw(29); r.ptr(want=HANDLES)
    r.ptr(want=("moCompRefPlane_c",))    # the sketch plane


@cls("moAlignGroup_c")
def align_group(r):
    """Dimensions that are moved together."""
    r.ptr(want=("moNodeName_c",)); r.raw(4)


@cls("moBendTableFeat_c")
def bend_table_feat(r):
    feature_base(r)
    r.raw(2); r.ptr(want=("moBendGTable_c",)); r.u32()
    for _ in range(r.u32()):
        r.ptr(want=("moBendTableData_c",))
    r.u32(); r.cstr(); r.cstr(); r.raw(20)


@cls("moBendTableData_c")
def bend_table_data(r):
    r.ptr(want=("moCompFeature_c",))
    r.u32(); r.f64(2); r.raw(28)         # its number, radius, angle, up or down, index, ...


@cls("moRevisionTableFeat_c", "moBomFeat_c")
def table_feat(r):
    """The sheet's revision table or BOM feature."""
    feature_base(r)
    if r.objects[r.owner[-1]][0] == "moBomFeat_c":
        r.raw(16); r.ptr(want=("bomTable_c",))
    else:
        r.raw(2); r.ptr(want=("moRevisionTable_c",))


BOM_ITEMS = ("bomTableColumn_c", "bomDataCell_c", "bomTableRecord_c", "bomTable_c")

@cls(*BOM_ITEMS)
def bom_item(r):
    """The data of a BOM: the table with the numbers of its rows and columns, then its columns, cells and rows, each with
    a number of its own that is written again behind it. A row of an indented BOM has a table of its own."""
    name = r.objects[r.owner[-1]][0]
    whole = name == "bomTable_c" and r.objects[r.owner[-2]][0] == "moBomFeat_c"
    r.raw(4); r.ptr(want=("moBomFeat_c",)); r.u32()
    if name == "bomTableColumn_c":
        r.u16(); r.cstr(); r.cstr(); r.cstr()    # title, property ("$i", "$n", "$d"), configuration
        r.raw(8); r.raw(4 * r.u32()); r.raw(12)
    elif name == "bomDataCell_c":
        r.raw(8); r.cstr(); r.cstr(); r.cstr(); r.raw(8); r.cstr()
    elif name == "bomTableRecord_c":
        r.raw(14); r.cstr(); r.raw(68); r.cstr(); r.u16()
    else:
        r.u16(); r.raw(4 * r.u32()); r.raw(4 * r.u32())
        r.ptr(want=("moReferenceInternal_c",))
        if r.d[r.p:r.p + 3] != b"\xff\xfe\xff":
            r.u32()                          # the number of the row it belongs to
        while r.d[r.p:r.p + 3] == b"\xff\xfe\xff":
            r.cstr()
    r.u32()
    if whole:
        while grammar_more._tag_class(r) in BOM_ITEMS:
            r.ptr(want=BOM_ITEMS)
        r.raw(14); r.ptr(want=("moBomGTable_c",))
        r.raw(152); r.cstr(); r.raw(8)
        if not r.is_tag(r.p):
            r.raw(24)


@cls("moCompDetailItem_c")
def comp_detail_item(r):
    r.raw(78 + r.s24); r.ptr()                   # the item (moCenterMarkSym_c, ...)


@cls("moAutoCenterLine_c")
def auto_center_line(r):
    """A center line SOLIDWORKS drew by itself: its line in the view's sketch, the round face or feature it is the axis of,
    and the other faces on the same axis."""
    r.ptr(want=("moNodeName_c",)); r.raw(14)
    r.ptr(want=HANDLES)
    r.ptr(want=("moTempAxisRef_w",))
    r.ptr(want=("moLineBackedUpData_c",)); r.raw(8)
    for _ in range(r.u16()):
        r.ptr(want=("moTempAxisRef_w",))
        r.ptr(want=("moLineBackedUpData_c",))
    r.raw(414)


@cls("moCompBodyFeature_c")
def comp_body_feature(r):
    """A feature of the model, by its id and time stamp."""
    r.ptr(want=("moChainComponent_c",)); r.raw(8)


@cls("moDisplayCmarkNode_c")
def display_cmark_node(r):
    """One mark; several in a slot or a circular pattern."""
    r.ptr(); r.note("cmark_node"); r.raw(96)     # its point (moParametricPoint_c); x, y, z, radius of its circle, ...


@cls("moDisplayCmarkConnector_c")
def display_cmark_connector(r):
    """A line between two marks of a pattern."""
    r.raw(16)


def _point_rest(r):
    """After a point on an edge; the first 14 bytes are the end of its reference, when that is written here."""
    r.raw(305 + r.s24 - (14 if getattr(r, "known_ref", False) else 0)); r.known_ref = False


@cls("moCenterMarkSym_c")
def center_mark(r):
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.ptr(want=("moParametricPoint_c",))
    _point_rest(r)
    while r.ptr(want=("moParametricPoint_c",)):  # the other end of a slot
        _point_rest(r)
    r.raw(95)
    attach_points(r, 16)
    r.raw(24)
    for _ in range(r.u16()):
        r.ptr(want=("moDisplayCmarkNode_c",))
    for _ in range(r.u16()):
        r.ptr(want=("moDisplayCmarkConnector_c",))
    r.cstr(); r.ptr(want=("moFavoriteHandle_c",))


@cls(*STANDARDS)
def iso(r):
    for _ in range(r.u32()):
        r.ptr(want=("moLineStyle_c",))


@cls("uoJournal_c")
def journal(r):
    r.cstr(); r.raw(47); r.cstr(); r.raw(2); r.cstr()
    if r.u16():                          # dimensions changed last (moRecentDimData_c), each with all its settings; they end
        r.raw(len(r.d) - r.p)            # the stream and nothing drawn is in them
        return
    r.cstr(); r.raw(154 + r.s24)


@cls("moExtObject_c")
def ext_object(r):
    """grammar.py's layout; a part object written inside a moFR_c stops 4 bytes earlier (they are moFR_c's)."""
    in_fr = len(r.owner) > 1 and r.objects[r.owner[-2]][0] == "moFR_c"
    path = r.ptr(); title = r.ptr()      # path, name (moCStringHandle_c)
    kind = r.u16(); r.u8(); r.u32()      # kind (2 part, 4 this drawing), time
    if not hasattr(r, "ext"): r.ext = []
    r.ext.append((r.owner[-1], kind, path and path[1], title and title[1]))
    r.cstr(); r.cstr(); r.cstr()
    r.raw(2); r.u32(); r.u32()
    if kind in (2, 3):                   # 3: an assembly (ann-ladder RT1), same layout as a part
        r.u32(); r.u32(); r.cstr(); r.raw(12 + r.s24)
        # a last u32 (seen 0x67) on a part that is not followed by another part; a drawing that holds views of
        # two parts writes the first part's list entry without it, and the next u16 is then the next part's tag
        if not in_fr and not grammar_more._part_tag_next(r):
            r.raw(4)
    elif kind == 4 and not in_fr:
        r.u32(); r.u32(); r.cstr(); r.raw(13)
        r.raw(41 + r.s24); r.ptr(); r.raw(3)     # list (suObList, empty in measured drawings)
    elif kind == 4:                      # this drawing, inside a moFR_c (an assembly view under a BOM table,
        r.u32(); r.u32(); r.cstr(); r.raw(12 + r.s24)   # ann-ladder RT1-A07)
    else:
        raise_unknown(r, "moExtObject_c kind %d" % kind)


@cls("moCompDetailCircle_c")
def comp_detail_circle(r):
    """A detail view's own record of its circle: a unit, settings."""
    r.ptr(want=("moUnitComponent_c",)); r.raw(81 + r.s24)


def _sketch_records(r, body, handle_at=None):
    for _ in range(r.u32()):
        r.raw(6); r.u32(); r.raw(35)         # separator, entity id, entity settings
        if r.ptr():                          # the entity's model reference (NULL for drawn entities)
            r.note("sketch_reference")
        r.note({95: "sketch_point", 45: "sketch_line", 65: "sketch_arc"}[body])
        if handle_at is None:
            r.raw(body)
        else:                                # a point: up to two entities that end in it
            r.raw(handle_at)
            for _ in range(2): r.ptr(want=("sgPointHandle", "sgLineHandle", "sgArcHandle", "sgSplineHandle", "sgEllipseHandle"))
            r.raw(body - handle_at - 4)


def _inside(r, *names):
    return any(r.objects[o][0] in names for o in r.owner[:-1])


def _in_hole_table(r):
    """In a dimension of a hole table: the place of a hole (moHoleTableData_c)."""
    return _inside(r, "moHoleTableData_c") and _inside(r, "ParallelPlaneDistanceDim_c", "moFeatureDimHandle_c")


@cls("moReferenceChain_c")
def reference_chain(r):
    """grammar.py's layout; inside a section view's assembly 12 more bytes follow (a u32, a CString, a u32)."""
    r.ptr(); r.ptr(want=("moExtFeatureList_c",))
    if _inside(r, *CUT_ASSEMBLIES):
        r.u32(); r.cstr(); r.u32()


@cls("moFromEndSpec_c")
def from_end_spec(r):
    r.raw(63 + r.s24)


@cls("moSectionPartViewData_c")
def section_part_view_data(r):
    """A section view's data in a view of a part: the part with the cut (its whole model, left out: resync.CUT_PART), then
    the record of the cutting line. A broken-out section has the part alone."""
    x = r.ptr(want=("moBreakoutSectionPart_c", "moSectionPart_c"))
    if x and r.objects[x[1]][0] == "moSectionPart_c":
        r.ptr(want=("moCompSectionLine_c",))


@cls("moSectionAssemblyViewData_c")
def section_view_data(r):
    """A section view's data: its assembly (the part with the cut), then its own record of the cutting line."""
    r.ptr(want=CUT_ASSEMBLIES)
    r.ptr(want=("moCompSectionLine_c",))


@cls("moSectionAssem_c", "moBreakoutSectionAssem_c")
def section_assem(r):
    """The section view's assembly, laid out like the drawing document itself (moDrawing_c): 8 bytes, its
    header (150 bytes of settings), name, visual properties, a NULL, its unit, 4 NULLs, its plane data and
    90 bytes, its features (planes, origin, the part reference, the cut), relations and settings, named
    views, 21 bytes, its lights, 8 bytes, its sketch block manager, 15 NULL pointers, an object list, 4 bytes,
    two CStrings, 32 bytes, its timings."""
    r.raw(8)
    r.ptr(want=("moHeader_c",))
    r.ptr(want=("moNodeName_c",))
    r.ptr(want=("moVisualProperties_c",))
    r.ptr()
    r.ptr(want=("moUnitComponent_c",))
    for _ in range(4):
        r.ptr()
    r.ptr(want=("moTransRefPlaneData_c",)); r.raw(90)
    for _ in range(r.u16()):
        r.ptr()
    r.ptr(want=("moRelMgr_c",))
    r.ptr(want=("suObList",))
    while r.is_tag(r.p) and r.classes.get(r.peek16() & 0x7fff) == "moView_c" \
            or r.d[r.p:r.p + 2] == b"\xff\xff" and r.d[r.p + 6:r.p + 14] == b"moView_c":
        r.ptr(want=("moView_c",))
    r.raw(21)
    for _ in range(r.u16()):
        r.ptr(want=("moAmbientLight_c", "moDirectionLight_c"))
    r.raw(8)
    if not r.ptr(want=("moSketchBlockMgr_c",)):
        block_list(r)
    for _ in range(15):
        r.ptr()
    r.ptr(want=("suObList",))
    r.raw(4); r.cstr(); r.cstr(); r.raw(28 + r.s24)
    r.ptr(want=("moAssemblyTimings_c",))


def _in_a_number(r):
    """The two bytes here are inside a stored length or angle: one with a round value, in metres, inches, degrees or
    radians, or what follows can't be units (they start with a small number, the kind of unit)."""
    if struct.unpack_from("<I", r.d, r.p + 2)[0] > 0xffff:
        return True
    for k in range(1, 7):
        v = struct.unpack_from("<d", r.d, r.p - k)[0]
        if 1e-6 < abs(v) < 1e4 and any(abs(x - round(x, 6)) < 1e-9 for x in (v, v / .0254, math.degrees(v), v / math.pi)):
            return True
    return False


@cls("moRelMgr_c")
def rel_mgr(r):
    """The relations and the document's settings, up to the next object (grammar.py's way): only its units are objects."""
    while True:
        a = r.p; r.skip_to_tag(1 << 16); r.skipped.append((a, r.p))
        new = r.peek16() == 0xFFFF
        name = r.d[r.p + 6:r.p + 6 + r.peek16(4)].decode("ascii", "replace") if new else r.classes.get(r.peek16() & 0x7FFF)
        if name == "suObList":
            return
        if name in grammar.UNITS and (new or not _in_a_number(r)):
            r.ptr()
        else:
            r.p += 1


@cls("moVisualProperties_c")
def visual_properties(r):
    r.raw(152 + r.s24)


_models = grammar.G["moDrwCompPropMgr_c"]
@cls("moDrwCompPropMgr_c")
def models(r):
    """The models of the drawing; one without a model ends with 24 bytes more."""
    none = struct.unpack_from("<I", r.d, r.p + 2)[0] == 0
    _models(r)
    if none:
        r.raw(24)


@cls("moReferenceModel_c")
def reference_model(r):
    """grammar.py's layout, with its 8 bytes before the title split: a pointer, 2 bytes, a u32, then the
    names. The last name is "<title>$$0"; a section view adds its cut assembly's ("...-1$-1") before it, each
    such name followed by a u32.
    A drawing with views of two models (SOLIDWORKS witness-03 W08/W09) chains the second model at that
    pointer: the second model is written there in full but without its 16-byte tail, and the first model
    then goes straight on to its names (no 2 bytes, no u32)."""
    nested = len(r.owner) > 1 and r.objects[r.owner[-2]][0] == "moReferenceModel_c"
    r.ref_models = getattr(r, "ref_models", 0) + 1
    r.raw(18); r.cstr(); r.raw(55); r.cstr()
    r.raw(100); r.ptr()
    r.raw(8); r.cstr()
    r.raw(68); r.ptr()
    r.raw(4); r.cstr(); r.cstr(); r.raw(40)
    r.ptr(want=("suObArray",))
    t = r.peek16()
    names = 1
    if t == 0xffff and r.d[r.p + 6:r.p + 24] == b"moReferenceModel_c" or \
            t & 0x8000 and r.classes.get(t & 0x7fff) == "moReferenceModel_c":
        r.ptr(want=("moReferenceModel_c",))
        if r.d[r.p:r.p + 3] != b"\xff\xfe\xff":
            names = False                # the same assembly in a second configuration (alternate position view,
                                         # W60/W61): the chained model holds the names and entries; this one
                                         # has only its tail
    else:
        # u32: hole wizard groups, 0 in parts; an assembly (ann-ladder RT1) has 1: its "<title>$$0" name and a
        # list of (u32 id, moHoleWizardInfo_c)
        if t == 0:                       # parts: none (read as before: a NULL pointer and 2 bytes)
            r.ptr(); groups = r.u16() << 16
        else:
            groups = r.u32()
        for _ in range(groups):
            r.cstr()
            for _ in range(r.u32()):
                r.u32(); r.ptr(want=("moHoleWizardInfo_c",))
        names = r.u32()                  # 1 (2 with a section view's cut name), 0 or 2 on two-model drawings
        if names == 0 and r.d[r.p:r.p + 3] != b"\xff\xfe\xff":
            names = None                 # no names at all: SOLIDWORKS saved the drawing with the model not
                                         # loaded (drw-e2e-10 resaves); the model entries follow at once
    done = 0
    for _ in range(256 if names is not None and names is not False else 0):
        if grammar_more.ALT_RESAVE and r.d[r.p:r.p + 3] == b"\xff\xfe\xff" and r.d[r.p + 3] < 0xff:
            n = r.d[r.p + 3]
            here = bytes(r.d[r.p + 4:r.p + 4 + 2 * n]).decode("utf-16-le", "replace")
            if re.search(r"\$\$[1-9]\d*$", here):
                r.cstr()                 # SOLIDWORKS's re-save of an alternate position drawing (drwaltpos-w01
                break                    # W00/W64-W66): no empty "<title>$$0" block, "<title>$$1" comes first
        name = r.cstr(); done += 1
        if name.endswith("$$0"):
            break
        n = r.u32()
        if n and r.d[r.p:r.p + 3] == b"\xff\xfe\xff":
            for _ in range(n):
                _model_entry(r)
            if r.d[r.p:r.p + 3] != b"\xff\xfe\xff":
                names = False
                break                    # nothing refers to the model itself: no "<title>$$0" name
        elif r.is_tag(r.p):              # a broken-out section's cut part (W23/W24): per name, records of
            q = grammar_more._next_name(r, name, tail=True)   # classes its part model declared; read by their tags
            grammar_more.opaque(r, q)
            if r.d[q:q + 3] != b"\xff\xfe\xff":
                break                    # SOLIDWORKS's re-save (drwbo-e2e-01): no "<title>$$0" name after them
    else:
        if names is not None and names is not False:
            raise_unknown(r, "moReferenceModel_c names without <title>$$0")
    r.note("model_entries")
    while names is not False:
        for _ in range(r.u32()):
            _model_entry(r)
        while names and done < names and r.d[r.p:r.p + 3] == b"\xff\xfe\xff" and _peek_cstr(r).endswith("$-1"):
            r.cstr(); done += 1          # a section view's cut assembly, listed after the model
            for _ in range(r.u32()):
                _model_entry(r)
        # an assembly shown in a second configuration (an alternate position view, drw-witness-10b W60/W61)
        # has one more block: "<title>$$1", then its own entries (the "$$0" block is then empty)
        if r.d[r.p:r.p + 3] != b"\xff\xfe\xff":
            break
        n = r.d[r.p + 3]
        nxt = bytes(r.d[r.p + 4:r.p + 4 + 2 * n]).decode("utf-16-le", "replace") if n < 0xff else ""
        if not re.search(r"\$\$[1-9]\d*$", nxt):
            break
        r.cstr()
    if not nested and names is None:     # model not loaded (drw-e2e-10): 2 bytes, then the 10 (6 bytes in all
        r.raw(2); r.raw(10)              # after the names count, where a loaded model has 10)
    elif not nested:                     # 16 bytes in parts: 4, a u16 count (0) of (CString, CString)
        r.raw(4)                         # pairs (an assembly, ann-ladder RT1: 1, "rt1" "xmlstream-2"), 10
        for _ in range(r.u16()):
            r.cstr(); r.cstr()
        r.raw(10)


def _model_entry(r):
    """An edge or face of the model that something in the drawing refers to: the component's name, an id, the reference."""
    r.cstr(); r.u32(); r.ptr(want=("moEdgeRef_c",))
    r.raw(14)


def _peek_cstr(r):
    p = r.p
    try:
        return r.cstr()
    finally:
        r.p = p


@cls("moExtFeature_c")
def ext_feature(r):
    """grammar.py's layout. An assembly component (ann-ladder RT1: "RtBracket-1") has no model reference;
    a u32 (-1) follows then."""
    r.ptr(); r.ptr()                     # document path and title handles
    r.u16(); r.u8(); r.u32(); r.cstr(); r.cstr(); r.cstr(); r.u8(); r.cstr(); r.raw(9)
    r.ptr(want=("moCStringHandle_c",))   # instance name
    x = r.ptr()                          # the model reference (moReferenceInternal_c)
    if x and x[0] == "obj" and r.objects[x[1]][0] == "moReferenceEmbedded_c":
        r.ptr(want=CUT_ASSEMBLIES); r.u32()       # the part inside a section view's assembly
    elif x is None:
        r.u32()


@cls("moExtFeatureList_c")
def ext_feature_list(r):
    """grammar.py's layout. A path through an assembly may end with a u32 (1, 2, 10, 19, 95 seen), a CString
    (empty) and a u32 (-1) (ann-ladder RT1)."""
    n = r.u16(); r.u16()
    # an item's model reference may itself write the following component features (ann-ladder RT1-A04, a
    # note on a component's edge); they count as items, and the list then has no tail
    done = 0
    while done < n:
        before = sum(1 for c, _o in r.objects.values() if c == "moExtFeature_c")
        refs_before = getattr(r, "listed_refs", 0)
        got = r.ptr(want=("moExtFeature_c",))
        made = sum(1 for c, _o in r.objects.values() if c == "moExtFeature_c") - before
        listed = getattr(r, "listed_refs", 0) - refs_before   # the following items, listed as references
        done += max(1, made + listed)                          # by the item's model reference (RT1-A08)
    if done != n:
        raise_unknown(r, "moExtFeatureList_c of %d holding %d features" % (n, done))
    # the tail (u32, CString, u32) follows paths through an assembly; it is absent in parts and when the
    # model reference written inside the list already ended with it (moReferenceInternal_c's own tail)
    # (inside a section view's assembly the same 12 bytes are moReferenceChain_c's)
    if r.d[r.p + 4:r.p + 7] == b"\xff\xfe\xff" and not _inside(r, *CUT_ASSEMBLIES):
        r.u32(); r.cstr(); r.u32()


@cls("moCompGtol_c")
def comp_gtol(r):
    """A GD&T frame's component (ann-ladder A06): as moCompNote_c, 82 bytes, then its data."""
    r.raw(78 + r.s24); r.ptr(want=("moGtolData_c",))


@cls("moSFSymbol_c")
def sf_symbol(r):
    """grammar_more.py's layout, on any kind of model point."""
    r.ptr(want=("moNodeName_c",)); own_points(r)
    r.raw(8)
    for _ in range(10):
        r.cstr()
    r.u32(); r.cstr(); r.raw(213 + r.s24)
    attach_points(r, 16)
    r.raw(2); r.raw(24 * r.u32())        # the points of its leader
    r.raw(37); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))


@cls("moDatumTag_c")
def datum_tag(r):
    """grammar_more.py's layout, on any kind of model point."""
    r.ptr(want=("moNodeName_c",)); own_points(r)
    r.raw(34); r.ptr(want=("moGenericText_c",))
    r.raw(142); r.ptr(want=("moAttachPointData_c",))
    r.raw(215); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))


@cls("moGtolData_c")
def gtol_data(r):
    """grammar_more.py's layout, on any kind of model point and with letters of its own."""
    r.ptr(want=("moNodeName_c",)); own_points(r)
    r.cstr(); r.raw(28); r.ptr(want=("utCharFormat_c",)); r.raw(94 + r.s24)
    for _ in range(r.u32()):             # frames (rows)
        r.ptr(want=("moGtolFrame_c",))
    r.raw(30); r.cstr(); r.cstr(); r.cstr(); r.cstr()
    r.raw(1); r.cstr(); r.cstr()
    r.raw(92); r.ptr(want=("moAttachPointData_c",))
    r.raw(42); r.raw(48 * r.u32())       # 48 bytes per item
    r.raw(120); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))


@cls("utCharFormat_c")
def char_format(r):
    r.cstr(); r.raw(64 + r.s24)                  # font name, size, weight, ...


@cls("moCompFeature_c", "moCompBomFeature_c", "moCompWeldTabFeature_c")
def comp_table_feature(r):
    """A table's feature record: its unit, then settings (85 bytes; a BOM 14 more)."""
    x = r.ptr(want=("moUnitComponent_c", "moChainComponent_c"))
    if x and r.objects[x[1]][0] == "moChainComponent_c":     # a bend: its feature in the part
        r.raw(8)
        return
    r.raw(r.s24 + (81 if r.objects[r.owner[-1]][0] == "moCompFeature_c" else 95))


@cls("moCompNote_c")
def comp_note_more(r):
    """grammar.py's layout; a balloon's note holds its balloon data."""
    r.raw(78 + r.s24); r.ptr(want=("moNoteData_c", "moBalloonNoteData_c"))

@cls("moDrSheet", "moDrTemplate")
def sheet(r):
    """grammar.py's layout; a sheet format (moDrTemplate) holds its .drt name, may lack the extents and ends with the
    map index of its BOM anchor (moBomTemplate_c) as a plain u32."""
    r.ptr(want=("moNodeName_c",))
    r.u16()
    r.note("sheet_count")
    for _ in range(r.u16()):
        r.ptr()
    r.note("sheet_features_end")
    r.raw(47); r.cstr(); r.note("sheet_setup"); r.raw(103); r.ptr()
    r.raw(5); r.cstr(); r.raw(2)
    r.ptr(want=("suObList",))
    if r.u8(): r.raw(34)
    r.ptr()
    form = r.objects[r.owner[-1]][0] == "moDrTemplate"
    r.raw(5)
    if form and r.d[r.p:r.p + 3] != b"\xff\xfe\xff":
        r.raw(4)
    r.cstr(); r.raw(74)
    if form:
        r.note(grammar_more.INDEX_NOTE, r.p); r.u32()   # the sheet's BOM anchor (moBomTemplate_c)
        r.raw(2)
    elif not r.is_tag(r.p):
        r.raw(24)


def _handles(r, n):
    for _ in range(n):
        r.ptr(want=HANDLES)

HANDLES = ("sgLineHandle", "sgPointHandle", "sgArcHandle", "sgSplineHandle", "sgEllipseHandle", "sgEntHandle")


def _relation_base(r):
    """id, settings; type u32 at +20; 32 bytes"""
    b = r.raw(32)
    return struct.unpack_from("<I2H", b, 20)

@cls("sgPntPntDist", "sgPntPntVertDist", "sgPntPntHorDist", "sgLLDist", "sgLPDist", "sgPntLineDist", "sgAnglDim")
def pnt_pnt_dist(r):
    r.raw(4); sketch_param(r); _relation_base(r); _handles(r, 2); r.raw(34)

@cls("sgValG3Dim")
def val_g3_dim(r):
    """An angle between two lines (three points)."""
    r.raw(4); sketch_param(r); _relation_base(r); _handles(r, 3); r.raw(2)

@cls("sgSkOffsetDim")
def sk_offset_dim(r):
    r.raw(4); sketch_param(r); _relation_base(r); r.raw(4)

def sketch_param(r):
    r.in_sketch_param = True
    r.ptr(want=("moLengthParameter_c", "moAngleParameter_c"))

@cls("moLengthParameter_c", "moAngleParameter_c")
def length_parameter(r):
    if getattr(r, "in_sketch_param", False):
        r.in_sketch_param = False
        r.node_without_parent = True
        r.ptr(want=("moNodeName_c",)); r.f64()
        r.raw(1); r.ptr(want=("moDimTolerance_c",))
        return
    if _inside(r, "moExternDimHandle_c"):
        r.node_without_parent = True
        if not r.ptr(want=("moNodeName_c",)):        # one without a name
            r.node_without_parent = False
            r.raw(16); r.cstr(); r.u16()
        r.f64(); r.raw(1); r.ptr(want=("moDimTolerance_c",))
        return
    angle = r.objects[r.owner[-1]][0] == "moAngleParameter_c"
    if _inside(r, *CUT_ASSEMBLIES):
        r.node_without_parent = True
        r.ptr(want=("moNodeName_c",)); r.f64(); r.raw(91 if angle else 89)
        return
    r.node_without_parent = True
    named = r.ptr(want=("moNodeName_c",))
    if not named:                        # the length of a chamfer dimension has no name
        r.node_without_parent = False
        r.raw(16); r.cstr(); r.raw(2)
    r.f64()
    if named and not grammar_dims._tolerance_tag(r) and struct.unpack_from("<I", r.d, r.p + 3)[0] == 0xFFFFFFFF:
        grammar_dims._parameter_tail(r)
        return
    # a reference length: its frame, one or two directions, its planes
    r.raw(1); r.ptr(want=("moDimTolerance_c",))
    if named and struct.unpack_from("<I", r.d, r.p)[0] == 0xFFFFFFFF:       # a driving one with a tolerance
        at = r.d.find(b"\xff\xfe\xff", r.p, r.p + 2000)
        while at > 0 and r.d[at - 9:at] != grammar_dims._PARAM_NAME_LEAD:
            at = r.d.find(b"\xff\xfe\xff", at + 1, r.p + 2000)
        if at > 0:
            r.p = at; r.cstr()
            return
    r.raw(20)
    grammar.xform(r)
    if angle:
        r.raw(29)
        return
    r.raw(2); r.f64(3)
    if r.u8(): r.f64(3)
    planes = [r.ptr(want=("moDimPlaneEntTag_c", "moDrViewTag_c")) for _ in range(r.u32())]
    r.raw(20 if planes == [None] or _in_hole_table(r) else 22)

def _sketch_splines(r):
    for _ in range(r.u32()):
        r.raw(6); r.u32(); r.raw(35)
        if r.ptr():
            r.note("sketch_reference")
        r.note("sketch_spline"); r.raw(49)
        r.ptr(want=("cptsSplineList_c", "modifSplineList_c"))


def _sketch_hatches(r):
    """Areas hatched in the sketch: the lines round them, the pattern, the filled area."""
    for _ in range(r.u32()):
        r.raw(4); r.u32(); r.raw(35)
        if r.ptr():
            r.note("sketch_reference")
        r.note("sketch_hatch"); r.raw(27)
        n = r.u32(); r.raw(4 + 8 * n + 8)
        r.ptr(want=("gcXhatch_c",)); r.ptr(want=("skHatchData_c",)); r.raw(10)


@cls("gcXhatch_c")
def sketch_hatch(r):
    r.cstr(); r.raw(40)


@cls("skHatchData_c")
def sketch_hatch_area(r):
    r.raw(12); r.raw(24 * r.u32()); r.raw(1); r.raw(r.u32())


@cls("cptsSplineList_c", "modifSplineList_c")
def spline_points(r):
    """A spline of a sketch: its ends or the points it goes through, knots, control points, its range, for each of those
    points the parameter, two numbers and x, y, and the curve as a part when it comes from the model."""
    _handles(r, r.u16()); r.raw(86)
    r.note("spline_knots"); r.raw(8 * r.u32())
    r.note("spline_poles"); r.raw(24 * r.u32())
    r.raw(4); through = r.u32(); r.raw(8 * r.u32())
    r.raw(30 * through)
    r.raw(4); r.raw(24 * r.u32())
    if r.u8():
        r.raw(2); r.raw(r.u32()); r.raw(4)
    else:
        r.raw(3)


@cls("sgSketch")
def sketch(r):
    recs = _sketch_records
    r.note("sketch_points"); recs(r, 95, handle_at=49)
    r.note("sketch_lines"); recs(r, 45)
    for what in ("third", "fourth", None, "sixth", "seventh", "spline", "ninth", "tenth", "eleventh", "twelfth", "thirteenth"):
        if what is None:
            recs(r, 65)
        elif what == "spline":
            _sketch_splines(r)
        elif what == "fourth":
            _sketch_hatches(r)
        elif r.u32():
            raise_unknown(r, "sgSketch with entities in its %s list" % what)
    for k in range(16, 20):
        for _ in range(r.u16()):
            r.dim_list = k
            r.ptr()
    r.note("sketch_relations")
    for _ in range(r.u16()):
        r.raw(42); _handles(r, 1)
    for _ in range(r.u16()):
        r.raw(42); _handles(r, 2)
        r.raw(4); r.ptr(want=("suObArray",)); r.raw(34)         # where on a spline a point lies
    for _ in range(r.u16()):
        r.raw(42); _handles(r, 3); r.raw(6)
    if r.u16(): raise_unknown(r, "sgSketch relation list 3")
    for _ in range(r.u16()):
        r.raw(50); _handles(r, 2); r.raw(22)
    for _ in range(r.u16()):
        r.raw(42); _handles(r, 2); r.raw(60)
    for _ in range(r.u16()):             # a place and what holds it there: two lines, an arc, a point
        r.raw(46); _handles(r, 7); r.raw(8)
    for _ in range(r.u16()):
        r.raw(42); _handles(r, 2); r.raw(60)
    r.ptr(want=("suObList",))            # its displayed dimensions
    r.note("sketch_next_ids", r.p + 18)
    r.raw(6)
    for _ in range(r.u16()):             # offset chains
        n = r.u32()
        if not n and not any(r.d[r.p:r.p + 10]):
            r.raw(10); continue          # one that was deleted
        r.raw(4 * n); r.raw(64)
        if r.u16() != 2: raise_unknown(r, "sgSketch offset chain")
        r.raw(18 if r.ptr(want=("sgPGMProfileData_c",)) else 8)
    r.raw(80); r.cstr()
    r.note("sketch_edit_count", r.p + 42)
    r.raw(78)
    r.ptr(want=("suObList",))            # its regions
    r.raw(2)
    for _ in range(r.u32()):
        r.u32(); r.ptr(want=("sgBlock",))
    r.raw(24)
    if r.objects[r.owner[-2]][0] in ("moSkDimHandleValG2_c", "moSketchAttachPoint_c"):
        return                           # (written with the first of its feature's dimensions, or of its leaders)
    r.raw(29); r.ptr(want=HANDLES)


@cls("sgBlock")
def placed_block(r):
    """Where a block of the sketch is: its number, settings, at byte 72 three axes of three numbers, 8 bytes, x, y, z and the
    scale, then the box round it."""
    r.note("placed_block"); r.raw(276)


@cls("moSketchRegion_c")
def sketch_region(r):
    r.ptr(want=("suObList",))            # the lines around it


@cls("sgDimEntityHelpData_c")
def spline_place(r):
    r.raw(18)


@cls("sgLineHandle", "sgPointHandle", "sgArcHandle", "sgSplineHandle")
def sketch_handle(r):
    if r.u16() == 0x777f:
        r.raw(4)
    r.raw(8)

@cls("moTextDataCustomProperty_c")
def text_data_custom_property(r):
    r.raw(40); r.cstr(); r.cstr()
    r.ptr(want=("moGenTextDataList_c",))
    r.cstr(); r.cstr()

@cls("moGenTextDataList_c")
def gen_text_data_list(r):
    r.ptr(want=("suObArray",))
    r.raw(40)
    if r.objects[r.owner[-2]][0] not in ("moTextDataLabel_c", "moTextDataCustomProperty_c", "moTextDataZone_c"):
        r.ptr()


@cls("moCompRefPlane_c")
def comp_ref_plane(r):
    """The drawing's own plane, or a plane of the model (its component, its id and a stamp)."""
    x = r.ptr(want=("moUnitComponent_c", "moChainComponent_c"))
    if x and r.objects[x[1]][0] == "moChainComponent_c":
        r.raw(8)
        return
    r.raw(81 + r.s24); r.ptr()
    r.raw(4); grammar.xform(r); r.u8()
    if r.u16(): grammar.xform(r); r.u8()
    r.raw(28)


@cls("sgPGMProfileData_c")
def pgm_profile_data(r):
    for _ in range(r.u16()): r.ptr(want=("sgPGMLoopOffsetData_c",))

@cls("sgPGMLoopOffsetData_c")
def pgm_loop_offset(r):
    r.raw(8)
    for _ in range(r.u16()): r.ptr(want=("sgPGMLoopOffsetEdgeData_c",))

@cls("sgPGMLoopOffsetEdgeData_c")
def pgm_loop_offset_edge(r):
    r.raw(4)

@cls("moDensityUnits_c")
def density_units(r):
    r.raw(66)
    if r.u8(): r.ptr(want=("moLengthUserUnits_c",))
    r.raw(6)

@cls("su_CMapStringToString")
def map_string_string(r):
    for _ in range(r.u16()): r.cstr(); r.cstr()

@cls("su_CMapStringToInt")
def map_string_int(r):
    for _ in range(r.u16()): r.cstr(); r.u32()

_fav = grammar.G["moFavoriteHandle_c"]
@cls("moFavoriteHandle_c")
def favorite_handle(r):
    if r.d[r.p:r.p + 4] == b"\2\0\0\0":
        r.raw(54); r.ptr(want=("su_CMapStringToInt",)); return
    _fav(r)

def name_or_none(r):
    """An object's name with its folder; one without a name has the rest of that record in place."""
    if not r.ptr(want=("moNodeName_c",)):
        r.raw(16); r.cstr(); r.u16(); r.ptr()


@cls("moNoteData_c")
def note_data(r):
    name_or_none(r)
    n = own_points(r)
    r.ptr(want=("moGenericText_c",))
    r.raw(4); attach_points(r, 16 if n > 1 else 18)
    r.raw(46); r.ptr(want=("suHyperlink_c",))
    r.cstr(); r.cstr(); r.cstr()
    r.ptr(want=("su_CMapStringToString",)); r.raw(24); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))
    if any(r.objects[o][0] == "moDisplayAssocNote_c" for o in r.owner):
        r.ptr(); r.cstr(); r.raw(4)
        for _ in range(15):
            r.cstr()


@cls("moTextDataSymbol_c")
def text_data_symbol(r):
    r.raw(36); r.cstr(); r.cstr(); r.raw(56)

@cls("moDetailFolder_c")
def detail_folder(r):
    name_or_none(r)                                  # (a sketch block's has none)
    r.raw(51); r.cstr(); r.raw(64)
    for _ in range(r.u16()):
        r.ptr()
    parent = r.objects[r.owner[-2]][0] if len(r.owner) > 1 else None
    if parent in ("moDrSheet", "moDrTemplate"):
        r.raw(76); grammar_more._lists(r, 17)
    elif parent in ("moAbsoluteView", "moUnfoldedView", "moDetailView", "moSectionAssemView", "moSectionPartView",
                    "moAuxiliaryView", "moOverlayView"):
        grammar_more._lists(r, 15)
        empty = r.peek16() == 0
        grammar_more._lists(r, 1)        # model geometry; without any the folder ends as a sheet's does
        if empty:
            r.raw(44); grammar_more._lists(r, 11)
            if r.u16():
                _thread_lines(r)
            grammar_more._lists(r, 5)
    elif parent == "moSketchBlockDef_c":
        grammar_more._lists(r, 16)
    else:
        raise_unknown(r, "moDetailFolder_c under %s" % parent)


def _thread_lines(r):
    """The lines of cosmetic threads kept with their view (seen for threads in parts of an assembly): the shown edges,
    then four groups by the kind of line, each with the thread it belongs to."""
    r.raw(10); r.raw(32); r.raw(16)
    _polylines(r)
    r.raw(50)
    for _ in range(4):
        for _ in range(r.u32()):
            r.ptr(want=("moDisplayCThread_c",))
        _polylines(r)
    r.raw(24)


def _polylines(r):
    """A counted list: a number, the kind of line, the points, the arc they are of (12 doubles), settings."""
    for _ in range(r.u32()):
        r.raw(12); r.raw(24 * r.u32()); r.raw(1)
        if r.u32():
            r.raw(8 * r.u32())
        r.raw(52)


@cls("moTextDataZone_c")
def text_data_zone(r):
    r.raw(40); r.cstr(); r.cstr()
    r.ptr(want=("moGenTextDataList_c",)); r.raw(4)

@cls("moTextDataFont_c")
def text_data_font(r):
    r.raw(8)
    for _ in range(5): r.cstr()
    r.raw(36)


def attach_points(r, short=18):
    """A counted list of attach points. The last one's 327 bytes that follow are the annotation's own (the older
    grammar counts them to the point, and the writers rely on that size), so they are there without a point too."""
    n = r.u16()
    if not n: r.raw(327); return
    keep = getattr(r, "attach_short", False)
    for i in range(n):
        r.attach_short = short if i < n - 1 else False
        r.ptr(want=("moAttachPointData_c",))
    r.attach_short = keep

@cls("moAttachPointData_c")
def attach_point_data(r):
    short = getattr(r, "attach_short", False)
    r.raw(48); r.ptr(); r.raw(short or 345)


@cls("moGeneralTableAnchor_c", "moBomTemplate_c", "moHoleTableAnchor_c", "moRevisionTableAnchor_c", "moWeldmentTableAnchor_c",
     "moWeldTableAnchor_c", "moBendTableAnchor_c", "moPunchTableAnchor_c")
def table_anchor(r):
    r.ptr(want=("moNodeName_c",)); r.raw(51); r.cstr(); r.raw(68)
    r.raw(24)                            # where the anchor stands (metres, sheet)


@cls("suHyperlink_c")
def hyperlink(r):
    r.cstr()


def _sketch_ids(r):
    """A counted list of sketch entity ids (u16 id, i32 -1, u32 0)."""
    r.raw(10 * r.u32())

@cls("moEditBorderFeature_c")
def edit_border(r):
    """The sheet border made by Automatic Border: its lines, zone lines, margins, text format, center marks."""
    feature_base(r); r.raw(2)
    for _ in range(4): _sketch_ids(r)
    r.raw(4 + 32 + 44); r.ptr(want=("utCharFormat_c",)); r.raw(12)
    for _ in range(4):
        r.raw(4); _sketch_ids(r)


@cls("moExplId_c")
def exploded_id(r):
    """The exploded view that a view shows."""
    r.cstr(); r.u32()


@cls("moDVAlign_c")
def dv_align(r):
    r.ptr()                              # parent view, or NULL
    f = r.u8()
    if f not in (0, 1): raise_unknown(r, "moDVAlign_c flag %d" % f)
    r.raw(24 * f)


@cls("moReferenceInternal_c", "moReferenceEmbedded_c")
def reference_internal(r):
    """grammar_more's layout. When the external feature is written here for the first time (a view whose model geometry is
    not in the file, or inside a section view's assembly) the short tail follows."""
    feature_base(r)
    r.raw(33); f = r.u8()
    if f not in (0, 1): raise_unknown(r, "moReferenceInternal_c box flag %d" % f)
    r.raw(80 * f); r.ptr()
    r.raw(8); r.cstr()
    r.raw(68); x = r.ptr()
    if (x and x[0] == "obj") or r.objects[r.owner[-1]][0] == "moReferenceEmbedded_c":
        r.raw(8 if x and x[0] == "obj" else 4); r.cstr(); r.cstr(); r.raw(40)
        return
    r.raw(4); r.cstr(); r.cstr(); r.raw(44)
    while grammar_more._tag_class(r) == "moExtFeature_c" and r.peek16() not in r.owner:
        if r.ptr(want=("moExtFeature_c",))[0] == "ref":
            r.listed_refs = getattr(r, "listed_refs", 0) + 1
    r.raw(4); r.cstr(); r.raw(4)


# ---- references to model edges, faces and vertices ----
#
# A reference holds a counted list of surface id representations (u32 count at +8, NULL entries included). The older
# grammar read them as a chain through a "next" pointer, which only fits a list that ends with one NULL.

def _id_reps(r, tail):
    b = r.raw(38)
    for _ in range(struct.unpack_from("<I", b, 8)[0]):
        r.ptr(want=ID_REPS)
    r.raw(tail)

@cls("moEdgeRef_c", "moVertexRef_c", "moSilhEdgeRef_c", "moSilhVertexRef_c")
def edge_ref(r):
    _id_reps(r, 2)

@cls("moFaceRef_c")
def face_ref(r):
    _id_reps(r, 0)

@cls("moFR_c")
def fr(r):
    """The part, the feature id, its time stamp; in most representations the entity id follows, which the older grammar
    counts to this object."""
    r.ptr(want=("moExtObject_c",))
    r.raw(8 if getattr(r, "fr_short", False) else 12)

def _rep_head(r, short=False):
    r.u16()
    keep = getattr(r, "fr_short", False)
    r.fr_short = short
    r.ptr(want=("moFR_c",))
    r.fr_short = keep

@cls("moFromSktEntSurfIdRep_c", "moSimpleSurfIdRep_c", "moFilletSurfIdRep_c", "moThinOffsetSurfIdRep_c")
def rep_entity(r):
    _rep_head(r)

@cls("moEndFaceSurfIdRep_c", "moSweepSideSurfIdRep_c", "moWzdHoleSurfIdRep_c",
     "moUnBendSurfIdRep_c", "moBendEndSurfIdRep_c", "moRadiateSurfIdRep_c", "moThinClosingSurfIdRep_c")
def rep_end_face(r):
    _rep_head(r); r.raw(4)

@cls("moFromSktEnt3IntSurfIdRep_c", "moEndFace3IntSurfIdRep_c", "moSideFace3IntSurfIdRep_c")
def rep_3int(r):
    _rep_head(r); r.raw(8)

@cls("moShellSurfIdRep_c", "moMirPatternSurfIdRep_c", "moIndirectSurfIdRep_c")
def rep_of_rep(r):
    _rep_head(r, True); r.ptr(want=ID_REPS)

@cls("moCirPatternSurfIdRep_c", "moDerivedSurfIdRep_c")
def rep_cir_pattern(r):
    _rep_head(r, True); r.ptr(want=ID_REPS); r.raw(4)

@cls("moCirPatternSurfIdRep2_c", "moLPatternSurfIdRep_c")
def rep_cir_pattern2(r):
    """A linear pattern has the copy's number in each direction."""
    _rep_head(r, True); r.ptr(want=ID_REPS); r.raw(8)

@cls("moSurfaceIdRep_c")
def rep_feature(r):
    """Any face of a feature."""
    _rep_head(r, True)

ID_REPS = ("moSurfaceIdRep_c", "moCirPatternSurfIdRep2_c", "moFromSktEntSurfIdRep_c", "moSimpleSurfIdRep_c", "moFilletSurfIdRep_c", "moEndFaceSurfIdRep_c",
           "moSweepSideSurfIdRep_c", "moFromSktEnt3IntSurfIdRep_c", "moEndFace3IntSurfIdRep_c", "moSideFace3IntSurfIdRep_c",
           "moShellSurfIdRep_c", "moMirPatternSurfIdRep_c", "moCirPatternSurfIdRep_c", "moLPatternSurfIdRep_c",
           "moDerivedSurfIdRep_c", "moIndirectSurfIdRep_c", "moThinClosingSurfIdRep_c", "moThinOffsetSurfIdRep_c",
           "moBendEndSurfIdRep_c", "moUnBendSurfIdRep_c", "moRadiateSurfIdRep_c", "moWzdHoleSurfIdRep_c")


# ---- what a dimension measures ----

COMPS = ("moCompEdge_c", "moCompVertex_c", "moCompFace_c", "moCompSilhEdge_c", "moCompSilhVertex_c",
         "moCompSketchEntHandle_c", "moCompCmarkSketchEntHandle_c", "moCompReferenceCurve_c", "moCompCThread_c",
         "moCompRefPlane_c", "moCompDisplayObject_c", "moCompBodyFeature_c")

@cls("moCompEdge_c", "moCompVertex_c", "moCompSilhEdge_c", "moCompSilhVertex_c", "moCompFace_c")
def comp_entity(r):
    r.ptr(want=("moChainComponent_c",)); r.u8()
    x = r.ptr(want=("moEdgeRef_c", "moVertexRef_c", "moSilhEdgeRef_c", "moSilhVertexRef_c", "moFaceRef_c"))
    r.known_ref = bool(x) and x[0] == "ref"

ENDS = ("moCompCmarkSketchEntHandle_c", "moCompDisplayObject_c", "moCompBodyFeature_c")   # nothing more after these

def _entity_rest(r, kind, skip=0):
    """After a dimension's entity. An edge: the face it lies on, its kind, two points, further entities (a corner made by
    extending edges) and an id, 92 bytes when there is neither. A vertex: its point and an id. A line of a center mark
    has nothing more."""
    if kind in ENDS:
        return
    if kind == "moCompRefPlane_c":
        r.raw(6)
        return
    if kind == "moCompSketchEntHandle_c":
        r.raw(4)
        return
    if not (kind and r.known_ref):       # the end of its reference, when that is written here
        r.raw(14 - skip)
    if kind is None:
        r.raw(6)
        return
    if kind == "moCompVertex_c":
        r.raw(24 * r.u32())              # its point, when it is stored
        r.raw(12); r.u32(); r.raw(2)
        return
    if kind == "moCompFace_c":
        r.raw(8)
        return
    while r.ptr(want=("moFaceRef_c",)):
        r.raw(20)                        # a silhouette edge names three faces
        if not r.is_tag(r.p): break
    r.u32()
    if kind == "moCompSilhVertex_c":     # its curve (an angle, a radius) and an id
        r.f64(2); r.u32(); r.raw(2)
        return
    r.raw(74 if kind == "moCompSilhEdge_c" else 48)       # two points; a silhouette's curve
    r.u32()
    for _ in range(r.u32()):
        if kind == "moCompSilhEdge_c":   # the placement of its part in an assembly
            grammar.xform(r); r.u8()
        else:
            _entity_rest(r, _entity(r))
    r.raw(12); r.u32()

def _entity(r):
    r.known_ref = False
    x = r.ptr(want=COMPS)
    return r.objects[x[1]][0] if x else None

@cls("moRefDim1E_c")
def ref_dim_1e(r):
    r.raw(4)
    r.ptr(want=("moLengthParameter_c", "moAngleParameter_c")); r.last_entity = _entity(r)

@cls("moRefDim2E_c")
def ref_dim_2e(r):
    r.raw(4)
    r.ptr(want=("moAngleParameter_c", "moLengthParameter_c"))
    _entity_rest(r, _entity(r)); r.u16()
    r.last_entity = _entity(r)
    if r.last_entity not in ENDS + ("moCompSketchEntHandle_c",) and not (r.last_entity and r.known_ref):
        r.raw(8)

HANDLES_OF_DIMS = ("moRefDimHandle_c", "moSkDimHandleRadial_c", "moRefDimHandleAngular_c", "moSkDimHandle_c",
                   "moSkDimHandleAngular_c", "moFeatureDimHandle_c", "moSkDimHandleValG2_c", "moSkDimHandleOffset_c",
                   "moExternDimHandle_c")

@cls("moDisplayDistanceDim_c", "moDisplayRadialDim_c", "moDisplayAngularDim_c", "moDisplayChamferDim_c", "moDisplayOrdDim_c")
def display_dim(r):
    r.ptr(); r.ptr()
    r.raw(87)
    drawn = r.u16()                      # one that came with a DWG: as it was drawn there
    for _ in range(drawn):
        r.ptr(want=("moDisplLine_c", "moDisplArc_c", "moDisplSolid_c", "moDisplText_c"))
    r.raw(77 if drawn else 75)
    for _ in range(r.u32()):             # leaders added to it, to further places of the same size
        r.ptr(want=("moDisplayLeader_c",))
    r.raw(244)
    dim_text(r); r.raw(4)
    n0 = r.count
    h = r.ptr(want=HANDLES_OF_DIMS)
    inner = [r.objects[o][0] for o in range(n0, r.count) if o in r.objects]
    if "moRefDim2E_c" in inner:
        _entity_rest(r, r.last_entity, 8)
        if r.objects[r.owner[-1]][0] == "moDisplayChamferDim_c":       # its angle, then its length
            r.raw(12); r.ptr(want=("moRefDimHandle_c",)); _entity_rest(r, r.last_entity); r.raw(10)
        else:
            r.raw(18)
    elif "moRefDim1E_c" in inner:
        _entity_rest(r, r.last_entity); r.raw(10)
    elif h and r.objects[h[1]][0] == "moRefDimHandle_c" and r.known_dim:       # written with its added leader
        r.raw(6)
    r.note("dim_text"); r.cstr(); r.cstr(); r.cstr(); r.cstr()      # its text before, after, above and below the value
    rest = 226 if r.objects[r.owner[-1]][0] == "moDisplayChamferDim_c" else 254
    r.note("dim_shown", r.p + rest - 3); r.raw(rest)                # 4 shown, 16 hidden (dimhide.py)
    r.raw(2 * r.u16()); r.raw(6); r.cstr()
    r.ptr(want=("moLengthUserUnits_c", "moAngleUserUnits_c"))   # its own units
    r.raw(26); r.note("dim_values"); r.raw(8 * r.u32()); r.cstr()  # its values (a chamfer: length, angle, 0)
    r.ptr(want=("moFavoriteHandle_c",))
    r.raw(38)
    if not r.ptr(want=("moDimBackupDef_c",)):      # a model dimension has the end of that record in place
        r.raw(52); r.cstr(); r.cstr(); r.raw(12); r.cstr(); r.raw(40); r.cstr()
    kind = r.objects[r.owner[-1]][0]
    if kind == "moDisplayAngularDim_c":
        r.raw(89)
    elif kind == "moDisplayRadialDim_c":
        r.raw(100)
        r.note("dim_callout")
        for _ in range(r.u32()):         # a hole callout's own texts, with <hw-diam> and the like for the values
            r.cstr()
        r.ptr(want=("moHwCalloutData_c",))
        r.cstr(); r.raw(14 + r.s24)      # "2" for two holes
    elif kind == "moDisplayChamferDim_c":
        r.raw(20)
    elif kind == "moDisplayOrdDim_c":        # an ordinate dimension: its 0, which holds the others of its row
        r.ptr(want=("moDisplayOrdDim_c",)); r.ptr(want=("suObList",)); r.raw(51)
    else:
        r.raw(54)


@cls("moDisplLine_c")
def drawn_line(r):
    r.raw(4); r.note("drawn_line"); r.f64(6)


@cls("moDisplArc_c")
def drawn_arc(r):
    """Middle, normal, both ends."""
    r.raw(4); r.note("drawn_arc"); r.f64(12)


@cls("moDisplSolid_c")
def drawn_solid(r):
    """An arrow head."""
    r.raw(16); r.note("drawn_solid"); r.raw(24 * r.u32())


@cls("moDisplText_c")
def drawn_text(r):
    r.raw(4); r.note("drawn_text"); r.cstr(); r.f64(3); r.raw(4); r.ptr(want=("utCharFormat_c",)); r.raw(98)


@cls("moExternDimHandle_c")
def extern_handle(r):
    r.raw(203); r.ptr(want=("moExternDiamDim_c", "moExternLinDim_c", "moExternAngDim_c", "moExternRadDim_c"))


@cls("moExternDiamDim_c", "moExternLinDim_c", "moExternAngDim_c", "moExternRadDim_c")
def extern_dim(r):
    """A dimension that came with a DWG and measures nothing here."""
    r.raw(4); r.ptr(want=("moLengthParameter_c", "moAngleParameter_c"))
    r.raw({"moExternDiamDim_c": 67, "moExternLinDim_c": 138, "moExternAngDim_c": 124}.get(r.objects[r.owner[-1]][0], 67))


@cls("moDisplayLeader_c")
def display_leader(r):
    grammar.display_head(r)


@cls("moLeader_c")
def leader(r):
    """An added leader of a dimension: its lines, each a list of points on the sheet, where it starts (the dimension) and
    where it ends (on the model, with a dimension's handle of its own). One sample: a radius with two leaders."""
    r.ptr(want=("moNodeName_c",)); attach_points(r)
    r.raw(121)
    r.ptr(want=("suObArray",)); r.ptr(want=("suObArray",)); r.ptr(want=("suObArray",))
    r.ptr(want=("moLeaderPoint_c",)); r.ptr(want=("moDispObjDockPoint_c",))
    r.ptr(want=("moLeaderPoint_c",)); r.ptr(want=("suObArray",)); r.raw(14)
    r.ptr(want=("moRadialDimHAttachPoint_c",)); r.raw(4)


@cls("moLeaderPoint_c")
def leader_point(r):
    r.f64(3)


@cls("moDispObjDockPoint_c")
def dock_point(r):
    r.raw(52); r.ptr()                   # its view
    r.raw(49); r.ptr(want=("moDispObjRef_c",))
    r.ptr(want=("moUnitComponent_c",)); r.raw(15)


@cls("moRadialDimHAttachPoint_c")
def radius_attach_point(r):
    r.raw(52); r.ptr()
    r.raw(49); r.ptr(want=HANDLES_OF_DIMS)
    _entity_rest(r, r.last_entity)
    r.raw(36); r.ptr()                   # the dimension


@cls("moHwCalloutData_c")
def callout_data(r):
    """What a hole callout says: its hole, the hole's standard, and its values."""
    r.ptr(want=("moCompHoleWzd_c",)); r.raw(12); r.cstr()
    for _ in range(r.u16()):
        r.ptr(want=("moCalloutVarLength_c", "moCalloutVarString_c", "moCalloutVarAngle_c"))
    r.raw(16); r.cstr(); r.cstr(); r.raw(6)


@cls("moCompHoleWzd_c")
def comp_hole(r):
    r.ptr(want=("moChainComponent_c",)); r.raw(8)


@cls("moCalloutVarLength_c", "moCalloutVarAngle_c", "moCalloutVarString_c")
def callout_value(r):
    r.note("callout_value"); r.u32()     # which one
    r.ptr(want=("moDimTolerance_c",)); r.raw(12)
    if r.objects[r.owner[-1]][0] == "moCalloutVarString_c":
        r.cstr()
    else:
        r.f64(); r.raw(8)


@cls("moDisplayCThread_c")
def display_cosmetic_thread(r):
    """A cosmetic thread of the model in a view."""
    r.ptr(); r.ptr(); r.raw(412)
    r.ptr(want=("moCompCThread_c",)); r.raw(52)
    r.ptr(want=("moCThreadInstanceId_c",)); r.ptr(want=("moCThreadData_c",))


@cls("moCompCThread_c")
def comp_cosmetic_thread(r):
    r.ptr(want=("moChainComponent_c",)); r.raw(14); r.ptr(want=("moCThreadInstanceId_c",))


@cls("moCThreadInstanceId_c")
def cosmetic_thread_instance(r):
    r.raw(2)


@cls("moCThreadData_c")
def cosmetic_thread_data(r):
    """Its pitch, radii, length and direction."""
    r.raw(237); r.raw(24 if r.u32() else 8)
    r.raw(9)
    for _ in range(3):
        r.cstr(); r.raw(4)
    r.cstr(); r.raw(78)


SECTION_VIEWS = ("moSectionAssemView", "moSectionPartView")

def view_tail(r):
    """grammar.py's view_tail, with the 294 bytes after the detail folder split where a detail view differs:
    its label list (moDetailViewLabel_c) and its circle (moCompDetailCircle_c), each empty/NULL in other views.
    A u32 flag there adds 4 bytes (1 in model views, 0 in the detail views measured)."""
    r.raw(47); r.cstr(); r.raw(66)
    r.raw(2); r.note("view_matrix"); grammar.xform(r); r.u8(); grammar.xform(r); r.u8(); grammar.xform(r)
    r.note("view_frame"); r.raw(105)
    if r.peek16() == 2:                  # a hidden view (drwprops-w02-c W67, viewhide.py): its sheet point (x, y, 0,
        r.note("view_hidden"); r.u16(); r.raw(32)               # 1.0) and model offset times scale (tx, ty, tz, k), 68 bytes before the
        r.u8(); grammar.xform(r)         # u16 0 every view has
    r.raw(2)
    r.cstr()
    r.raw(5)
    for _ in range(3):                   # three u8-counted lists of the view's sketch profile features
        for _ in range(r.u8()):          # (1, 0, 1 in plain views; 1, 1, 1 with an A03 center-line sketch)
            r.ptr()
    r.note("view_model_ref")             # a broken-out section's part reference is inserted here
    x = r.ptr()
    if x and x[0] == "obj" and r.objects[x[1]][0] == "moReferenceEmbedded_c" and \
            r.objects[r.owner[-1]][0] not in SECTION_VIEWS:
        r.ptr()                          # a broken-out section's part reference comes first (written new),
                                         # then the view's own model reference as before (W23/W24)
    section = r.objects[r.owner[-1]][0] in SECTION_VIEWS
    if section and x and x[0] == "obj":  # a section view: its cut assembly, when the part is written here
        r.ptr(want=(*CUT_ASSEMBLIES, "moSectionPart_c"))
    r.ptr()
    r.note("view_style"); r.raw(18); r.ptr(want=("moExplId_c",)); r.ptr()
    keep = getattr(r, "fr_short", False); r.fr_short = True
    r.ptr(want=("moFR_c",))              # NULL; an assembly view under a BOM table: a file reference to this drawing
    r.fr_short = keep
    for _ in range(r.u16()):
        r.ptr(want=("moDetailViewLabel_c", "moSectionViewLabel_c", "moDisplayAssocNote_c"))
    r.note("view_edges")
    for _ in range(r.u16()):             # edges of the model with something of their own in this view
        _entity_rest(r, _entity(r)); r.raw(5)
    r.raw(32); r.note("view_tangent"); r.raw(8)
    n = r.peek16()
    if 0 < n < 16 and r.is_tag(r.p + 2):  # an alternate position view (moOverlayView, drw-witness-10b W60/W61):
        r.u16()                          # 2 holders of the overlay's line fonts; 0 elsewhere (read as the
        for _ in range(n):               # 90 raw bytes before, which some views need: ann-ladder RT1-A07)
            r.ptr(want=("moComponentPropertyHolder",))
    else:
        r.raw(2)
    r.raw(80)
    f = r.u8()
    if f not in (0, 1):
        raise_unknown(r, "view flag %d" % f)
    for _ in range(r.u32()):             # sketch lines of the model with their own line font
        r.ptr(want=COMPS); r.u32(); r.cstr(); r.raw(22)
    n = r.u32()                          # a broken view (drw-witness-08b W52/W53): its 2 break points (x, y, z)
    r.raw(24 * n)                        # per break line pair; 0 in every other view
    if f:
        r.raw(14)
        for _ in range(r.u16()):         # sketches of the model shown or hidden in this view
            r.ptr(want=("moSketchVisProp_c",))
        if r.u32():                      # the middle of its model (0 without a model)
            r.raw(24)
    else:
        r.raw(40)
    r.ptr(want=("moCompDetailCircle_c",))
    r.raw(10)
    if n:
        r.raw(32)                        # a broken view: 4 more doubles (the unbroken view's box)
    r.raw(44)
    if r.u8(): r.raw(24)                 # three doubles more, the first one an angle or a position
    r.raw(16)
    n = r.u32()                          # items (index, 0x00eed1ca): 1 in part views, one per
    r.raw(8 * n)                         # component in an assembly view (ann-ladder RT1: 6)
    r.raw(28)
    r.cstr(); r.raw(2); r.cstr(); r.raw(136); r.cstr()
    r.raw(4 + r.s24)
    if r.objects[r.owner[-1]][0] == "moOverlayView":
        return                           # an alternate position view ends here: it is a feature of its
                                         # parent view (W60/W61), which carries the parent's view tail next
    if r.objects[r.owner[-1]][0] == "moAbsoluteView":
        r.u16(); r.note("view_orientation"); r.cstr(); r.raw(13)     # direction, orientation ("*Front")
        return
    r.note("view_parent")
    parent = r.ptr()
    if r.objects[r.owner[-1]][0] == "moDetailView":
        if not parent:
            raise_unknown(r, "detail view without a parent view")
        return                           # a detail view ends at its parent view (no orientation text)
    if section:                          # a section view: a CString and 54 bytes after its parent view
        r.cstr(); r.raw(54)
        return
    if parent or r.objects[r.owner[-1]][0] == "moUnfoldedView":
        r.u16(); r.cstr(); r.raw(42)
    else:
        r.cstr(); r.raw(13)
    if r.objects[r.owner[-1]][0] == "moAuxiliaryView":
        # an auxiliary view (drw-witness-06 W20/W21): the parent-view edge it is normal to (a face/edge
        # reference) and 136 bytes (its direction frame)
        x = r.ptr(want=("moGeneralSurfRef_w", "moSketchExtRef_w"))
        r.raw(136 if r.objects[x[1]][0] == "moGeneralSurfRef_w" else 26)


@cls("moAbsoluteView", "moUnfoldedView", "moDetailView", "moAuxiliaryView", "moOverlayView")
def absolute_view(r):
    """A view: its features (detail folder, then per sketch a plane with its data and the sketch's profile
    feature), then the view settings. The first field is a u16 count of broken-out sections
    (moSectionPartViewData_c objects, drw-witness-06 W23/W24); 0 reads the same as the NULL pointer
    grammar.py had there."""
    t = r.peek16()
    if 0 < t < 0x10 and r.is_tag(r.p + 2):
        for _ in range(r.u16()):
            r.ptr(want=("moSectionPartViewData_c", "moSectionAssemblyViewData_c"))
    else:
        r.ptr()
    r.ptr(want=("moNodeName_c",))
    r.u16()
    r.note("view_feature_count")
    for _ in range(r.u16()):
        r.ptr()
    r.note("view_features_end")          # a new view feature (a detail circle's folder) goes here
    view_tail(r)


def index_number(r, want):
    """An object's number as a plain u32. (resync's reader finds out with it how many objects a part left out holds.)"""
    if hasattr(r, "index"):
        r.index(want)
    else:
        grammar_more.renumber_index(r, want)


@cls("moDetailViewLabel_c", "moSectionViewLabel_c")
def view_label(r):
    """grammar_more.py's layout, also of a section view of a part."""
    r.raw(2); index_number(r, want=("moDetailFolder_c",))
    r.ptr(want=("moCompNote_c",))
    r.ptr(want=("moDetailView", "moAbsoluteView", "moSectionAssemView", "moSectionPartView"))
    r.cstr(); r.raw(4)
    for _ in range(15):
        r.cstr()
    if r.objects[r.owner[-1]][0] == "moSectionViewLabel_c":
        r.raw(4)


@cls("moSketchAttachPoint_c")
def sketch_attach_point(r):
    """A leader's end on a line of its view's own sketch: two places, the view, settings, the sketch."""
    r.raw(52); r.ptr(); r.raw(49); r.ptr(want=("sgSketch",))
    r.ptr(want=HANDLES); r.f64(); r.raw(14)              # the line, how far along it
    if not _next_is(r, "moGenericText_c"):          # (as in own_points)
        r.raw(4)


@cls("moLabelAttachPoint_c")
def label_attach_point(r):
    """A view label's position: settings, its view, settings, 4 bytes more with a flag."""
    r.raw(52); r.ptr(); r.raw(97)
    if r.u32():
        r.raw(4)
    r.raw(6)


@cls(*SECTION_VIEWS)
def section_view(r):
    r.u16()
    absolute_view(r)


@cls("moSketchExtRef_w", "moTempAxisRef_w")
def sketch_ext_ref(r):
    """The entity as a dimension's, then its settings; the flag adds a transform (the older grammar counted those 34
    bytes to sgExtEnt_c)."""
    _entity_rest(r, _entity(r))
    r.raw(8); r.u32()
    if r.u8():
        r.u8(); grammar.xform(r)
    r.raw(45 + r.s24)
    if r.objects[r.owner[-1]][0] == "moTempAxisRef_w":
        r.raw(113)                       # the axis


@cls("sgExtEnt_c")
def ext_ent(r):
    """A sketch entity's model reference, its backed-up geometry and the view it belongs to."""
    r.ptr(want=("moSketchExtRef_w", "moTempAxisRef_w"))
    x = r.ptr(want=("moLineBackedUpData_c", "moArcBackedUpData_c", "moPointBackedUpData_c"))
    if x and r.objects[x[1]][0] != "moPointBackedUpData_c": r.raw(8)
    index_number(r, want=("moAbsoluteView", "moUnfoldedView", "moDetailView", "moSectionAssemView", "moSectionPartView"))
    r.raw(2); r.cstr()


@cls("moArcBackedUpData_c")
def arc_backed_up(r):
    """An arc: its two ends, 12 bytes and its center."""
    r.ptr(want=("moPointBackedUpData_c",)); r.ptr(want=("moPointBackedUpData_c",))
    r.raw(12)
    r.ptr(want=("moPointBackedUpData_c",))


@cls("moDrSectionLine_c")
def section_line(r):
    """grammar_more.py's layout; the 54 bytes at the end hold a counted list of points."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(64)
    r.note("section_letter"); r.cstr()   # label letter
    r.raw(132)
    lines = r.u16()                      # the drawn lines it follows
    r.ptr(want=("sgSketch",))
    for _ in range(lines):
        r.ptr(want=("sgLineHandle",))
    r.raw(196)
    for _ in range(r.u16()):
        r.ptr(want=("sgSegmentMarker",))
    r.raw(12); r.note("section_points"); r.raw(24 * r.u32()); r.raw(6)

@cls("sgSegmentMarker")
def segment_marker(r):
    """A stretch of the cutting line: its two end points and 32 bytes (grammar_more.py has these once, after the list)."""
    r.raw(80)


# ---- layers ----

@cls("moParametricPoint_c")
def parametric_point(r):
    r.raw(52); r.ptr()                   # its view
    r.raw(65)
    ref = r.ptr(want=POINT_REFS)
    r.point_on = r.objects[ref[1]][0] if ref else None

POINT_REFS = ("moGeneralCurveRef_w", "moGeneralSurfRef_w", "moSketchExtRef_w", "moLineRef_w", "moPointRef_w")

@cls("moLayerMgr_c")
def layer_mgr(r):
    for _ in range(r.u32()):
        r.ptr(want=("moLayer_c",))
    r.ptr(want=("moLayer_c",)); r.u16()  # the current layer
    r.ptr(want=("moLayerMask_c",))


@cls("moLayer_c")
def layer(r):
    r.cstr(); r.cstr(); r.raw(15)        # name, description, colour and style


@cls("moLayerMask_c")
def layer_mask(r):
    r.raw(4 * r.u32()); r.raw(36)
    r.ptr(want=("suObList",)); r.raw(4); r.cstr(); r.cstr(); r.raw(4 + r.s24)
    r.ptr()                              # its sheet (moDrSheet)
    r.raw(10)


@cls("uiUserModelEnv_c")
def user_model_env(r):
    """Who had the drawing open, with what settings; the next one is written inside it."""
    r.cstr()
    r.u32(); r.u32()
    n = r.u16(); r.raw(14)
    for _ in range(n):
        r.raw(80); r.cstr()
    r.raw(16)
    if r.is_tag(r.p):
        r.ptr(want=("uiUserModelEnv_c",))
        return
    for _ in range(r.u32()):
        r.ptr(want=("CRectNonOleItems_c",))
    r.raw(29)


@cls("CRectNonOleItems_c")
def non_ole_items(r):
    r.raw(4)


# ---- more kinds of model dimensions ----

MODEL_DIM_HANDLES = ("moSkDimHandleRadial_c", "moFeatureDimHandle_c", "moSkDimHandleValG2_c", "moSkDimHandleOffset_c")

def _handle_head(r):
    """What every dimension handle starts with: its component (80 bytes in place without one), its own frame, its views."""
    if not r.ptr(want=("moChainComponent_c",)):
        r.raw(76 + r.s24)
    if r.u8():                           # 1: the dimension has its own frame (rotation 3x3, origin, scale)
        r.note("dim_frame"); r.u8(); grammar.xform(r)
    r.raw(1)
    for _ in range(4):                   # a dimension to a projected view's silhouette
        r.ptr(want=("moDrViewTag_c",))

def _handle_points(r):
    """-1, u16 0, its four points (only in the drawing itself, not in a section view's assembly), a u32."""
    r.raw(6)
    if not _inside(r, *CUT_ASSEMBLIES):
        r.note("dim_points"); r.f64(12)
    r.raw(4)

@cls(*MODEL_DIM_HANDLES)
def model_dim_handle(r):
    """A model dimension shown in the view: a sketch dimension (D1@Sketch1) or a feature dimension (D1@Boss-Extrude1); a
    sketch dimension of the drawing itself has no model reference."""
    _handle_head(r)
    x = None
    if r.u8():
        x = r.ptr(want=("moGFR_c", "moExtDimension_c"))
    else:
        r.raw(4)
    _handle_points(r)
    if r.objects[r.owner[-2]][0] == "moProfileFeature_c":       # of a sketch with ordinate dimensions (profile_feature)
        r.ptr(want=("sgSketch",)); r.u32()
        return
    if _inside(r, "moHoleTableData_c"):
        r.ptr(want=("ParallelPlaneDistanceDim_c",))
    elif _inside(r, *CUT_ASSEMBLIES):
        r.ptr(want=("ParallelPlaneDistanceDim_c", "ThreeDRadialOrDiameterDim_c", "AngleDim_c")); r.raw(18)
    elif r.objects[r.owner[-1]][0] == "moFeatureDimHandle_c" or x and r.objects[x[1]][0] == "moExtDimension_c":
        r.raw(6)
    else:
        r.raw(12)


# ---- a section view's assembly ----

@cls("moNotesAreaFtrFolder_c")
def notes_folder(r):
    feature_base(r); r.raw(6)

@cls("moFtrFolder_c")
def ftr_folder(r):
    """The end mark of the folder before it."""
    feature_base(r); r.raw(6)
    r.ptr(want=("moNotesAreaFtrFolder_c", "moFtrFolder_c")); r.raw(28); r.ptr(want=("moFtrFolder_c",))


# ---- balloons ----

def point_settings(r):
    """The settings after an annotation's model point, and a counted list at their end."""
    _one_point(r)
    r.raw(4 * r.u32()); r.raw(6)

def _next_is(r, name):
    """The next bytes begin an object of the class name."""
    name = name.encode("ascii")
    if r.d[r.p:r.p + 2] == b"\xff\xff":
        return r.d[r.p + 4:r.p + 6 + len(name)] == struct.pack("<H", len(name)) + name
    return r.is_tag(r.p) and r.classes.get(r.peek16() & 0x7fff) == name.decode("ascii")


@cls("moAbsolutePoint_c")
def absolute_point(r):
    r.raw(113)
    if not _next_is(r, "moGenericText_c"):          # (as in own_points)
        r.raw(4)


def own_points(r):
    """An annotation's points on the model, one for each leader; how many."""
    n = r.u16()
    if not n:
        r.raw(10)
        if not _next_is(r, "moGenericText_c"):      # (it follows at once in a drawing made from a DWG)
            r.raw(4)
    for k in range(n):
        pt = r.ptr(want=("moAbsolutePoint_c", "moParametricPoint_c", "moLabelAttachPoint_c", "moSketchAttachPoint_c"))
        if pt and r.objects[pt[1]][0] == "moParametricPoint_c":
            _one_point(r) if k < n - 1 else point_settings(r)
    return n

def _one_point(r):
    """The settings after one point, with the place of its component in them (turned: a rotation of 72 bytes more)."""
    on = getattr(r, "point_on", None)
    if on == "moPointRef_w":
        r.raw(14); r.raw(24 * r.u32())
        r.raw(258 + r.s24 + 72 * (r.d[r.p + 28 + r.s24] == 1))
    elif on == "moGeneralCurveRef_w":
        r.raw(305 + r.s24 + 72 * (r.d[r.p + 131 + r.s24] == 1))
    else:
        r.raw({"moGeneralSurfRef_w": 236, "moSketchExtRef_w": 124, "moLineRef_w": 285}.get(getattr(r, "point_on", None), 305) + r.s24)

@cls("moBalloonNoteData_c")
def balloon_note_data(r):
    r.ptr(want=("moNodeName_c",)); own_points(r)
    r.ptr(want=("moGenericText_c",))
    r.raw(6)
    r.ptr(want=("moAttachPointData_c",))
    r.raw(48)
    r.cstr(); r.cstr(); r.cstr()
    r.raw(2); r.ptr(want=("moStackedNoteData_c",)); r.raw(22); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))  # the note's handle (kind 2)
    r.raw(24); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))  # the balloon's handle (kind 7)
    r.raw(22)


@cls("moStackedNoteData_c")
def stacked_note(r):
    r.ptr(want=("moStackedNoteMasterData_c",))


@cls("moStackedNoteMasterData_c")
def stacked_master(r):
    """The first balloon of a stack holds the others."""
    for _ in range(r.u16()):
        r.ptr(want=("moDisplayBalloonNote_c",))
    r.ptr(); r.raw(6)


@cls("moSketchBlockMgr_c")
def sketch_block_mgr(r):
    r.raw(18); r.cstr(); r.raw(55); r.cstr(); r.raw(94)
    if _inside(r, "moSketchBlockDef_c"):        # the first block of the drawing brings it: the numbers of all blocks
        r.raw(4)
        while True:
            r.raw(56)
            if not r.u32():
                return
            r.raw(4)
    block_list(r)


def block_list(r):
    """The document's sketch blocks; they are also there when it has no manager (its pointer is NULL)."""
    r.ptr(want=("suObList",))
    r.raw(8); r.raw(4 * r.u32()); r.raw(26)



@cls("moAnnotationView_c")
def annotation_view(r):
    r.cstr(); r.raw(170)


@cls("moCompSectionLine_c")
def comp_section_line(r):
    """The section view's record of its cutting line: its unit, 97 bytes, an object list, the parent view, 12 bytes, the
    cut's name, settings and two lists."""
    r.ptr(want=("moUnitComponent_c",)); r.raw(93 + r.s24)
    r.ptr(want=("suObList",)); r.ptr()
    r.ptr(want=("moReferenceInternal_c",))       # the part, of a broken-out section
    r.raw(10); r.cstr()                  # its depth, the cut's name
    r.raw(42); r.ptr(want=("suObList",)); r.raw(12)
    if not _inside(r, "moSectionPartView"):
        r.ptr(want=("suObList",))


@cls("moSection_c")
def section_cut(r):
    """grammar_more.py's layout; the 4 bytes end in a count, the cut's sketches."""
    r.ptr(want=("moNodeName_c",)); r.raw(2)
    for _ in range(r.u16()):
        r.ptr(want=("moProfileFeature_c",))
    r.raw(47); r.cstr(); r.raw(66)
    r.raw(96)
    r.ptr(want=("moAsmFeatData_c",))


# ---- a section view's cut through several components ----

@cls("moChainComponent_c")
def chain_component(r):
    """The owning document, the reference chain, a u32; in the drawing itself (not in a section view's assembly) 80
    bytes more."""
    r.ptr(); r.ptr(want=("moReferenceChain_c",)); r.u32()
    if not _inside(r, *CUT_ASSEMBLIES):
        r.raw(76 + r.s24)


@cls("moAsmFeatData_c")
def asm_feat_data(r):
    """An assembly feature's data (a section view's cut): a u32, its components, a second list, a word for each component,
    18 bytes, its end condition."""
    r.u32(); r.ptr(want=("suObArray",)); r.ptr(want=("suObArray",)); r.ptr(want=("su_CWordArray",))
    r.raw(18); r.ptr(want=("moEndSpec_c",))


@cls("moEndSpec_c")
def end_spec(r):
    """A cut's end condition: its two depths, its draft angles, the start condition."""
    r.raw(24)
    r.ptr(want=("moDisplayDistanceDim_c",)); r.ptr(want=("moDisplayDistanceDim_c",))
    r.raw(38)
    while r.ptr(want=("moDisplayAngularDim_c",)): pass
    r.raw(30)
    r.ptr(want=("moFromEndSpec_c",))


@cls("moAmbientLight_c")
def ambient_light(r):
    feature_base(r); r.raw(46); r.cstr(); r.raw(36)


@cls("moDirectionLight_c")
def direction_light(r):
    feature_base(r); r.raw(46); r.cstr(); r.raw(68)


# ---- the models a drawing uses ----

@cls("moHoleWizardInfo_c")
def hole_wizard_info(r):
    """A Hole Wizard hole of a model: standard, kind, size and texts, its values (index, value), a second list of
    values, then the model's "<title>$$0"."""
    r.raw(40); r.cstr(); r.cstr(); r.cstr()
    r.raw(36); r.cstr(); r.cstr()
    r.raw(8); r.cstr(); r.cstr()
    r.raw(36)
    for _ in range(r.u32()):
        r.u32(); r.f64(); r.ptr(want=("moDimTolerance_c",))
    r.raw(12 * r.u32()); r.raw(34); r.cstr()
    r.raw(46); r.raw(12 * r.u32()); r.cstr()


# ---- tables ----

TABLE_TEXTS = ("moGenericText_c", "moDimText_c")

@cls("moDimText_c")
def dim_text(r):
    """moGenericText_c without its lines."""
    r.cstr(); r.raw(28); r.ptr(want=("utCharFormat_c",)); r.raw(98)


@cls("moRevisionTable_c")
def revision_table(r):
    for _ in range(r.u16()):
        r.ptr(want=("moRevisionTableColumn_c",))
    for _ in range(r.u16()):             # rows, each holding its first cell
        r.ptr(want=("moRevisionTableRow_c",))
    for _ in range(r.u16()):             # every cell, row by row (the first cells again as references)
        r.ptr(want=("moRevisionTableGrid_c",))
    r.raw(20)
    r.ptr(want=TABLE_TEXTS)              # the table's own text settings (empty text)
    r.cstr(); r.raw(25)                  # its name
    r.ptr(want=("moCompFeature_c",))


# The other tables of a sheet: like a revision table, each with its own columns and its own end.
GRID_TABLES = ("moBomGTable_c", "moRevisionTable_c", "moBendGTable_c", "moHoleGTable_c", "moWeldmentGTable_c")
TABLE_COLUMNS = ("moColumn_c", "moRevisionTableColumn_c", "moBendTableColumn_c", "moHoleTableColumn_c", "moWeldmentTableColumn_c")
TABLE_ROWS = ("moRow_c", "moRevisionTableRow_c", "moBendTableRow_c", "moHoleTableRow_c", "moWeldmentTableRow_c")
TABLE_GRIDS = ("moGrid_c", "moRevisionTableGrid_c", "moBendTableGrid_c", "moHoleTableGrid_c", "moWeldmentTableGrid_c")
DISPLAY_TABLES = ("moDisplayBomTable_c", "moDisplayRevisionTable_c", "moDisplayBendTable_c", "moDisplayHoleTable_c",
                  "moDisplayWeldmentTable_c")


@cls("moDisplayBendNote_c", "moDisplayHoleTableNote_c", "moDisplayFlatPatternNote_c")
def table_note(r):
    """A bend's note beside its line; the tag of a hole that is in a hole table; the name of the fixed face."""
    grammar.display_head(r)
    kind = r.objects[r.owner[-1]][0]
    if kind == "moDisplayBendNote_c":
        r.ptr(want=("moBendNoteHandle_c",))
    elif kind == "moDisplayHoleTableNote_c":
        r.u32(); r.cstr(); r.raw(4); r.cstr(); r.raw(4); r.cstr()    # its tag, ...
    else:
        r.raw(8)


@cls("moBendNoteHandle_c")
def bend_note_handle(r):
    r.ptr(want=("moCompFeature_c",))
    r.f64(2); r.u32(); r.cstr(); r.raw(76); r.cstr(); r.cstr()       # angle, radius, up or down; the line; its text, its tag


@cls("moPointRef_w")
def point_ref(r):
    r.ptr(want=("moCompVertex_c",))


@cls("moDisplayHoleTableAxis_c")
def hole_table_axis_shown(r):
    grammar.display_head(r)
    r.raw(79); attach_points(r)
    r.ptr(want=("moHoleTableFeat_c",))


@cls("moHoleTableFeat_c")
def hole_table_feat(r):
    feature_base(r); r.raw(2)
    for _ in range(r.u16()):
        r.ptr(want=("moHoleTableData_c",))
    for _ in range(r.u16()):             # the faces whose holes are in it
        r.ptr(want=("moCompFace_c",)); r.raw(22)
    r.ptr(want=("moHoleGTable_c",)); r.ptr(want=("moDisplayHoleTableAxis_c",))
    r.raw(68); r.cstr(); r.raw(110)      # settings, the first tag
    r.raw(24 * r.u32()); r.raw(124)


@cls("moHoleTableData_c")
def hole_table_data(r):
    """A hole of the table: its edge, its size as a dimension."""
    r.u32(); r.ptr(want=("moCompEdge_c",))
    r.raw(92); r.ptr(want=("moDisplayHoleTableNote_c",))
    r.ptr(want=("moDisplayRadialDim_c",))
    r.raw(24); r.ptr(); r.raw(6)
    r.ptr(want=("moDisplayDistanceDim_c",)); r.ptr(want=("moDisplayDistanceDim_c",))
    r.raw(4)


@cls("moHoleTableAxis_c")
def hole_table_axis(r):
    r.ptr(want=("moNodeName_c",))
    for _ in range(r.u16()):
        r.ptr(want=("moParametricPoint_c",))
    point_settings(r)
    r.cstr(); r.cstr(); r.raw(6)         # the names of the axes


@cls("moLineRef_w")
def line_ref(r):
    r.ptr(want=("moCompSketchEntHandle_c",))


@cls(*DISPLAY_TABLES[2:])
def display_table(r):
    grammar.display_head(r)
    r.raw(436)
    r.ptr(want=("moAnnotationTable_c",))
    r.ptr(want=("moDisplayCellArea_c",))


@cls("moDisplayCellArea_c")
def display_cell_area(r):
    r.ptr(want=DISPLAY_TABLES); r.raw(56); r.cstr(); r.cstr(); r.cstr(); r.raw(16)


@cls("moAnnotationTable_c")
def annotation_table(r):
    r.ptr(want=("moNodeName_c",)); r.raw(12); r.ptr(want=GRID_TABLES)


@cls("moBendGTable_c", "moHoleGTable_c", "moWeldmentGTable_c")
def grid_table(r):
    for kinds in (TABLE_COLUMNS, TABLE_ROWS, TABLE_GRIDS):
        for _ in range(r.u16()):
            r.ptr(want=kinds)
    r.raw(20)
    r.ptr(want=TABLE_TEXTS)              # the table's own text settings (empty text)
    r.cstr(); r.raw(5)                   # its name
    r.ptr(want=("moCompFeature_c", "moCompWeldTabFeature_c", "moBendTableFeat_c"))
    if r.objects[r.owner[-1]][0] == "moHoleGTable_c":
        r.raw(4)


@cls("moGenericText_c")
def generic_text(r):
    """grammar_more.py's layout, also for the own text of these tables: it ends as a cell's."""
    if r.objects[r.owner[-2]][0] not in GRID_TABLES[2:]:
        return grammar.G["moGenericText_c"](r)
    r.cstr(); r.raw(28); r.ptr(want=("utCharFormat_c",)); r.raw(98); r.ptr(want=("moGenTextDataList_c",))
    r.raw(30); r.cstr(); r.raw(56)


@cls("moBendTableColumn_c")
def bend_table_column(r):
    r.raw(18); r.cstr(); r.u16()         # width, ..., its kind


@cls("moHoleTableColumn_c")
def hole_table_column(r):
    r.raw(18); r.cstr(); r.raw(6)


@cls("moWeldmentTableColumn_c")
def weldment_table_column(r):
    r.raw(18); r.cstr(); r.raw(6); r.cstr()      # width, ..., its kind and property


@cls(*TABLE_GRIDS)
def table_grid(r):
    r.raw(14); r.ptr(want=TABLE_COLUMNS); r.ptr(want=TABLE_ROWS); r.ptr(want=("moCellContent_c",))
    if r.objects[r.owner[-1]][0] == "moHoleTableGrid_c":
        r.raw(20)                        # the hole it belongs to


@cls("moHeader_c")
def header(r):
    """grammar.py's layout; a section view's assembly header has 150 bytes of settings (the drawing's 175)."""
    if len(r.owner) < 2 or r.objects[r.owner[-2]][0] not in CUT_ASSEMBLIES:
        # the settings after the last eight ff bytes: 71 bytes in SOLIDWORKS 2024, 40 in 2022
        end = r.d.find(b"\x0c\0moNodeName_c", r.p) - 4
        r.s24 = 4 if end < 0 or end - r.d.rfind(b"\xff" * 8, r.p, end) - 8 != 40 else 0
    r.u32(); r.ptr(); r.ptr()
    r.note("log_list_at")
    r.ptr()
    r.note("next_feature_id")
    r.u32(); r.u32()
    r.ptr(); r.raw(4)
    if r.ptr(want=("moExtObject_c",)):   # the file it was made from (an imported drawing)
        r.raw(8)
    if len(r.owner) > 1 and r.objects[r.owner[-2]][0] in CUT_ASSEMBLIES:
        r.raw(144 if r.s24 else 108)
    elif not r.s24:
        r.raw(133)
    else:
        r.raw(161 if getattr(r, "header2", False) else 169)


@cls("moSketchBlockDef_c")
def sketch_block_def(r):
    feature_base(r); r.raw(12); r.ptr(want=("sgSketch",)); r.raw(82)
    r.ptr(want=("moSketchBlockMgr_c",)); r.raw(8)
    r.ptr(want=("moSketchBlockExtLinkData_c",)); r.ptr(want=("moDetailFolder_c",))
    r.raw(238)


@cls("moSketchBlockExtLinkData_c")
def sketch_block_link(r):
    r.raw(10); r.cstr(); r.cstr(); r.raw(4)


@cls("moSketchBlockInst_c")
def sketch_block(r):
    """A block in a sketch: the block itself (its definition), then where."""
    r.ptr(want=("moNodeName_c",)); r.raw(2)
    for _ in range(r.u16()):
        r.ptr(want=("moSketchBlockDef_c",))
    r.raw(47); r.cstr(); r.raw(64)
    r.note("block"); r.ptr(want=("moSketchBlockDef_c",)); r.raw(20)
    for _ in range(r.u16()):             # its own texts (a title block's fields)
        r.ptr(want=("moDisplayNote_c",))
    r.raw(2)
    r.ptr(want=("moAbsolutePoint_c",)); r.raw(67)       # where: x, y, z, 87 bytes, scale, 10 bytes, where its handle is


@cls("moRefDimHandle_c")
def ref_dim_handle(r):
    _handle_head(r); r.raw(5); _handle_points(r)
    dim = r.ptr(want=("moRefDim1E_c", "moRefDim2E_c"))
    r.known_dim = dim is not None and dim[0] == "ref"


@cls("moDrViewTag_c")
def view_tag(r):
    r.ptr(); r.raw(23)                   # its view


@cls("moCompCmarkSketchEntHandle_c")
def cmark_line(r):
    """A line of a center mark: its document, settings, ids, the line, the center mark."""
    r.ptr(want=("moUnitComponent_c",)); r.raw(81 + r.s24)
    r.ptr(want=HANDLES); r.raw(4)
    r.ptr()


@cls(*TABLE_ROWS)
def table_row(r):
    r.raw(12)                            # height, ...
    r.ptr(want=("moQueueBomUserData_c",))
    r.ptr(want=TABLE_GRIDS)
    kind = r.objects[r.owner[-1]][0]
    r.raw({"moRevisionTableRow_c": 26, "moBendTableRow_c": 16, "moHoleTableRow_c": 12, "moWeldmentTableRow_c": 12}.get(kind, 8))
    if kind == "moBendTableRow_c":
        r.cstr()


@cls("sgBsOrdVDim", "sgBsOrdHDim")
def ordinate_base(r):
    """The zero of ordinate dimensions."""
    r.raw(4); sketch_param(r); _relation_base(r); _handles(r, 2); r.raw(34)


@cls("sgCircleDim")
def circle_dim(r):
    r.raw(4); sketch_param(r); _relation_base(r); _handles(r, 2); r.raw(36)


@cls("moQueueBomUserData_c")
def bom_user_data(r):
    """A column's (its kind and property name) or a row's (its kind)."""
    r.raw(8)
    if len(r.owner) < 2 or r.objects[r.owner[-2]][0] != "moRow_c":
        r.raw(4); r.cstr()


@cls("sgEntHandle")
def ent_handle(r):
    r.raw(10)


@cls("moSketchVisProp_c")
def sketch_vis_prop(r):
    r.ptr(want=("moGeneralCurveRef_w",)); r.raw(95)


@cls("moGeneralCurveRef_w")
def general_curve_ref(r):
    r.ptr(want=("moCompEdge_c", "moCompProfile_c"))


@cls("moCompProfile_c")
def comp_profile(r):
    """A sketch of the model; a displayed one goes on with its settings, or the next component's profile, and the lists of
    what is shown with it (grammar_more.py counts the first three, mostly empty, to the 44 bytes)."""
    r.ptr(want=("moChainComponent_c",))
    if r.objects[r.owner[-2]][0] == "moGeneralCurveRef_w":
        r.raw(8)
        return
    r.raw(59)
    if r.ptr(want=("moDisplayProfileFeature_c",)) is not None:
        r.chained = getattr(r, "chained", 0) + 1
        return
    r.raw(38); grammar_more._lists(r, 3)
    r.note("cmark_count")
    for _ in range(r.u16()):             # center marks
        r.ptr()
    grammar_more._lists(r, 15)


@cls("moDisplayReferenceCurve_c")
def display_curve(r):
    grammar.display_head(r)


@cls("moCompReferenceCurve_c")
def comp_reference_curve(r):
    """A curve of the model (a helix, ...): its component, its id and stamp; a shown one goes on with its settings."""
    r.ptr(want=("moChainComponent_c",))
    r.raw(51 if r.objects[r.owner[-2]][0] == "moDisplayReferenceCurve_c" else 8)


@cls("moCompDisplayObject_c")
def comp_display_object(r):
    """Something drawn on the sheet that a dimension goes to, a center line for example."""
    r.ptr(want=("moUnitComponent_c",)); r.raw(73 + r.s24); r.ptr(want=("moDispObjRef_c",))


@cls("moDispObjRef_c")
def display_object_ref(r):
    r.raw(16)                            # its ids


@cls("moCompSketchEntHandle_c")
def comp_sketch_entity(r):
    """A line of a sketch of the model: its component, the sketch's id and stamp, the line."""
    r.ptr(want=("moChainComponent_c",)); r.raw(8)
    r.ptr(want=HANDLES)


@cls("moDetailCircle_c")
def detail_circle(r):
    """grammar_more.py's layout."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(64)
    r.note("circle_letter"); r.cstr()
    r.raw(128)
    r.ptr(want=("sgSketch",))
    for _ in range(r.u16()):
        r.ptr(want=("sgArcHandle", "sgLineHandle", "sgPointHandle"))
    r.note("circle"); r.raw(121)         # its centre, a point on it, settings
