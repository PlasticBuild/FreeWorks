# SPDX-License-Identifier: LGPL-2.1-or-later
"""Drawing dimensions in the Definition archive (distance, radial/diameter, angular).

Measured on SOLIDWORKS 2024 saves: drw-witness-03 RtPlate-L05 and MkPin-L05 (W00 resave and W07 with an added
view). Every SOLIDWORKS renumbering site inside the dimensions is a reference here, and no reference here
stayed unshifted. A dimension is an item of its view's detail folder (6th typed list).
"""
import struct

from .grammar import cls, G, raise_unknown, xform

@cls("moDisplayDistanceDim_c", "moDisplayRadialDim_c", "moDisplayAngularDim_c")
def display_dim(r):
    r.ptr(); r.ptr()                     # NULL, its detail folder
    r.raw(412); r.cstr()
    r.f64(3)                             # label (x, y, z) on the sheet
    r.raw(108)
    r.ptr(want=("moRefDimHandle_c", "moSkDimHandleRadial_c", "moRefDimHandleAngular_c", "moSkDimHandle_c", "moSkDimHandleAngular_c", "moFeatureDimHandle_c"))
    r.raw(102); r.cstr(); r.cstr(); r.cstr(); r.cstr()   # prefix (<MOD-DIAM>, ...), ...
    r.raw(262); r.cstr(); r.raw(40); r.cstr()
    r.ptr(want=("moFavoriteHandle_c",))
    r.raw(38)
    r.ptr(want=("moDimBackupDef_c",))
    kind = r.objects[r.owner[-1]][0]
    if kind == "moDisplayAngularDim_c":
        r.raw(89)
    elif kind == "moDisplayRadialDim_c":
        r.raw(106); r.cstr(); r.raw(18)
    else:
        r.raw(54)

@cls("moDimBackupDef_c")
def dim_backup_def(r):
    r.raw(12)                            # u32 1, the value
    r.ptr(want=("moDimTolerance_c",))    # its tolerance, NULL without one (drw-dimtol witnesses)
    r.cstr(); r.cstr(); r.cstr(); r.cstr()   # prefix, ...
    r.raw(4); r.cstr()                   # display text
    r.raw(52); r.cstr(); r.cstr(); r.raw(12); r.cstr(); r.raw(40); r.cstr()

@cls("moRefDimHandle_c")
def ref_dim_handle(r):
    r.ptr(want=("moChainComponent_c",))
    r.raw(121)
    r.ptr(want=("moRefDim1E_c", "moRefDim2E_c"))

@cls("moRefDim1E_c")
def ref_dim_1e(r):
    r.raw(4)
    r.ptr(want=("moLengthParameter_c",))
    r.ptr(want=("moCompEdge_c",))

_PARAM_NAME_LEAD = bytes.fromhex("0000f03f0001000000")


def _parameter_tail(r):
    """After the value: 109 bytes of settings (85 for an angle) for a reference dimension; a driving one
    (id -1 at +3) has more settings, then its full name ("D1@Sketch1@<part>.moPart_c") after the
    measured lead bytes (RD1-RD4, D1@Sketch1, D1@Boss-Extrude1). No tag guessing: archive indices change
    when objects are inserted, so a scan for "something that looks like a tag" is not stable."""
    angle = r.objects[r.owner[-1]][0] == "moAngleParameter_c"
    if _tolerance_tag(r) or struct.unpack_from("<I", r.d, r.p + 3)[0] != 0xFFFFFFFF:
        if angle:
            r.raw(1); r.ptr(want=("moDimTolerance_c",)); r.raw(82)
            return
        # a length: 23 bytes, its frame (a transform: rotated for a dimension on an isometric view), a direction,
        # then its dimension planes (none on a front view; one plane on a part face on an isometric view:
        # drwrot-w01 W76/W77), then 22 bytes. 109 bytes in all without planes and frame.
        r.raw(1)
        r.ptr(want=("moDimTolerance_c",))   # the dimension's tolerance, NULL without one (drw-dimtol witnesses)
        r.raw(20)
        xform(r)
        r.raw(2); r.f64(3); r.u8()
        for _ in range(r.u32()):
            r.ptr(want=("moDimPlaneEntTag_c",))
        r.raw(22)
        return
    q = r.p
    while q < min(len(r.d), r.p + 2000):
        if r.d[q:q + 3] == b"\xff\xfe\xff" and r.d[q - 9:q] == _PARAM_NAME_LEAD:
            r.p = q; r.cstr(); return
        q += 1
    raise_unknown(r, "driving dimension parameter without its name")


