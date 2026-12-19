# SPDX-License-Identifier: LGPL-2.1-or-later
"""More class grammars (multi-view, detail and section drawings), registered into grammar.G.

Measured on SOLIDWORKS 2024 saves (drawing ladder, annotation ladder and witness saves). Same rule as
grammar.py: a reader never guesses a reference; an unknown layout raises."""
import re
import struct

from . import grammar, grammar_dims  # noqa: F401  (dimension readers register first; these override)
from .grammar import cls, raise_unknown, feature_base
from . import walker
from .walker import WalkError

# document settings after the relation manager hold every units object of the units table, not only
# length/angle/number (three-view drawings carry stress units there too)
grammar.UNITS = tuple(sorted(set(grammar.UNITS) | set(grammar.UNIT_TAILS)))



@cls("moFavoriteHandle_c")
def favorite_handle(r):
    """kind 5 (center mark): 36 bytes; kind 2 (note): 52 bytes; kind 1 (surface finish): 8 bytes;
    kind 0 (dimension): 202 bytes and 4 CStrings."""
    kind = r.u32()
    if kind == 7:                        # balloon (ann-ladder A08): settings, a CString, settings, a CString
        r.raw(28); r.cstr(); r.raw(24); r.cstr()
        return
    if kind == 3:                        # GD&T frame (A06): settings, a list of 28-byte items (1 on sheet 1 of
        r.raw(61)                        # ann-ladder A12, where SOLIDWORKS reports 2 frames; 0 on its sheet 2
        r.raw(28 * r.u32())              # frame, which it reports as 1), a double (1.0)
        r.raw(8)
        return
    size = {5: 36, 2: 52, 1: 8, 0: 202, 6: 9}.get(kind)   # 6: datum tag (A06)
    if size is None:
        raise_unknown(r, "moFavoriteHandle_c kind %d" % kind)
    r.raw(size)
    if kind == 0:                        # dimension (SLDDRW thread's measure)
        r.cstr(); r.cstr(); r.cstr(); r.cstr()


@cls("moDetailFolder_c")
def detail_folder(r):
    """A sheet's or a view's annotation folder: its notes (count at the end of the feature settings, objects),
    then for a sheet 110 bytes of settings; for a view 16 more typed lists (count, objects each)."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(64)       # feature_base, whose last two bytes are the note count
    for _ in range(r.u16()):
        r.ptr()
    parent = r.objects[r.owner[-2]][0] if len(r.owner) > 1 else None
    if parent == "moDrSheet":
        r.raw(76)                        # sheet folder settings, then 17 typed lists (tables in the first;
        _lists(r, 17)                    # ann-ladder A07 BOM, A09 revision table)
    elif parent in ("moAbsoluteView", "moUnfoldedView", "moDetailView", "moSectionAssemView", "moAuxiliaryView", "moOverlayView"):
        _lists(r, 16)                    # dimensions in the 6th, model geometry in the 16th, ...
    else:
        raise_unknown(r, "moDetailFolder_c under %s" % parent)

@cls("moNoteData_c")
def note_data(r):
    """grammar.py's layout; a note in a view may sit on a model point (moParametricPoint_c)."""
    r.ptr(want=("moNodeName_c",)); r.u16()
    pt = r.ptr(want=("moAbsolutePoint_c", "moParametricPoint_c", "moLabelAttachPoint_c"))
    if pt and r.objects[pt[1]][0] == "moParametricPoint_c":
        r.raw(323)                       # leader note on a model point: annotation settings (no pointers)
    r.ptr(want=("moGenericText_c",))
    r.raw(6)
    r.ptr(want=("moAttachPointData_c",))
    r.raw(48)
    r.cstr(); r.cstr(); r.cstr()
    r.raw(26); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))
    if any(r.objects[o][0] == "moDisplayAssocNote_c" for o in r.owner):
        # an auxiliary view's label (drw-witness-06 W20/W21): its view, the label template
        # ("<VLNAME> <VLLABEL>"), 4 bytes, 15 CStrings
        r.ptr(); r.cstr(); r.raw(4)
        for _ in range(15):
            r.cstr()



def _lists(r, n):
    """n typed object lists, each a u16 count and that many objects. A component profile chained inside
    another (assembly views) counts as one of its list's items (see comp_profile)."""
    for _ in range(n):
        left = r.u16()
        while left > 0:
            r.chained = 0
            r.ptr()
            left -= 1 + r.chained
            r.chained = 0
        if left < 0:
            raise_unknown(r, "typed list with more chained items than its count")


@cls("moCompProfile_c")
def comp_profile(r):
    """grammar.py's layout; its 30-byte tail is 15 more typed lists (center lines in the first)."""
    r.ptr(want=("moChainComponent_c",))
    r.raw(59)
    # NULL in part drawings. An assembly view (ann-ladder RT1) chains its next component's profile here,
    # and this profile then ends: the last profile of the chain carries the 44 bytes and the lists.
    if r.ptr(want=("moDisplayProfileFeature_c",)) is not None:
        r.chained = getattr(r, "chained", 0) + 1
        return
    r.raw(44)
    r.note("cmark_count")
    for _ in range(r.u16()):             # center marks
        r.ptr()
    _lists(r, 15)


@cls("moDisplayCenterLine_c", "moDisplaySFSymbol_c", "moDisplayGtol_c", "moDisplayDatumTag_c",
     "moDisplayBalloon_c", "moDisplayTable_c")
def display_plain_more(r):
    grammar.display_head(r)              # NULL, folder, view, then the component


@cls("sgLineHandle", "sgPointHandle")
def sketch_handle(r):
    r.raw(10)                            # id, -1, 0



@cls("moCenterLineBetweenLines_c")
def center_line_between_lines(r):
    """Center line between two model edges: name, sketch handles, then per edge its reference and its
    backed-up line, then 421 bytes of settings (no pointers)."""
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.raw(10); r.u16()
    while r.is_tag(r.p) and _tag_class(r) in ("sgLineHandle", "sgPointHandle"):
        r.ptr()
    for _ in range(2):
        r.ptr(want=("moSketchExtRef_w",))
        r.ptr(want=("moLineBackedUpData_c",)); r.raw(8)
    r.raw(421)


def _tag_class(r):
    v = r.peek16()
    if v == 0xffff:
        return r.d[r.p + 6:r.p + 6 + r.peek16(4)].decode("ascii", "replace")
    if v & 0x8000:
        return r.classes.get(v & 0x7fff)
    return r.objects.get(v, (None,))[0]


@cls("moSketchExtRef_w")
def sketch_ext_ref(r):
    r.ptr(want=("moCompEdge_c",)); r.raw(154)


@cls("moLineBackedUpData_c")
def line_backed_up(r):
    r.ptr(want=("moPointBackedUpData_c",)); r.ptr(want=("moPointBackedUpData_c",))


@cls("moPointBackedUpData_c")
def point_backed_up(r):
    r.raw(24)


@cls("moRefPlane_c")
def ref_plane(r):
    """grammar.py's layout, except that a view's plane (flag 0) has 74 bytes before its plane data: the
    data is the plane's own object, not the next view feature (grammar.py read it as the view's).
    An unnamed plane (a section cut's plane, NULL node name) has 16 bytes, a CString and 4 bytes first."""
    if r.peek16() == 0:
        r.ptr(); r.raw(16); r.cstr(); r.raw(4)
        r.raw(51); r.cstr(); r.raw(66)
    else:
        feature_base(r)
    r.raw(56); f = r.u32()
    if f not in (0, 1): raise_unknown(r, "moRefPlane_c flag %d" % f)
    r.raw(92 if f else 74)               # flag 1: plus a size (two doubles)
    r.ptr(want=("moAbsoluteRefPlnData_c", "moDrawingRefPlnData_c", "moDefaultRefPlnData_c"))


