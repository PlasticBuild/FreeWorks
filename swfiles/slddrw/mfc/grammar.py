"""Class grammars measured on SOLIDWORKS 2024 drawings (witness and ladder saves)."""
G = {}

def cls(*names):
    def deco(fn):
        for n in names:
            G[n] = fn
        return fn
    return deco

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
    r.ptr(want=("moRelMgr_c",))
    r.ptr(want=("suObList",))
    while r.is_tag(r.p) and r.classes.get(r.peek16() & 0x7fff) == "moView_c" \
            or r.d[r.p:r.p + 2] == b"\xff\xff" and r.d[r.p + 6:r.p + 14] == b"moView_c":
        r.ptr(want=("moView_c",))        # named views (*Full Sheet, Unused, ...)
    r.note("after_named_views")
    r.raw(25)
    r.ptr(want=("moSketchBlockMgr_c",))
    r.ptr(want=("moLayerMgr_c",))
    r.ptr(want=("moDrwCompPropMgr_c",))
    r.ptr(want=("uoSketch",))
    r.ptr(want=("moISO_c",))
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

@cls("moUnitsTable_c")
def units_table(r):
    for _ in range(r.u16()):
        r.ptr()

UNIT_TAILS = {"moAngleUserUnits_c": 2, "moUnitSysUnits_c": 2, "moForceUnits_c": 2, "moPowerUnits_c": 2,
              "moEnergyUnits_c": 2, "moTimeUnits_c": 2, "moDensityUnits_c": 11,
              "moNumberUserUnits_c": 0, "moFloatNumberUserUnits_c": 0, "moSpringConstantUnits_c": 0,
              "moStressUnits_c": 0, "moGravityUnits_c": 0, "moLinearMotorUnits_c": 0,
              "moRotaryMotorUnits_c": 0, "moFrequencyUserUnits_c": 0}

@cls("moLengthUserUnits_c")
def length_units(r):
    r.raw(62); r.u16()
    r.ptr()                              # dual (second) length units, or NULL

def _units(name):
    def read(r):
        r.raw(62 + UNIT_TAILS[name])
    return read

for _n in UNIT_TAILS:
    G[_n] = _units(_n)

@cls("moNodeName_c")
def node_name(r):
    r.cstr(); r.raw(8); r.u32(); r.u32(); r.cstr(); r.u16()
    if getattr(r, "node_without_parent", False):   # a parameter's name (RD1, D1, ...): no parent field
        r.node_without_parent = False
        return
    r.ptr()                                        # parent folder

@cls("moHeader_c")
def header(r):
    r.u32(); r.ptr(); r.ptr()            # authors: two CString arrays
    r.note("log_list_at")
    r.ptr()                              # log list (suObList of moLogs_c)
    r.note("next_feature_id")
    r.u32(); r.u32()                     # last time, next feature id
    r.ptr()                              # external references (moExtObjectList_c)
    r.raw(167 if getattr(r, "header2", False) else 175)   # sheet extent box (c, max, min, r) and settings; Header2 stream stops 8 bytes short

@cls("moExtObjectList_c")
def ext_list(r):
    r.u16()
    while r.peek16() != 0 and (r.peek16() & 0x8000) and r.classes.get(r.peek16() & 0x7fff) == "moExtObject_c" \
            or r.peek16() == 0xffff and r.d[r.p + 6:r.p + 19] == b"moExtObject_c":
        r.ptr(want=("moExtObject_c",))
    r.ptr()

@cls("moExtObject_c")
def ext_object(r):
    path = r.ptr(); title = r.ptr()      # path, name (moCStringHandle_c)
    kind = r.u16(); r.u8(); r.u32()      # kind (2 part, 4 this drawing), time
    if not hasattr(r, "ext"): r.ext = []
    r.ext.append((r.owner[-1], kind, path and path[1], title and title[1]))
    r.cstr(); r.cstr(); r.cstr()
    r.raw(2); r.u32(); r.u32()
    if kind == 2:
        r.u32(); r.u32(); r.cstr(); r.raw(20)
    elif kind == 4:
        r.u32(); r.u32(); r.cstr(); r.raw(13)
        r.raw(45); r.ptr(); r.raw(3)     # list (suObList, empty in measured drawings)
    else:
        raise_unknown(r, "moExtObject_c kind %d" % kind)