def _tolerance_tag(r):
    """A reference dimension's parameter whose tolerance object follows its first byte (declared or a class
    reference); a NULL tag there reads as before."""
    t = r.d[r.p + 1:r.p + 3]
    if t == b"\xff\xff":
        return r.d[r.p + 7:r.p + 23] == b"moDimTolerance_c"
    return len(t) == 2 and bool(t[1] & 0x80) and r.classes.get(struct.unpack("<H", t)[0] & 0x7FFF) == "moDimTolerance_c"


@cls("moDimTolerance_c")
def dim_tolerance(r):
    """A dimension's tolerance (drw-dimtol witnesses, SOLIDWORKS 2024): u32 type (0 none, 2 bilateral, 3 limit,
    4 symmetric), u32, upper and lower values (metres or radians), display settings with two texts, more
    settings, three texts and u32 0: 109 bytes with empty texts."""
    r.raw(49); r.cstr(); r.cstr(); r.raw(36); r.cstr(); r.cstr(); r.cstr(); r.raw(4)


@cls("moDimPlaneEntTag_c")
def dim_plane_ent_tag(r):
    """The plane an isometric dimension lies in: a part face (drwrot-w01 W76/W77)."""
    r.u16()
    r.ptr(want=("moCompFace_c",))
    r.raw(18)


@cls("moLengthParameter_c", "moAngleParameter_c")
def length_parameter(r):
    r.node_without_parent = True
    r.ptr(want=("moNodeName_c",))
    r.f64()                              # value (metres or radians)
    _parameter_tail(r)

@cls("moRefDim2E_c")
def ref_dim_2e(r):
    r.raw(4)
    r.ptr(want=("moAngleParameter_c", "moLengthParameter_c"))
    r.ptr(want=("moCompEdge_c",))
    r.raw(94)                            # first edge's settings
    r.ptr(want=("moCompEdge_c",))
    r.raw(8)


@cls("moSkDimHandleRadial_c", "moFeatureDimHandle_c")
def sk_dim_handle_radial(r):
    """A model dimension shown in the view: a sketch dimension (D1@Sketch1) or a feature dimension (D1@Boss-Extrude1)."""
    r.ptr(want=("moChainComponent_c",))
    if r.u8():                           # 1: the dimension has its own frame (rotation 3x3, origin, scale)
        r.raw(2); r.f64(13)
    r.raw(10)
    r.ptr(want=("moGFR_c", "moExtDimension_c"))
    r.raw(10 if r.objects[r.owner[-1]][0] == "moFeatureDimHandle_c" else 16)


def _ext_head(r):
    r.ptr(); r.ptr()                     # path and title handles
    r.u16(); r.u8(); r.u32(); r.cstr(); r.cstr(); r.cstr(); r.u8(); r.cstr(); r.raw(9)
    r.ptr(want=("moCStringHandle_c",))   # sketch or feature name


@cls("moGFR_c")
def gfr(r):
    """A sketch entity of the model (like moExtFeature_c), then the dimension's model object."""
    _ext_head(r)
    r.ptr()                              # ThreeDRadialOrDiameterDim_c, ...


@cls("moExtDimension_c")
def ext_dimension(r):
    """A feature dimension of the model (Boss-Extrude1's D1): like moGFR_c plus the dimension's name."""
    _ext_head(r)
    r.u32(); r.cstr(); r.u32()           # dimension name ("D1")
    r.ptr()                              # ParallelPlaneDistanceDim_c, ...


@cls("ThreeDRadialOrDiameterDim_c", "ParallelPlaneDistanceDim_c")
def three_d_dim(r):
    r.raw(4)
    r.ptr(want=("moLengthParameter_c", "moAngleParameter_c"))