@cls("moAbsoluteView", "moUnfoldedView", "moDetailView", "moAuxiliaryView", "moOverlayView")
def absolute_view(r):
    """A view: its features (detail folder, then per sketch a plane with its data and the sketch's profile
    feature), then the view settings. The first field is a u16 count of broken-out sections
    (moSectionPartViewData_c objects, drw-witness-06 W23/W24); 0 reads the same as the NULL pointer
    grammar.py had there."""
    t = r.peek16()
    if 0 < t < 0x10 and r.is_tag(r.p + 2):
        for _ in range(r.u16()):
            r.ptr(want=("moSectionPartViewData_c",))
    else:
        r.ptr()
    r.ptr(want=("moNodeName_c",))
    r.u16()
    r.note("view_feature_count")
    for _ in range(r.u16()):
        r.ptr()
    r.note("view_features_end")          # a new view feature (a detail circle's folder) goes here
    view_tail(r)



@cls("moSFSymbol_c")
def sf_symbol(r):
    """Surface finish symbol: name, its point, annotation settings, the 10 texts (InsertSurfaceFinishSymbol3
    order), its attach data, position and settings, its favorite handle."""
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.ptr(want=("moParametricPoint_c", "moAbsolutePoint_c"))
    r.raw(331)
    for _ in range(10):
        r.cstr()
    r.u32(); r.cstr(); r.raw(219)
    r.ptr(want=("moAttachPointData_c",))
    r.raw(139); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))


@cls("moFR_c")
def fr(r):
    """The part (moExtObject_c, new or a reference), then a u32 and 8 bytes. grammar.py gave the u32 to a new
    part object; it belongs here, so a part object moved between a new and a reference site keeps its size."""
    r.ptr(want=("moExtObject_c",))
    r.raw(4); r.raw(8)



def _part_tag_next(r):
    t = r.peek16()
    if t == 0xffff:
        return r.d[r.p + 6:r.p + 19] == b"moExtObject_c"
    return bool(t & 0x8000) and r.classes.get(t & 0x7fff) == "moExtObject_c"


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
        r.u32(); r.u32(); r.cstr(); r.raw(16)
        # a last u32 (seen 0x67) on a part that is not followed by another part; a drawing that holds views of
        # two parts writes the first part's list entry without it, and the next u16 is then the next part's tag
        if not in_fr and not _part_tag_next(r):
            r.raw(4)
    elif kind == 4 and not in_fr:
        r.u32(); r.u32(); r.cstr(); r.raw(13)
        r.raw(45); r.ptr(); r.raw(3)     # list (suObList, empty in measured drawings)
    elif kind == 4:                      # this drawing, inside a moFR_c (an assembly view under a BOM table,
        r.u32(); r.u32(); r.cstr(); r.raw(16)   # ann-ladder RT1-A07)
    else:
        raise_unknown(r, "moExtObject_c kind %d" % kind)



@cls("sgArcHandle")
def arc_handle(r):
    r.raw(10)                            # id, -1, 0 (as line and point handles)


@cls("moDetailCircle_c")
def detail_circle(r):
    """A detail view's circle on its parent view: feature settings, the label letter, its sketch, its handles
    (circle), then 121 bytes (circle centre and points, settings; no pointers)."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(64)
    r.cstr()                             # label letter
    r.raw(128)
    r.ptr(want=("sgSketch",))
    for _ in range(r.u16()):
        r.ptr(want=("sgArcHandle", "sgLineHandle", "sgPointHandle"))
    r.raw(121)


@cls("moDetailViewLabel_c", "moSectionViewLabel_c")
def detail_view_label(r):
    """A detail view's label note ("DETAIL A SCALE 2 : 1"): settings, its note, its view, the label template
    ("<VLNAME> <VLLABEL>..."), 4 bytes, then 15 texts (name, letter, scale word, scale value, 11 empty).
    The u32 after the first 2 bytes is the map index of the view's annotation folder, written as a plain
    number: SOLIDWORKS renumbers it like a reference (witness W01 on RtPlate-L08: 572 -> 552)."""
    r.raw(2); renumber_index(r, want=("moDetailFolder_c",))
    r.ptr(want=("moCompNote_c",))
    r.ptr(want=("moDetailView", "moAbsoluteView", "moSectionAssemView"))
    r.cstr(); r.raw(4)
    for _ in range(15):
        r.cstr()
    if r.objects[r.owner[-1]][0] == "moSectionViewLabel_c":
        r.raw(4)                         # a section view's label: 4 more bytes (zero in L08/L09)


@cls("moLabelAttachPoint_c")
def label_attach_point(r):
    """A view label's position: settings, its view, settings."""
    r.raw(52); r.ptr(); r.raw(111)


@cls("moTextDataLabel_c")
def text_data_label(r):
    """A label field inside a note's text (<VLLABEL> -> "DETAIL"): settings, two texts, its own text list."""
    r.raw(40); r.cstr(); r.cstr()
    r.ptr(want=("moGenTextDataList_c",))


@cls("moGenTextDataList_c")
def gen_text_data_list(r):
    """grammar.py's layout; a label field's own text list (inside moTextDataLabel_c) has no display object."""
    r.ptr(want=("suObArray",))
    r.raw(40)
    if r.objects[r.owner[-2]][0] != "moTextDataLabel_c":
        r.ptr()


def view_tail(r):
    """grammar.py's view_tail, with the 294 bytes after the detail folder split where a detail view differs:
    its label list (moDetailViewLabel_c) and its circle (moCompDetailCircle_c), each empty/NULL in other views.
    A u32 flag there adds 4 bytes (1 in model views, 0 in the detail views measured)."""
    r.raw(47); r.cstr(); r.raw(66)
    r.raw(2); grammar.xform(r); r.u8(); grammar.xform(r); r.u8(); grammar.xform(r)
    r.raw(105)
    if r.peek16() == 2:                  # a hidden view (drwprops-w02-c W67, viewhide.py): its sheet point (x, y, 0,
        r.u16(); r.raw(32)               # 1.0) and model offset times scale (tx, ty, tz, k), 68 bytes before the
        if r.u16() != 0:                 # u16 0 every view has
            raise_unknown(r, "hidden view record")
        r.raw(32)
    r.raw(2)
    r.cstr()
    r.raw(5)
    for _ in range(3):                   # three u8-counted lists of the view's sketch profile features
        for _ in range(r.u8()):          # (1, 0, 1 in plain views; 1, 1, 1 with an A03 center-line sketch)
            r.ptr()
    r.note("view_model_ref")             # a broken-out section's part reference is inserted here
    x = r.ptr()
    if x and x[0] == "obj" and r.objects[x[1]][0] == "moReferenceEmbedded_c" and \
            r.objects[r.owner[-1]][0] != "moSectionAssemView":
        r.ptr()                          # a broken-out section's part reference comes first (written new),
                                         # then the view's own model reference as before (W23/W24)
    section = r.objects[r.owner[-1]][0] == "moSectionAssemView"
    if section:                          # a section view: its cut assembly before the alignment
        r.ptr(want=("moSectionAssem_c",))
    r.ptr()
    r.raw(20); r.ptr()
    r.ptr(want=("moFR_c",))              # NULL; an assembly view under a BOM table (ann-ladder RT1-A07): a
                                         # file reference (moFR_c) to this drawing
    for _ in range(r.u16()):
        r.ptr(want=("moDetailViewLabel_c", "moSectionViewLabel_c", "moDisplayAssocNote_c"))
    r.raw(34); r.raw(8)
    n = r.peek16()
    if 0 < n < 16 and r.is_tag(r.p + 2):  # an alternate position view (moOverlayView, drw-witness-10b W60/W61):
        r.u16()                          # 2 holders of the overlay's line fonts; 0 elsewhere (read as the
        for _ in range(n):               # 90 raw bytes before, which some views need: ann-ladder RT1-A07)
            r.ptr(want=("moComponentPropertyHolder",))
    else:
        r.raw(2)
    r.raw(80)
    f = r.u32()
    if f not in (0, 1):
        raise_unknown(r, "view flag %d" % f)
    r.raw(1)
    n = r.u32()                          # a broken view (drw-witness-08b W52/W53): its 2 break points (x, y, z)
    r.raw(24 * n)                        # per break line pair; 0 in every other view
    r.raw(4 * f + 40)
    r.ptr(want=("moCompDetailCircle_c",))
    r.raw(10)
    if n:
        r.raw(32)                        # a broken view: 4 more doubles (the unbroken view's box)
    r.raw(61)
    n = r.u32()                          # items (index, 0x00eed1ca): 1 in part views, one per
    r.raw(8 * n)                         # component in an assembly view (ann-ladder RT1: 6)
    r.raw(28)
    r.cstr(); r.raw(2); r.cstr(); r.raw(136); r.cstr()
    r.raw(8)
    if r.objects[r.owner[-1]][0] == "moOverlayView":
        return                           # an alternate position view ends here: it is a feature of its
                                         # parent view (W60/W61), which carries the parent's view tail next
    parent = r.ptr()
    if r.objects[r.owner[-1]][0] == "moDetailView":
        if not parent:
            raise_unknown(r, "detail view without a parent view")
        return                           # a detail view ends at its parent view (no orientation text)
    if section:                          # a section view: a CString and 54 bytes after its parent view
        r.cstr(); r.raw(54)
        return
    if parent:
        r.u16(); r.cstr(); r.raw(42)
    else:
        r.cstr(); r.raw(13)
    if r.objects[r.owner[-1]][0] == "moAuxiliaryView":
        # an auxiliary view (drw-witness-06 W20/W21): the parent-view edge it is normal to (a face/edge
        # reference) and 136 bytes (its direction frame)
        r.ptr(want=("moGeneralSurfRef_w",))
        r.raw(136)