@cls("moCStringHandle_c")
def cstring_handle(r):
    r.cstr()

@cls("su_CStringArray")
def cstring_array(r):
    for _ in range(r.u16()):
        r.cstr()

@cls("suObList", "suObArray")
def oblist(r):
    r.note("list_count")
    for _ in range(r.u16()):
        r.ptr()

@cls("moLogs_c")
def logs(r):
    for _ in range(r.u16()):
        r.ptr()
    r.u32(); r.cstr()

@cls("moStamp_c")
def stamp(r):
    r.u16(); r.u32(); r.u32(); r.cstr()

def raise_unknown(r, what):
    from .walker import WalkError
    raise WalkError("%s: unknown layout at %d: %s" % (what, r.p, r.d[r.p:r.p + 48].hex(" ")))


@cls("moScaleSysScale_c")
def empty_body(r):
    pass

@cls("moUnitComponent_c")
def unit_component(r):
    r.raw(6)

@cls("moTransRefPlaneData_c")
def trans_ref_plane_data(r):
    r.raw(171)

def feature_base(r):
    """Every tree feature: its node name, then 51 bytes, a CString and 66 bytes of settings."""
    r.ptr(want=("moNodeName_c",))
    r.raw(51); r.cstr(); r.raw(66)

@cls("moCommentsFolder_c", "moBlockFolder_c", "moDocsFolder_c", "moInkMarkupFolder_c", "moMarkupCommentFolder_c")
def folder(r):
    feature_base(r); r.raw(6)

@cls("moDetailCabinet_c")
def detail_cabinet(r):
    feature_base(r); r.raw(30)

@cls("moDrSheet")
def sheet(r):
    r.ptr(want=("moNodeName_c",))
    r.u16()
    r.note("sheet_count")
    for _ in range(r.u16()):             # sheet features: format plane, sketch, folders, views
        r.ptr()
    r.note("sheet_features_end")         # a new sheet feature (a view) goes here
    r.raw(47); r.cstr(); r.raw(103); r.ptr()   # the sheet's format sketch feature
    r.raw(5); r.cstr(); r.raw(2)
    r.ptr(want=("suObList",))
    r.raw(35); r.ptr()                   # the sheet's detail folder
    r.raw(5); r.cstr(); r.raw(74)
    if not r.is_tag(r.p):                # the LAST sheet carries 24 more bytes (u32 100 ... 10000);
        r.raw(24)                        # a sheet followed by another sheet ends here (wit-ms-W00)

@cls("moRefPlane_c")
def ref_plane(r):
    feature_base(r)
    r.raw(56); f = r.u32()
    if f not in (0, 1): raise_unknown(r, "moRefPlane_c flag %d" % f)
    r.raw(72 + 20 * f)                   # flag 1: plus a size (two doubles)
    r.ptr(want=("moAbsoluteRefPlnData_c", "moDrawingRefPlnData_c"))

@cls("moAbsoluteRefPlnData_c")
def abs_ref_pln_data(r):
    r.raw(48); f = r.u8()
    if f not in (0, 1): raise_unknown(r, "moAbsoluteRefPlnData_c flag %d" % f)
    r.raw(33 + 72 * f)                   # flag 1: plus a rotation (9 doubles)
    r.raw(63)

@cls("moProfileFeature_c")
def profile_feature(r):
    feature_base(r)
    r.raw(12)
    r.ptr(want=("sgSketch",))
    r.ptr(want=("moCompRefPlane_c",))   # the sketch plane

@cls("sgSketch")
def sketch(r):
    """Sketch: inline entity records (no pointers), then two object lists that must be empty."""
    a = r.p; r.skip_to_tag(1 << 16); r.skipped.append((a, r.p))
    a = r.p; r.ptr(want=("suObList",))
    if r.d[a + 2:a + 4] != b"\0\0": raise_unknown(r, "sgSketch with entities")
    r.raw(88); r.cstr(); r.raw(78)
    a = r.p; r.ptr(want=("suObList",))
    if r.d[a + 2:a + 4] != b"\0\0": raise_unknown(r, "sgSketch with entities")
    r.raw(61)

@cls("moCompRefPlane_c")
def comp_ref_plane(r):
    r.ptr(want=("moUnitComponent_c",))
    r.raw(85); r.ptr()                   # the sketch plane (moRefPlane_c)
    r.raw(4); f = r.u8()
    if f not in (0, 1): raise_unknown(r, "moCompRefPlane_c flag %d" % f)
    r.raw(72 * f + 63)                   # flag 1: plus a rotation (9 doubles)

@cls("moDetailFolder_c")
def detail_folder(r):
    feature_base(r)
    r.skip_to_tag(400); r.p -= 2         # settings (zeros and doubles, 4 to 114 bytes), then the item count
    for _ in range(r.u16()):
        r.ptr()

def display_head(r):
    """Display object: NULL, owning folder, owning view, then its component."""
    r.ptr(); r.ptr(); r.ptr(); r.ptr()

@cls("moDisplayNote_c")
def display_note(r):
    display_head(r)

@cls("moCompNote_c")
def comp_note(r):
    r.raw(82); r.ptr(want=("moNoteData_c",))

@cls("moNoteData_c")
def note_data(r):
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.ptr(want=("moAbsolutePoint_c",))
    r.ptr(want=("moGenericText_c",))
    r.raw(6)
    r.ptr(want=("moAttachPointData_c",))
    r.raw(48)
    r.cstr(); r.cstr(); r.cstr()         # note text, ...
    r.raw(26); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))

@cls("moAttachPointData_c")
def attach_point_data(r):
    r.raw(48); r.ptr()                   # its view (NULL for sheet items)
    r.raw(345)

@cls("moFavoriteHandle_c")
def favorite_handle(r):
    kind = r.u32()
    size = {0: 202, 2: 162, 5: 36}.get(kind)     # measured kinds: 0 dimension, 2 note, 5 center mark
    if size is None: raise_unknown(r, "moFavoriteHandle_c kind %d" % kind)
    r.raw(size)
    if kind == 0:
        r.cstr(); r.cstr(); r.cstr(); r.cstr()

@cls("moAbsolutePoint_c")
def absolute_point(r):
    r.raw(117)

@cls("moGenericText_c")
def generic_text(r):
    r.cstr(); r.raw(128)
    r.ptr(want=("moGenTextDataList_c",))
    r.raw(30); r.cstr(); r.raw(137)

@cls("moGenTextDataList_c")
def gen_text_data_list(r):
    r.ptr(want=("suObArray",))           # line heads and characters
    r.raw(40)
    r.ptr()                              # the display object (moDisplayNote_c)

@cls("moTextDataLineHead_c")
def text_line_head(r):
    r.raw(52); r.cstr(); r.raw(86)

@cls("moTextDataChar_c")
def text_char(r):
    r.raw(38)


@cls("moAbsoluteView", "moUnfoldedView")
def absolute_view(r):
    r.ptr()
    r.ptr(want=("moNodeName_c",))
    r.u16()
    for _ in range(r.u16()):             # view features: detail folder, model geometry, center marks, ...
        r.ptr()
    r.ptr(); r.ptr(want=("moProfileFeature_c",))   # the last plane's data, the model sketch
    view_tail(r)

def xform(r):
    """Optional rotation (flag, 9 doubles), then origin and scale (4 doubles)."""
    f = r.u8()
    if f not in (0, 1): raise_unknown(r, "transform flag %d" % f)
    r.raw(72 * f + 32)

def view_tail(r):
    r.raw(47); r.cstr(); r.raw(66)
    r.raw(2); xform(r); r.u8(); xform(r); r.u8(); xform(r)
    r.raw(107)
    r.cstr()                             # display state
    r.raw(6); r.ptr()                    # the view's sketch feature
    r.raw(2); r.ptr(); r.ptr()           # the sketch, the model reference (moReferenceInternal_c)
    r.ptr()                              # alignment to the parent view (moDVAlign_c), NULL for model views
    r.raw(20); r.ptr()                   # the view's detail folder
    r.raw(294); r.cstr(); r.raw(2); r.cstr(); r.raw(136); r.cstr()
    r.raw(8)
    parent = r.ptr()                     # parent view (projected views), else NULL
    if parent:
        r.u16(); r.cstr(); r.raw(42)     # projection direction
    else:
        r.cstr(); r.raw(13)              # orientation ("*Front")

@cls("moDVAlign_c")
def dv_align(r):
    r.ptr()                              # parent view
    r.raw(25)