@cls("moComponentPropertyHolder")
def component_property_holder(r):
    """An alternate position view's display override (W60/W61): 36 bytes of settings (property ids 0x80a8,
    0x80aa, 0x80ac and their values, an empty CString, two ids), then its properties."""
    r.raw(36)
    r.count += 3                         # 3 map entries SOLIDWORKS counts in these 36 bytes (W60/W61: 3 and only 3 lets every later reference resolve)
    r.ptr(want=("moComponentProperty",))


@cls("moComponentProperty")
def component_property(r):
    """One line font per edge type (31 in W60/W61, each "PHANTOM" with a width of -1: CString, 8 bytes),
    then 40 bytes of settings."""
    while r.d[r.p:r.p + 3] == b"\xff\xfe\xff":
        r.cstr(); r.raw(8)
    r.raw(40)


@cls("moCompDetailCircle_c")
def comp_detail_circle(r):
    """A detail view's own record of its circle: a unit, settings."""
    r.ptr(want=("moUnitComponent_c",)); r.raw(85)


def _sketch_records(r, body, handle_at=None):
    for _ in range(r.u32()):
        r.raw(6); r.u32(); r.raw(35)         # separator, entity id, entity settings
        r.ptr()                              # the entity's model reference (NULL for drawn entities)
        if handle_at is None:
            r.raw(body)
        else:                                # a point: its handle (sgPointHandle or sgLineHandle, NULL if none)
            r.raw(handle_at); r.ptr(want=("sgPointHandle", "sgLineHandle")); r.raw(body - handle_at - 2)


@cls("sgSketch")
def sketch(r):
    """Sketch entities, measured on the drawing ladder (replaces grammar.py's skip to the next tag):
    points (95-byte bodies), lines (45), two lists that must be empty, arcs (65); 40 bytes of empty lists;
    entity handles (a section view's cutting line, an origin sketch's point: 40 bytes, an sgLineHandle or sgPointHandle, 2 bytes each); 12 bytes of
    empty lists; then the two object lists grammar.py reads."""
    r.note("sketch_points"); _sketch_records(r, 95, handle_at=49)
    r.note("sketch_lines"); _sketch_records(r, 45)
    for what in ("third", "fourth"):
        if r.u32():
            raise_unknown(r, "sgSketch with entities in its %s list" % what)
    _sketch_records(r, 65)
    if any(r.raw(40)):
        raise_unknown(r, "sgSketch with entities after its arcs")
    # relations: 40 bytes, a handle, 2 bytes (types 4, 17: cutting lines, origin points), or, in ann-ladder A03
    # center-line sketches, 2 more bytes before the count and relations of types 9/12/32 (40 bytes holding
    # the type and entity count, that many handles, 2 bytes, 40 bytes); then 12 empty bytes (10 there)
    shifted = r.peek16() == 0 and struct.unpack_from("<I", r.d, r.p + 2)[0] != 0
    if shifted:
        r.raw(2)
    n = r.u32()
    last2 = b"\0\0"
    for _ in range(n):
        head = r.raw(40)
        kind, ents, flag = struct.unpack_from("<I2H", head, 26)
        if flag not in (0, 1):           # 1: the relations of a deleted center line (ann-witness-02 W18)
            raise_unknown(r, "sketch relation type %d with flag %d" % (kind, flag))
        if not shifted:                  # as before (types 4 and 17 measured)
            r.ptr(want=("sgLineHandle", "sgPointHandle")); last2 = r.raw(2)
        elif kind in (9, 12, 32) and ents == 2:
            for _ in range(ents):
                r.ptr(want=("sgLineHandle", "sgPointHandle"))
            r.raw(2); r.raw(40)
        else:
            raise_unknown(r, "sketch relation type %d with %d entities" % (kind, ents))
    if not shifted:
        # a second list of two-entity relations, its u32 count straddling the last record's 2 bytes (0 until
        # drw-witness-08c: a crop rectangle's perpendicular corner, type 14, on 3 of 4 parts): 40 bytes, two
        # handles, 2 bytes, 40 bytes each, as the shifted layout's types 9/12/32; then 10 empty bytes
        n2 = int.from_bytes(last2 + r.raw(2), "little") if n else int.from_bytes(r.raw(4)[:4], "little")
        for _ in range(n2):
            head = r.raw(40)
            kind = struct.unpack_from("<I", head, 26)[0]
            if kind != 14:
                raise_unknown(r, "sketch two-entity relation type %d" % kind)
            r.ptr(want=("sgLineHandle", "sgPointHandle")); r.ptr(want=("sgLineHandle", "sgPointHandle"))
            r.raw(2); r.raw(40)
        if n == 0 and n2 == 0:
            r.p -= 2                     # no records: the 12 empty bytes as before
    if any(r.raw(10)):
        raise_unknown(r, "sgSketch with entities after its relations")
    a = r.p; r.ptr(want=("suObList",))
    if r.d[a + 2:a + 4] != b"\0\0": raise_unknown(r, "sgSketch with entities")
    r.note("sketch_next_ids", r.p + 18)  # u32 next point id, u32 next line id
    r.raw(88); r.cstr()
    r.note("sketch_edit_count", r.p + 42)   # u32: +6 when SOLIDWORKS deletes a center mark's lines, +2 on an add
    r.raw(78)
    a = r.p; r.ptr(want=("suObList",))
    if r.d[a + 2:a + 4] != b"\0\0": raise_unknown(r, "sgSketch with entities")
    r.raw(61)


@cls("moDrSectionLine_c")
def section_line(r):
    """A section view's cutting line in its parent view: feature settings, the label letter, settings, its
    sketch and line handle, the line's settings (doubles), its segment markers, settings. Measured on the
    six L08/L09 ladder drawings (one marker each)."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(64)
    r.cstr()                             # label letter
    r.raw(134)
    r.ptr(want=("sgSketch",))
    r.ptr(want=("sgLineHandle",))
    r.raw(196)
    for _ in range(r.u16()):
        r.ptr(want=("sgSegmentMarker",))
    r.raw(54)


@cls("sgSegmentMarker")
def segment_marker(r):
    """A cutting line segment: its two end points (x, y, z doubles each)."""
    r.raw(48)


@cls("moSectionAssemView")
def section_view(r):
    """A section view: a u16, then the view layout of absolute_view whose first pointer is the section data
    (moSectionAssemblyViewData_c)."""
    r.u16()
    absolute_view(r)


@cls("moDefaultRefPlnData_c")
def default_ref_pln_data(r):
    """A default plane's data (Front/Top/Right in a section view's assembly): 48 bytes, a rotation flag, then
    120 bytes plus the rotation (9 doubles) when the flag is set."""
    r.raw(48); f = r.u8()
    if f not in (0, 1): raise_unknown(r, "moDefaultRefPlnData_c flag %d" % f)
    r.raw(120 + 72 * f)


grammar.G["moOriginProfileFeature_c"] = grammar.G["moProfileFeature_c"]   # the Origin sketch, same layout


@cls("moGhostProfileFeature_c")
def ghost_profile_feature(r):
    """A jagged Crop View's outline sketch (drw-witness-08c W54, 4 parts): the moProfileFeature_c layout with a
    ghost sketch (sgGhostSketch) in place of the sketch."""
    grammar.feature_base(r)
    r.raw(12)
    r.ptr(want=("sgGhostSketch",))
    r.ptr(want=("moCompRefPlane_c",))   # the sketch plane


def _empty_list(r, what):
    a = r.p; r.ptr(want=("suObList",))
    if r.d[a + 2:a + 4] != b"\0\0": raise_unknown(r, "%s with entities in a list" % what)


@cls("sgGhostSketch")
def ghost_sketch(r):
    """The jagged crop's ghost sketch: point records (6 bytes, id, 33 bytes, a model reference, 50 bytes: x, y,
    ...), spline records (6 bytes, id, 33 bytes, a reference, 20 bytes, the spline's cptsSplineList_c), 110
    bytes of settings, then the sgSketch tail (empty list, 88 bytes, a CString, 78 bytes, empty list) and 65
    bytes. Measured on W54 of 4 parts (1 point, 1 spline each)."""
    for _ in range(r.u32()):
        r.raw(6); r.u32(); r.raw(33); r.ptr(); r.raw(50)
    for _ in range(r.u32()):
        r.raw(6); r.u32(); r.raw(33); r.ptr(); r.raw(20)
        r.ptr(want=("cptsSplineList_c",))
    r.raw(110)
    _empty_list(r, "sgGhostSketch")
    r.raw(88); r.cstr(); r.raw(78)
    _empty_list(r, "sgGhostSketch")
    r.raw(65)


@cls("cptsSplineList_c")
def spline_list(r):
    """A ghost sketch spline: its point handles (sgPointHandle), 84 bytes, a u16, the knots (u32 count,
    doubles), the control points (u32 count, x y z doubles). W54: 2 handles, 10 knots, 6 control points."""
    for _ in range(r.u16()):
        r.ptr(want=("sgPointHandle",))
    r.raw(84); r.u16()
    r.raw(8 * r.u32())
    r.raw(24 * r.u32())


INDEX_NOTE = "index_u32"                 # renumber.INDEX_NOTE


def renumber_index(r, want):
    """A u32 field that holds an object's map index as a plain number: noted (renumber.INDEX_NOTE) so that
    every structural edit renumbers it with the references."""
    at = r.p
    v = r.u32()
    if v not in r.objects or r.objects[v][0] not in want:
        r.p = at
        raise_unknown(r, "index field %d is not a %s" % (v, "/".join(want)))
    r.note(INDEX_NOTE, at)


def _inside(r, name):
    return any(r.objects[o][0] == name for o in r.owner[:-1])


@cls("moReferenceInternal_c", "moReferenceEmbedded_c")
def reference_internal(r):
    """grammar.py's layout; inside a section view's assembly (moSectionAssem_c) the tail after the external
    feature is 8 bytes, two CStrings and 40 bytes (measured on the six L08/L09 drawings)."""
    feature_base(r)
    r.raw(33); f = r.u8()                # 1: a box follows (10 doubles); 0 in a BOM's assembly reference
    if f not in (0, 1):
        raise_unknown(r, "moReferenceInternal_c box flag %d" % f)
    r.raw(80 * f); r.ptr()
    r.raw(8); r.cstr()
    r.raw(68); r.ptr()
    if _inside(r, "moSectionAssem_c") or r.objects[r.owner[-1]][0] == "moReferenceEmbedded_c":
        r.raw(8); r.cstr(); r.cstr(); r.raw(40)
    else:
        r.raw(4); r.cstr(); r.cstr(); r.raw(44)
        # the assembly's component features this reference goes through: new objects when it is their first
        # use (ann-ladder RT1-A04), references to them later (RT1-A08 balloon on a component face)
        # (the u32 after them may hold the index of the feature being read, which is not a reference)
        while _tag_class(r) == "moExtFeature_c" and r.peek16() not in r.owner:
            if r.ptr(want=("moExtFeature_c",))[0] == "ref":
                r.listed_refs = getattr(r, "listed_refs", 0) + 1
        r.raw(4); r.cstr(); r.raw(4)


@cls("moChainComponent_c")
def chain_component(r):
    """The owning document (a reference: the drawing, or a section view's assembly), the reference chain,
    a u32 and two object pointers (NULL in the drawing; an suObArray and an su_CWordArray inside a section
    view's assembly, where the component ends there), then 76 bytes. grammar.py read the document reference
    as a u16 and the rest as 84 bytes."""
    r.ptr(); r.ptr(want=("moReferenceChain_c",))
    r.u32(); r.ptr(want=("suObArray",)); r.ptr(want=("su_CWordArray",))
    if not _inside(r, "moSectionAssem_c"):
        r.raw(76)


@cls("moReferenceChain_c")
def reference_chain(r):
    """grammar.py's layout; inside a section view's assembly 12 more bytes follow (a u32, a CString, a u32)."""
    r.ptr(); r.ptr(want=("moExtFeatureList_c",))
    if _inside(r, "moSectionAssem_c"):
        r.u32(); r.cstr(); r.u32()


@cls("su_CWordArray")
def cword_array(r):
    for _ in range(r.u16()):
        r.u16()


@cls("moDisplayDistanceDim_c", "moDisplayRadialDim_c", "moDisplayAngularDim_c")
def display_dim(r):
    """grammar_dims' layout, with the pointer inside its 102 bytes after the handle read as a pointer: the
    dimension's own model dimension (ParallelPlaneDistanceDim_c) in a section view's assembly, NULL in the
    measured drawing dimensions."""
    r.ptr(); r.ptr()
    r.raw(412); r.cstr()
    r.f64(3)
    r.raw(108)
    r.ptr(want=("moRefDimHandle_c", "moSkDimHandleRadial_c", "moRefDimHandleAngular_c", "moSkDimHandle_c",
                "moSkDimHandleAngular_c", "moFeatureDimHandle_c"))
    r.raw(82); r.ptr(want=("ParallelPlaneDistanceDim_c", "ThreeDRadialOrDiameterDim_c", "AngleDim_c")); r.raw(18)
    r.cstr(); r.cstr(); r.cstr(); r.cstr()
    r.raw(262); r.cstr(); r.raw(40); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))
    r.raw(38)
    backup = r.ptr(want=("moDimBackupDef_c",))
    kind = r.objects[r.owner[-1]][0]
    if kind == "moDisplayAngularDim_c":
        r.raw(89)
    elif kind == "moDisplayRadialDim_c":
        r.raw(106); r.cstr(); r.raw(18)
    elif backup:
        r.raw(54)
    else:                                # no backup (a section view assembly's cut depth): 2 bytes shorter
        r.raw(52)


_length_parameter = grammar.G["moLengthParameter_c"]


@cls("moLengthParameter_c", "moAngleParameter_c")
def length_parameter(r):
    """grammar_dims' layout; a section view's assembly cut depth (D1 of Section1) has 89 bytes after its value
    and its draft angle 91 (the drawing's reference dimensions have 109 and 85). Measured on the six L08/L09 drawings."""
    if _inside(r, "moSectionAssem_c"):
        r.node_without_parent = True
        r.ptr(want=("moNodeName_c",))
        r.f64()
        r.raw(89 if r.objects[r.owner[-1]][0] == "moLengthParameter_c" else 91)   # angle (draft): 91
        return
    _length_parameter(r)


grammar.G["AngleDim_c"] = grammar.G["ParallelPlaneDistanceDim_c"]   # a model angle (draft angle): same layout


def _end_text(r):
    r.cstr(); r.cstr(); r.raw(12); r.cstr(); r.raw(40); r.cstr(); r.raw(54)


@cls("moEndSpec_c")
def end_spec(r):
    """A cut's end condition (Section1 in a section view's assembly): 24 bytes, its depth dimensions (two
    displayed distances, each followed by its texts), 38 bytes, its draft angles (displayed angles, each
    followed by 27 bytes, a CString and 89 bytes; a NULL pointer ends them), 30 bytes, the start condition
    (moFromEndSpec_c). Measured on the three L08 drawings."""
    r.raw(24)
    for _ in range(2):
        r.ptr(want=("moDisplayDistanceDim_c",)); _end_text(r)
    r.raw(38)
    while r.ptr(want=("moDisplayAngularDim_c",)):
        r.raw(27); r.cstr(); r.raw(89)
    r.raw(30)
    r.ptr(want=("moFromEndSpec_c",))


@cls("moAsmFeatData_c")
def asm_feat_data(r):
    """An assembly feature's data (a section view's cut): a u32, its components (suObArray of
    moChainComponent_c), 18 bytes, its end condition."""
    r.u32(); r.ptr(want=("suObArray",))
    r.raw(18); r.ptr(want=("moEndSpec_c",))


@cls("moFromEndSpec_c")
def from_end_spec(r):
    r.raw(67)


@cls("moView_c")
def named_view(r):
    """A named view (*Front, *Full Sheet, ...): name, a flag, then 121 bytes, plus a rotation (9 doubles) when the flag is set
    (rotated model views of a section view's assembly: *Back, *Left, ...)."""
    r.cstr(); f = r.u8()
    if f not in (0, 1): raise_unknown(r, "moView_c flag %d" % f)
    r.raw(121 + 72 * f)


@cls("moAmbientLight_c")
def ambient_light(r):
    feature_base(r); r.raw(104)


@cls("moDirectionLight_c")
def direction_light(r):
    feature_base(r); r.raw(144)


# ---- a section view's embedded assembly (measured on the six L08/L09 ladder drawings) ----

@cls("moSectionAssemblyViewData_c")
def section_view_data(r):
    """A section view's data: its assembly (the part with the cut), then its own record of the cutting line."""
    r.ptr(want=("moSectionAssem_c",))
    r.ptr(want=("moCompSectionLine_c",))


@cls("moSectionAssem_c")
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
    r.ptr(want=("moSketchBlockMgr_c",))
    for _ in range(15):
        r.ptr()
    r.ptr(want=("suObList",))
    r.raw(4); r.cstr(); r.cstr(); r.raw(32)
    r.ptr(want=("moAssemblyTimings_c",))


@cls("moHeader_c")
def header(r):
    """grammar.py's layout; a section view's assembly header has 150 bytes of settings (the drawing's 175)."""
    r.u32(); r.ptr(); r.ptr()
    r.note("log_list_at")
    r.ptr()
    r.note("next_feature_id")
    r.u32(); r.u32()
    r.ptr()
    if len(r.owner) > 1 and r.objects[r.owner[-2]][0] == "moSectionAssem_c":
        r.raw(150)
    else:
        r.raw(167 if getattr(r, "header2", False) else 175)


@cls("moVisualProperties_c")
def visual_properties(r):
    r.raw(156)


@cls("moUnitComponent_c")
def unit_component(r):
    """Its document (a reference: the drawing, or a section view's assembly; grammar.py read it as raw), 4 bytes."""
    r.ptr(); r.raw(4)


@cls("moEqnFolder_c")
def eqn_folder(r):
    feature_base(r); r.raw(6)


@cls("moSection_c")
def section_cut(r):
    """The section view assembly's cut: name, 4 bytes, its sketch (moProfileFeature_c), the rest of the
    feature settings (47 bytes, a CString, 66 bytes), 96 bytes, its assembly feature data."""
    r.ptr(want=("moNodeName_c",)); r.raw(4)
    r.ptr(want=("moProfileFeature_c",))
    r.raw(47); r.cstr(); r.raw(66)
    r.raw(96)
    r.ptr(want=("moAsmFeatData_c",))


@cls("moAssemblyTimings_c")
def assembly_timings(r):
    r.raw(42)


@cls("moCompSectionLine_c")
def comp_section_line(r):
    """The section view's record of its cutting line: its unit, 97 bytes, an object list, the parent view,
    12 bytes, the cut's name, 58 bytes."""
    r.ptr(want=("moUnitComponent_c",)); r.raw(97)
    r.ptr(want=("suObList",)); r.ptr()
    r.raw(12); r.cstr(); r.raw(58)


@cls("moDrwCompPropMgr_c")
def drw_comp_prop_mgr(r):
    """grammar.py's layout; the count is of all referenced models, chained ones included."""
    r.u16()
    n = r.u32()
    r.ref_models = 0
    while r.ref_models < n:
        r.ptr(want=("moReferenceModel_c",))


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
    for _ in range(256 if names is not None and names is not False else 0):
        if ALT_RESAVE and r.d[r.p:r.p + 3] == b"\xff\xfe\xff" and r.d[r.p + 3] < 0xff:
            n = r.d[r.p + 3]
            here = bytes(r.d[r.p + 4:r.p + 4 + 2 * n]).decode("utf-16-le", "replace")
            if re.search(r"\$\$[1-9]\d*$", here):
                r.cstr()                 # SOLIDWORKS's re-save of an alternate position drawing (drwaltpos-w01
                break                    # W00/W64-W66): no empty "<title>$$0" block, "<title>$$1" comes first
        name = r.cstr()
        if name.endswith("$$0"):
            break
        r.u32()
        if r.is_tag(r.p):                # a broken-out section's cut part (W23/W24): per name, records of
            q = _next_name(r, name, tail=True)   # classes its part model declared; read by their tags
            opaque(r, q)
            if r.d[q:q + 3] != b"\xff\xfe\xff":
                break                    # SOLIDWORKS's re-save (drwbo-e2e-01): no "<title>$$0" name after them
    else:
        if names is not None and names is not False:
            raise_unknown(r, "moReferenceModel_c names without <title>$$0")
    r.note("model_entries")
    while names is not False:
        for _ in range(r.u32()):
            r.cstr(); r.u32(); r.ptr(want=("moEdgeRef_c",))
            r.raw(14)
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


@cls("moExtFeature_c")
def ext_feature(r):
    """grammar.py's layout. An assembly component (ann-ladder RT1: "RtBracket-1") has no model reference;
    a u32 (-1) follows then."""
    r.ptr(); r.ptr()                     # document path and title handles
    r.u16(); r.u8(); r.u32(); r.cstr(); r.cstr(); r.cstr(); r.u8(); r.cstr(); r.raw(9)
    r.ptr(want=("moCStringHandle_c",))   # instance name
    if r.ptr() is None:                  # the model reference (moReferenceInternal_c)
        r.u32()


@cls("moExtFeatureList_c")
def ext_feature_list(r):
    """grammar.py's layout. A path through an assembly may end with a u32 (1, 2, 10, 19, 95 seen), a CString
    (empty) and a u32 (-1) (ann-ladder RT1)."""
    n = r.u16(); r.u16()
    # an item's model reference may itself write the following component features (ann-ladder RT1-A04, a
    # note on a component's edge); they count as items, and the list then has no tail
    done = nested = 0
    while done < n:
        before = sum(1 for c, _o in r.objects.values() if c == "moExtFeature_c")
        refs_before = getattr(r, "listed_refs", 0)
        got = r.ptr(want=("moExtFeature_c",))
        made = sum(1 for c, _o in r.objects.values() if c == "moExtFeature_c") - before
        listed = getattr(r, "listed_refs", 0) - refs_before   # the following items, listed as references
        done += max(1, made, 1 + listed)                       # by the item's model reference (RT1-A08)
        nested += max(0, made - 1, listed)
    if done != n:
        raise_unknown(r, "moExtFeatureList_c of %d holding %d features" % (n, done))
    # the tail (u32, CString, u32) follows paths through an assembly; it is absent in parts and when the
    # model reference written inside the list already ended with it (moReferenceInternal_c's own tail)
    # (inside a section view's assembly the same 12 bytes are moReferenceChain_c's)
    if r.d[r.p + 4:r.p + 7] == b"\xff\xfe\xff" and not _inside(r, "moSectionAssem_c"):
        r.u32(); r.cstr(); r.u32()


@cls("moHoleWizardInfo_c")
def hole_wizard_info(r):
    """An assembly's hole wizard record in its model list (ann-ladder RT1, two alike): settings and empty
    texts, then the model's "<title>$$0"."""
    r.raw(40); r.cstr(); r.cstr(); r.cstr()
    r.raw(36); r.cstr(); r.cstr()
    r.raw(8); r.cstr(); r.cstr()
    r.raw(120); r.cstr()
    r.raw(50); r.cstr()


@cls("sgExtEnt_c")
def ext_ent(r):
    """A sketch entity's model reference (ann-ladder A03 center lines): the model edge it follows, 34 bytes,
    its backed-up line (as moCenterLineBetweenLines_c), 8 bytes, a u32, 2 bytes and its kind ("Edge")."""
    r.ptr(want=("moSketchExtRef_w",))
    r.raw(34)
    r.ptr(want=("moLineBackedUpData_c",)); r.raw(8)
    # the view's map index as a plain u32 (always the owning view on the ladder and the r5 witnesses, 216 of
    # 216; SOLIDWORKS renumbers it when objects before it are deleted: W12 GD&T deleted, 651 -> 618)
    renumber_index(r, want=("moAbsoluteView", "moUnfoldedView", "moDetailView", "moSectionAssemView"))
    r.raw(2); r.cstr()


@cls("moCompGtol_c")
def comp_gtol(r):
    """A GD&T frame's component (ann-ladder A06): as moCompNote_c, 82 bytes, then its data."""
    r.raw(82); r.ptr(want=("moGtolData_c",))


@cls("moGtolData_c")
def gtol_data(r):
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.ptr(want=("moParametricPoint_c", "moAbsolutePoint_c"))
    r.raw(323); r.cstr(); r.raw(128)     # annotation settings (as a note on a model point), text, settings
    for _ in range(r.u32()):             # frames (rows)
        r.ptr(want=("moGtolFrame_c",))
    r.raw(30); r.cstr(); r.cstr(); r.cstr(); r.cstr()
    r.raw(1); r.cstr(); r.cstr()
    r.raw(92); r.ptr(want=("moAttachPointData_c",))
    r.raw(42); n = r.u32()
    r.raw(48 * n)                        # 48 bytes per item: 1 in A06, 2 in A07 (same frame)
    r.raw(120); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))


@cls("moGtolFrame_c")
def gtol_frame(r):
    """One GD&T row: its symbol, two tolerance boxes, three datum boxes (ann-ladder A06), then settings."""
    r.ptr(want=("moGtolItemCharSym_c",))
    r.ptr(want=("moGtolItemTol_c",)); r.ptr(want=("moGtolItemTol_c",))
    for _ in range(3):
        r.ptr(want=("moGtolItemDatum_c",))


@cls("moGtolItemCharSym_c")
def gtol_char_sym(r):
    r.cstr()                             # the symbol's code


@cls("moGtolItemTol_c")
def gtol_tol(r):
    r.raw(5); r.cstr(); r.cstr(); r.raw(18)   # (u8 1 when used), value, second value


@cls("moGtolItemDatum_c")
def gtol_datum(r):
    """A datum box: (u8 1 when used) its letter, then (u8 1 when it has one) its material condition modifier
    ("<MOD-MMC>", or empty), then 4 bytes (drwcensus r9: RT1 L35 datum A with MMC, S01 datum boxes with an empty
    modifier string; the old fixed 6 bytes only fitted a box without one)."""
    r.raw(4); used = r.u8(); r.raw(1)
    if used:
        r.cstr()                         # the datum letter
    modified = r.u8(); r.raw(1)
    if modified:
        r.cstr()                         # the modifier, e.g. "<MOD-MMC>"
    r.raw(4)


@cls("moDatumTag_c")
def datum_tag(r):
    """A datum tag (ann-ladder A06): name, its point on the model, settings, its text object (the letter),
    settings, attach data, a text, its favorite handle (kind 6)."""
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.ptr(want=("moParametricPoint_c", "moAbsolutePoint_c"))
    r.raw(353); r.ptr(want=("moGenericText_c",))   # settings, its text (the letter, as a note's)
    r.raw(142); r.ptr(want=("moAttachPointData_c",))
    r.raw(215); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))