@cls("moDisplayProfileFeature_c", "moDisplayCenterMarkSym_c")
def display_plain(r):
    display_head(r)

@cls("moCompProfile_c")
def comp_profile(r):
    r.ptr(want=("moChainComponent_c",))
    r.raw(105)
    for _ in range(r.u16()):             # display items on the model (center marks, ...)
        r.ptr()
    r.raw(30)

@cls("moChainComponent_c")
def chain_component(r):
    r.u16(); r.ptr()                     # (2), the reference chain
    r.raw(84)

@cls("moReferenceChain_c")
def reference_chain(r):
    r.ptr(); r.ptr(want=("moExtFeatureList_c",))

@cls("moExtFeatureList_c")
def ext_feature_list(r):
    n = r.u16(); r.u16()
    for _ in range(n):
        r.ptr(want=("moExtFeature_c",))

@cls("moExtFeature_c")
def ext_feature(r):
    r.ptr(); r.ptr()                     # document path and title handles
    r.u16(); r.u8(); r.u32(); r.cstr(); r.cstr(); r.cstr(); r.u8(); r.cstr(); r.raw(9)
    r.ptr(want=("moCStringHandle_c",))   # instance name
    r.ptr()                              # the model reference (moReferenceInternal_c)

@cls("moReferenceInternal_c")
def reference_internal(r):
    feature_base(r)
    r.raw(114); r.ptr()                  # the referenced model (moExtObject_c)
    r.raw(8); r.cstr()                   # configuration name
    r.raw(68); r.ptr()                   # its external feature (moExtFeature_c)
    r.raw(4); r.cstr(); r.cstr(); r.raw(48); r.cstr(); r.raw(4)

@cls("moCompDetailItem_c")
def comp_detail_item(r):
    r.raw(82); r.ptr()                   # the item (moCenterMarkSym_c, ...)

@cls("moCenterMarkSym_c")
def center_mark(r):
    r.ptr(want=("moNodeName_c",)); r.u16()
    r.ptr(want=("moParametricPoint_c",))
    r.raw(408)
    r.ptr(want=("moAttachPointData_c",))
    r.raw(26)
    r.ptr(want=("moDisplayCmarkNode_c",))

@cls("moDisplayCmarkNode_c")
def display_cmark_node(r):
    r.ptr(); r.raw(98); r.cstr()         # its point (moParametricPoint_c)
    r.ptr(want=("moFavoriteHandle_c",))

@cls("moParametricPoint_c")
def parametric_point(r):
    r.raw(52); r.ptr()                   # its view
    r.raw(65)
    r.ptr(want=("moGeneralCurveRef_w",))

@cls("moGeneralCurveRef_w")
def general_curve_ref(r):
    r.ptr(want=("moCompEdge_c",))

@cls("moCompEdge_c")
def comp_edge(r):
    r.ptr(want=("moChainComponent_c",)); r.u8()
    r.ptr(want=("moEdgeRef_c",))

@cls("moEdgeRef_c")
def edge_ref(r):
    r.raw(38)
    r.ptr()                              # face/surface id representation

@cls("moEndFaceSurfIdRep_c")
def end_face_surf_id(r):
    r.u16(); r.ptr(want=("moFR_c",))
    r.raw(4)
    r.ptr()                              # next id representation, or NULL

@cls("moSimpleSurfIdRep_c")
def simple_surf_id(r):
    r.u16(); r.ptr(want=("moFR_c",))
    r.ptr()                              # next id representation, or NULL

@cls("moFromSktEntSurfIdRep_c")
def from_skt_surf_id(r):
    r.u16(); r.ptr(want=("moFR_c",))
    r.ptr()                              # next id representation, or NULL

@cls("moFR_c")
def fr(r):
    x = r.ptr()                          # the part (moExtObject_c)
    if x and x[0] == "ref":
        r.raw(4)                         # (a new moExtObject_c ends with these 4 bytes)
    r.raw(8)

@cls("moDrawingRefPlnData_c")
def drawing_ref_pln_data(r):
    r.raw(179)


UNITS = ("moLengthUserUnits_c", "moAngleUserUnits_c", "moNumberUserUnits_c")