# ---- sheet tables (ann-ladder A07 BOM, A09 revision table) ----

@cls("moDisplayBomTable_c", "moDisplayRevisionTable_c")
def display_table(r):
    """NULL, sheet folder, NULL, NULL, 436 bytes of table placement settings, then the table."""
    grammar.display_head(r)
    r.raw(436)
    r.ptr(want=("moAnnotationTable_c",))
    r.ptr(want=("moDisplayCellArea_c",))


@cls("moAnnotationTable_c")
def annotation_table(r):
    r.ptr(want=("moNodeName_c",))
    r.raw(12)
    r.ptr(want=("moBomGTable_c", "moRevisionTable_c"))


@cls("moRevisionTable_c")
def revision_table(r):
    for _ in range(r.u16()):
        r.ptr(want=("moRevisionTableColumn_c",))
    for _ in range(r.u16()):             # rows, each holding its first cell
        r.ptr(want=("moRevisionTableRow_c",))
    for _ in range(r.u16()):             # every cell, row by row (the first cells again as references)
        r.ptr(want=("moRevisionTableGrid_c",))
    r.raw(20)
    r.ptr(want=("moGenericText_c",))     # the table's own text settings (empty text)
    r.cstr(); r.raw(25)                 # its name ("Revision Table", "BOM Table"), ...
    r.ptr(want=("moCompFeature_c",))


@cls("moRevisionTableColumn_c")
def revision_table_column(r):
    r.raw(18); r.cstr(); r.cstr(); r.u16()       # width, ..., title, index


@cls("moBomGTable_c")
def bom_table(r):
    for _ in range(r.u16()):
        r.ptr(want=("moColumn_c",))
    for _ in range(r.u16()):             # rows, each holding its first cell
        r.ptr(want=("moRow_c",))
    for _ in range(r.u16()):             # every cell, row by row (the first cells again as references)
        r.ptr(want=("moGrid_c",))
    r.raw(20)
    r.ptr(want=("moGenericText_c",))     # the table's own text settings (empty text)
    r.cstr(); r.raw(21)                 # its name ("Revision Table", "BOM Table"), ...
    r.ptr(want=("moCompBomFeature_c",))


@cls("moColumn_c")
def table_column(r):
    r.raw(12); r.ptr(want=("moQueueBomUserData_c",))


@cls("moQueueBomUserData_c")
def bom_user_data(r):
    r.raw(12); r.cstr()


@cls("moRow_c", "moRevisionTableRow_c")
def table_row(r):
    r.raw(14)                            # height, ...
    r.ptr(want=("moGrid_c", "moRevisionTableGrid_c"))
    r.raw(26 if r.objects[r.owner[-1]][0] == "moRevisionTableRow_c" else 8)