@cls("moRelMgr_c")
def rel_mgr(r):
    """Relation manager, then the drawing's document settings (no pointers; dimension units objects inside)."""
    while True:
        a = r.p; r.skip_to_tag(1 << 16); r.skipped.append((a, r.p))
        v = r.peek16()
        name = r.classes.get(v & 0x7fff) if v != 0xffff else r.d[r.p + 6:r.p + 6 + r.peek16(4)].decode("ascii", "replace")
        if name in UNITS and _inside_double(r):
            r.p += 2                     # the tag bytes are the top of a stored double (e.g. 0.008), not an object
            continue
        if name not in UNITS:
            if name == "suObList":       # the drawing's next object: the end of the settings
                return
            r.p += 1                     # settings bytes that look like a tag of another class (indices
            continue                     # change when objects are inserted): keep scanning
        r.ptr()


def _inside_double(r):
    """True when the 2 bytes at r.p lie inside a stored double with a round value (e.g. 0.008, 0.785398 = pi/4)."""
    import struct as _s, math as _m
    for k in range(1, 7):
        if r.p - k < 0 or r.p - k + 8 > len(r.d):
            continue
        v = _s.unpack_from("<d", r.d, r.p - k)[0]
        if 1e-6 < abs(v) < 1e4 and (abs(v - round(v, 6)) < 1e-12 or abs(v / _m.pi - round(v / _m.pi, 6)) < 1e-12):
            return True
    return False

@cls("moView_c")
def named_view(r):
    r.cstr(); r.raw(122)

@cls("moSketchBlockMgr_c")
def sketch_block_mgr(r):
    r.raw(18); r.cstr(); r.raw(55); r.cstr(); r.raw(94)
    r.ptr(want=("suObList",))
    r.raw(38)

@cls("moLayerMgr_c")
def layer_mgr(r):
    r.raw(6); r.u16()
    r.ptr(want=("moLayerMask_c",))

@cls("moLayerMask_c")
def layer_mask(r):
    r.raw(40); r.ptr(want=("suObList",)); r.raw(4); r.cstr(); r.cstr(); r.raw(8)
    r.ptr()                              # its sheet (moDrSheet)
    r.raw(10)


@cls("moDrwCompPropMgr_c")
def drw_comp_prop_mgr(r):
    r.u16()
    for _ in range(r.u32()):             # referenced models
        r.ptr(want=("moReferenceModel_c",))

@cls("moReferenceModel_c")
def reference_model(r):
    r.raw(18); r.cstr(); r.raw(55); r.cstr()     # (inline node name), model title
    r.raw(100); r.ptr()                  # the model (moExtObject_c)
    r.raw(8); r.cstr()                   # configuration
    r.raw(68); r.ptr()                   # external feature, NULL here
    r.raw(4); r.cstr(); r.cstr(); r.raw(40)
    r.ptr(want=("suObArray",))
    r.raw(8); r.cstr()                   # "<title>$$0"
    r.note("model_entries")
    for _ in range(r.u32()):             # model entities used by views: name, id, edge reference chain
        r.cstr(); r.u32(); r.ptr(want=("moEdgeRef_c",))
        r.raw(14)
    r.raw(16)


@cls("uoSketch")
def uo_sketch(r):
    r.raw(120)

@cls("moISO_c")
def iso(r):
    for _ in range(r.u32()):
        r.ptr(want=("moLineStyle_c",))

@cls("moLineStyle_c")
def line_style(r):
    r.cstr(); r.cstr()
    r.raw(8 * r.u16())                   # dash lengths
    r.u8()

@cls("uiLineFontMgr_c")
def line_font_mgr(r):
    for _ in range(r.u16()):
        r.cstr(); r.ptr(want=("uiLFConfig_c",))
    r.u16()

@cls("uiLFConfig_c")
def lf_config(r):
    r.cstr(); r.raw(8)


@cls("uiUserModelEnv_c")
def user_model_env(r):
    r.cstr()                             # user name
    r.raw(104); r.cstr(); r.raw(80); r.cstr(); r.raw(49)

@cls("moBomInfoMgr_c")
def bom_info_mgr(r):
    r.raw(18)

@cls("uoJournal_c")
def journal(r):
    r.cstr(); r.raw(47); r.cstr(); r.raw(2); r.cstr(); r.raw(2); r.cstr()
    r.raw(158)