@cls("moGrid_c", "moRevisionTableGrid_c")
def table_grid(r):
    r.raw(14)
    r.ptr(want=("moColumn_c", "moRevisionTableColumn_c"))
    r.ptr(want=("moRow_c", "moRevisionTableRow_c"))
    r.ptr(want=("moCellContent_c",))


TABLE_TEXT_OWNERS = ("moCellContent_c", "moBomGTable_c", "moRevisionTable_c")


@cls("moGenericText_c")
def generic_text_more(r):
    """grammar.py's layout; a table cell's text carries its own character format at +28 (NULL in notes)."""
    r.cstr(); r.raw(28)
    r.ptr(want=("utCharFormat_c",))
    r.raw(98)
    r.ptr(want=("moGenTextDataList_c",))
    r.raw(30); r.cstr()
    if r.objects[r.owner[-2]][0] in TABLE_TEXT_OWNERS:
        r.raw(56)                        # a table's text ends here; its cell or table carries the rest
        return
    r.raw(56)
    if _tag_class(r) == "moGenericText_c" and r.peek16() & 0x8000:
        r.ptr(want=("moGenericText_c",))     # a balloon's text ends with its lower text (ann-ladder A08)
        return
    if r.objects[r.owner[-2]][0] == "moGenericText_c":
        r.raw(16); r.cstr(); r.cstr()    # the balloon's lower text: 4 u32s, its two texts
    r.raw(81)


@cls("utCharFormat_c")
def char_format(r):
    r.cstr(); r.raw(68)                  # font name, size, weight, ...


@cls("moCellContent_c")
def cell_content(r):
    """A table cell: its text, then the map index of its grid object as a plain u32 (every cell of the r6
    witnesses and ann-ladder-04; SOLIDWORKS renumbers it when characters are added before it: T01, T02), two
    CStrings and settings."""
    r.raw(4); r.ptr(want=("moGenericText_c",))
    at = r.p
    v = r.u32()
    if v in r.objects and r.objects[v][0] in ("moRevisionTableGrid_c", "moGrid_c"):
        r.note(INDEX_NOTE, at)
    r.cstr(); r.cstr(); r.raw(64)


@cls("moCompFeature_c", "moCompBomFeature_c")
def comp_table_feature(r):
    """A table's feature record: its unit, then settings (85 bytes; a BOM 14 more)."""
    r.ptr(want=("moUnitComponent_c",))
    r.raw(99 if r.objects[r.owner[-1]][0] == "moCompBomFeature_c" else 85)


@cls("moDisplayCellArea_c")
def display_cell_area(r):
    """The table's cell area: its display table, settings, three CStrings, 16 bytes."""
    r.ptr(want=("moDisplayBomTable_c", "moDisplayRevisionTable_c"))
    r.raw(56); r.cstr(); r.cstr(); r.cstr(); r.raw(16)



@cls("moDisplayBalloonNote_c")
def display_balloon_note(r):
    grammar.display_head(r)              # NULL, folder, view, then its moCompNote_c


@cls("moBalloonNoteData_c")
def balloon_note_data(r):
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.ptr(want=("moParametricPoint_c", "moAbsolutePoint_c"))
    point_settings(r)
    r.ptr(want=("moGenericText_c",))
    r.raw(6)
    r.ptr(want=("moAttachPointData_c",))
    r.raw(48)
    r.cstr(); r.cstr(); r.cstr()
    r.raw(26); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))  # the note's handle (kind 2)
    r.raw(24); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))  # the balloon's handle (kind 7)
    r.raw(22)


@cls("moCompNote_c")
def comp_note_more(r):
    """grammar.py's layout; a balloon's note holds its balloon data."""
    r.raw(82); r.ptr(want=("moNoteData_c", "moBalloonNoteData_c"))


@cls("moRevisionTableFeat_c")
def revision_table_feat(r):
    """The sheet's revision table feature (ann-ladder A09): feature settings, 2 bytes, its table."""
    feature_base(r)
    r.raw(2); r.ptr(want=("moRevisionTable_c",))


@cls("moBomFeat_c")
def bom_feat(r):
    """The sheet's BOM feature (ann-ladder RT1-A07)."""
    feature_base(r)
    r.raw(16)
    r.ptr(want=("bomTable_c",))


@cls("bomTable_c")
def bom_table_data(r):
    """The BOM feature's data (ann-ladder RT1-A07): its feature, 10 bytes, the component indexes, the
    assembly reference, a CString, a u32, its columns, 14 bytes, its table, settings."""
    r.raw(4); r.ptr(want=("moBomFeat_c",))
    r.raw(10)
    n = r.u32(); r.raw(4 * n)
    r.ptr(want=("moReferenceInternal_c",))
    r.cstr(); r.u32()
    while _tag_class(r) == "bomTableColumn_c":   # its columns (no count: a u32 1 before them, 3 columns)
        r.ptr(want=("bomTableColumn_c",))
    r.raw(14); r.ptr(want=("moBomGTable_c",))
    r.raw(152); r.cstr(); r.raw(8)
    if not r.is_tag(r.p):                # as moDrSheet: 24 more bytes (u32 100 ... 10000) when nothing follows;
        r.raw(24)                        # ann-ladder RT1-A12 has its second sheet right here instead


@cls("bomTableColumn_c")
def bom_table_column(r):
    r.raw(4); r.ptr(want=("moBomFeat_c",)); r.u32(); r.u16()
    r.cstr(); r.cstr(); r.cstr()         # title, property code ("$i", "$n", "$d"), configuration
    r.raw(28)


@cls("moParametricPoint_c")
def parametric_point_more(r):
    """grammar.py's layout; a balloon on an assembly face (ann-ladder RT1-A08) sits on a surface reference."""
    r.raw(52); r.ptr()                   # its view
    r.raw(65)
    ref = r.ptr(want=("moGeneralCurveRef_w", "moGeneralSurfRef_w"))
    r.point_on = r.objects[ref[1]][0] if ref else None


def point_settings(r):
    """The settings after an annotation's model point: 323 bytes on an edge, 254 on a face (RT1-A08 balloon)."""
    r.raw(254 if getattr(r, "point_on", None) == "moGeneralSurfRef_w" else 323)


@cls("moGeneralSurfRef_w")
def general_surf_ref(r):
    r.ptr(want=("moCompFace_c",))


@cls("moCompFace_c")
def comp_face(r):
    """As moCompEdge_c: the component chain, a u8, the face reference."""
    r.ptr(want=("moChainComponent_c",)); r.u8()
    r.ptr(want=("moFaceRef_c",))


@cls("moFaceRef_c")
def face_ref(r):
    """As moEdgeRef_c (38 bytes, an id representation chain), then a second id representation chain."""
    r.raw(38)
    r.ptr(); r.ptr()


# ---- auxiliary views (SOLIDWORKS drw-witness-06 W20/W21, RtPlate and RtBlock) ----

@cls("moViewArrow_c")
def view_arrow(r):
    """An auxiliary view's arrow, a feature of its parent view: name, feature settings (51 bytes, a CString,
    68 bytes), the arrow letter, 200 bytes, the auxiliary view's name, 56 bytes."""
    r.ptr(want=("moNodeName_c",)); r.raw(51); r.cstr(); r.raw(68)
    r.cstr()
    r.raw(200); r.cstr()
    r.raw(56)


@cls("moDisplayAssocNote_c")
def display_assoc_note(r):
    """An auxiliary view's label (the note is in its moNoteData_c, see note_data)."""
    grammar.display_head(r)


# ---- broken-out sections (drw-witness-06 W23/W24, 4 parts x 2 views) -------------------------------------

@cls("moSectionPartViewData_c")
def section_part_view_data(r):
    """A broken-out section of a view: the cut part model."""
    r.ptr(want=("moBreakoutSectionPart_c",))


class NeedEnd(WalkError):
    """A broken-out section's embedded part model was reached without a known end (see walk_brokenout)."""


def opaque(r, end):
    """Read [r.p, end) without a grammar: a copy of the part's own model (moPart_c layout, part feature classes
    the drawing reader does not know). Its objects and class declarations are found by their tags only, so
    later references to them and to the classes it declares resolve; nothing inside is renumbered or edited.
    The count this gives was exact on all 8 witness files (the rest of each drawing walks strictly after it)."""
    g, lenient, n0, s = r.g, r.lenient, r.count, r.p
    r.g, r.lenient = {}, True
    r.is_tag = lambda at: _model_tag(r, at)
    try:
        while r.p < end:
            if r.is_tag(r.p):
                r.ptr()
                if r.p > end:
                    r.p = end
            else:
                r.p += 1
    finally:
        r.g, r.lenient = g, lenient
        del r.is_tag
    for i in range(n0, r.count):
        if i in r.objects:
            r.objects[i] = (EMBEDDED, s)
    r.opaque = getattr(r, "opaque", []) + [(s, end, n0, r.count - n0)]


def _model_tag(r, at):
    """A tag inside an embedded part model. A class reference there must not be two bytes of a double: once
    the drawing's class numbers pass 0x180, values like 0x819f turn up inside the model's measurements (W24 on
    RtPlate / RtBlock: 7 such places). A candidate is dropped when an 8-byte window over it reads as such a double
    (1e-5 to 1e5 in size) with another one just before or after it: the false ones all sat in such runs, no real
    tag of the 8 witness files did. A second rule drops reads across a list of references (below)."""
    if not walker.Reader.is_tag(r, at):
        return False
    if r.d[at:at + 2] == b"\xff\xff":
        return True
    for k in range(7):
        a = at - k
        if _measure(r.d, a) and (_measure(r.d, a - 8) or _measure(r.d, a + 8)):
            return False
    # nor read across a list of object references (RtBlock W24: refs 0x17c, 0x180, 0x184 read one byte off
    # as 0x8001, class 1): drop it when the u16s one and three bytes on either side are all references
    if all(_is_ref(r, at + o) for o in (-3, -1, 1, 3)):
        return False
    return True


def _is_ref(r, a):
    if a < 0 or a + 2 > len(r.d):
        return False
    v = struct.unpack_from("<H", r.d, a)[0]
    return 0 < v < 0x7fff and v in r.objects


def _measure(d, a):
    """The 8 bytes at a read as a double between 1e-5 and 1e5 in size."""
    if a < 0 or a + 8 > len(d):
        return False
    v = struct.unpack_from("<d", d, a)[0]
    return v == v and 1e-5 < abs(v) < 1e5


EMBEDDED = "*embedded*"                  # class name given to objects inside an embedded part model


@cls("moBreakoutSectionPart_c")
def breakout_section_part(r):
    """The cut part model of a broken-out section: the part's own model (feature tree, bodies) as SOLIDWORKS
    keeps it in the drawing. It ends where its view's name (moNodeName_c) starts; walk_brokenout finds that
    place (r.bo_ends: blob start -> end)."""
    end = getattr(r, "bo_ends", {}).get(r.p)
    if end is None:
        raise NeedEnd("broken-out part model at %d: end unknown" % r.p, r.p)
    opaque(r, end)


@cls("moDrBreakoutSectionLine_c")
def breakout_section_line(r):
    """A broken-out section's boundary in its view: feature settings (moDrSectionLine_c layout), its sketch and
    the closed profile's first handle, 220 bytes of settings (the same on all 8 witness files)."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(64)
    r.cstr()
    r.raw(134)
    r.ptr(want=("sgSketch",))
    r.ptr(want=("sgArcHandle", "sgLineHandle", "sgSplineHandle", "sgEllipseHandle", "sgPointHandle"))
    r.raw(220)


# Alternate position drawings re-saved by SOLIDWORKS start the names with "<title>$$1" (drwaltpos-w01).
ALT_RESAVE = False   # on with altdel.ENABLED, after drwaltdel-e2e-01 passes


def _next_name(r, name, tail=False):
    """Offset of the next CString that repeats `name` or is a "<title>$$0" name (moReferenceModel_c). With
    `tail`, a model SOLIDWORKS re-saved without that name (drwbo-e2e-01 resaves) ends its records where the
    model's 20-byte tail starts: 10 empty bytes (entry count, 4 bytes, pair count), then 10 bytes, the first
    not empty, then the next class declaration."""
    q = r.p
    while True:
        q = r.d.find(b"\xff\xfe\xff", q)
        if q < 0:
            if tail:
                for m in re.finditer(re.escape(b"\0" * 10) + b"[^\0]", r.d[r.p:]):
                    t = r.p + m.start()
                    if r.d[t + 20:t + 22] == b"\xff\xff" and r.d[t + 22:t + 23] == b"\x01":
                        return t
            raise WalkError("moReferenceModel_c: no name after %d" % r.p)
        n = r.d[q + 3]
        if n < 0xff:
            t = bytes(r.d[q + 4:q + 4 + 2 * n]).decode("utf-16-le", "replace")
            if n and (t == name or t.endswith("$$0")):
                return q
        q += 3


@cls("moBreakLine_c")
def break_line(r):
    """A broken view's break line pair (drw-witness-08b W52 vertical / W53 horizontal, 4 parts): feature
    settings like moDrSectionLine_c's, then 216 bytes (style, the two lines' end points, gap)."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(64)
    r.raw(216)


@cls("moDrawingRefPlnData_c")
def drawing_ref_pln_data(r):
    """grammar.py's 179 raw bytes, with its two transforms read as such: a rotated view (drwprops-w02-c W68/W69)
    stores their rotation (flag 1 and 9 doubles: the view's rotation, then its inverse)."""
    r.raw(48); grammar.xform(r); r.raw(64); grammar.xform(r); r.raw(1)


@cls("uoSketch")
def uo_sketch_xform(r):
    """grammar.py's 120 raw bytes, with its transform read as such: the active view's sketch of a rotated view
    stores the rotation (flag 1 and 9 doubles; drwrot-w01 W73/W75, a note added in the rotated isometric view)."""
    r.raw(4); grammar.xform(r); r.raw(83)
