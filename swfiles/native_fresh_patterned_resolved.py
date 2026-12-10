# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget generated seven-feature CArchive widths to the measured earlier dialects."""

from dataclasses import dataclass
from pathlib import PureWindowsPath
from struct import pack, unpack_from

from .sldtree.archive import read_names, read_scalars


FEATURES = (("Sketch1", 26), ("Boss-Extrude1", 32), ("Sketch2", 33), ("Cut-Extrude1", 40),
            ("LPattern1", 47), ("Mirror1", 48), ("Fillet1", 50))
BLOCK_WIDTHS = (6454, 1795, None, 2905, 1314, 10679, 1173, 3681)
RELEASE, ZERO, NO_FALLBACK = pack("<I", 17000), bytes(4), pack("<i", -1)
COMPONENT = pack("<3H", 0x802B, 2, 0)
COMPONENT_END = b"\xff" * 16 + bytes(20)
DISPLAY_ALIAS = pack("<H", 0x8107)
TEMPLATE_EPOCH = 1792477983
GENERATED_FEATURE_EPOCHS = (1795849771, 1795849771, 1795849772, 1795849772, 1795849773, 1795849773, 1795871794)


@dataclass(frozen=True)
class Omission:
    offset: int
    value: bytes
    role: str


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _decl(name):
    tag = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(tag)) + tag


def _wide(name):
    tag = name.encode("utf-16le")
    _require(len(tag) // 2 < 248, "Expected the generated short counted part name")
    return b"\xff\xfe\xff" + bytes((len(tag) // 2,)) + tag


def _unique(payload, token, role, start=0, stop=None):
    scope = payload[start:stop]
    _require(scope.count(token) == 1, f"Expected one generated {role}")
    return start + scope.index(token)


def _named_history(data):
    names = read_names(data)
    features = [name for name in names if name.value in dict(FEATURES)]
    _require(tuple((name.value, name.object_id) for name in features) == FEATURES,
             "Expected seven generated history owners and original feature IDs")
    return names, [entry.offset for entry in features]


def _pattern_count(payload, names, pattern, mirror):
    dimension = [name.offset for name in names if name.value == "D1" and pattern < name.offset < mirror]
    _require(len(dimension) == 1 and payload.startswith(_decl("moIntegerParameter_c"), dimension[0]-26),
             "Missing the one-direction pattern count owner")
    at = dimension[0] + 32
    count, zero_byte, zero_word, parameter = unpack_from("<IBHI", payload, at)
    _require((zero_byte, zero_word, parameter) == (0, 0, 41) and count in (2,3,4)
             and all(unpack_from("<d", payload, at+relative)[0] == count for relative in (373,397)),
             "The one-direction pattern count and its display operands disagree")
    return count


def omission_plan(payload, leaf, *, release):
    """Return generated-stream coordinates for the measured omissions, without CAD input."""
    name = PureWindowsPath(leaf)
    _require(release in (16000,15000) and leaf == name.name and name.suffix == ".SLDPRT" and name.stem,
             "Expected a supported release and a generated relative part leaf")
    names, bounds = _named_history(payload)
    sketch, pad, cut_sketch, cut, pattern, mirror, fillet = bounds
    widths = tuple(end-start for start,end in zip([0,*bounds], [*bounds,len(payload)], strict=True))
    owner_width = len(name.stem.encode("utf-16le")) // 2
    _require(payload[:6] == pack("<IH", 113, 24)
             and widths == (*BLOCK_WIDTHS[:2], 3099 + 4*owner_width, *BLOCK_WIDTHS[3:]),
             "Unqualified compact patterned history framing")
    _pattern_count(payload, names, pattern, mirror)

    omissions = []

    def record(class_name, start=0, stop=None):
        return _unique(payload, _decl(class_name), class_name, start, stop)

    def omit(at, value, role):
        _require(payload.startswith(value, at), f"Unrecognized generated {role}")
        omissions.append(Omission(at, value, role))

    def component(at, role, *, start=None, next_bytes=b""):
        # The wrapper has an outer 2b80 reference for selected entities. Display
        # handles share its sentinel/version tail without that reference.
        _require(payload.startswith(COMPONENT_END+RELEASE+next_bytes, at-len(COMPONENT_END))
                 and (start is None or payload.startswith(start,at-81)),
                 f"Unrecognized generated {role} component")
        omit(at, RELEASE, role)

    history = record("moCompFeature_c", 0, sketch)
    for i, ((feature, identity), epoch) in enumerate(zip(FEATURES, GENERATED_FEATURE_EPOCHS, strict=True)):
        component(history+102+i*119, f"history {feature}", start=COMPONENT, next_bytes=pack("<2I",identity,epoch))
    support_end = pack("<2I", 2, TEMPLATE_EPOCH)
    component(record("moCompRefPlane_c", 0, sketch)+103,"default Front Plane",start=COMPONENT,next_bytes=support_end)
    projected = record("moCompSketchEntHandle_c", sketch,pad)
    component(projected+110, "projected Origin", start=COMPONENT, next_bytes=pack("<2I",5,TEMPLATE_EPOCH))
    component(pad-101, "Sketch1 Front Plane support", start=COMPONENT, next_bytes=support_end)

    owner_start = _decl("moExtObject_c") + _decl("moCStringHandle_c") + _wide(leaf) + pack("<H",0x80f1) + _wide(name.stem)
    owner = _unique(payload, owner_start, "Pad self-reference owner", pad,cut_sketch)
    cfg = _wide("Default") + bytes(16) + pack("<I",32)
    pad_default = _unique(payload, cfg, "Pad external Default", owner+len(owner_start),cut_sketch)
    omit(pad_default+len(_wide("Default")),ZERO,"Pad chooser configuration padding")
    component(record("moFeatureDimHandle_c", pad,cut_sketch)+104,"Pad distance display handle",next_bytes=bytes(15))
    radial = record("moSkDimHandleRadial_c",cut_sketch,cut)
    component(radial+105,"Sketch2 radial display handle",next_bytes=bytes(15))
    component(cut-95,"Sketch2 Front Plane support",start=COMPONENT,next_bytes=support_end)

    solid = record("moCompSolidBody_c", cut,pattern)
    body_start = lambda body: COMPONENT + bytes(3) + pack("<2I",body,body)
    # The reference-class alias follows the version in each body wrapper.
    body_reference = pack("<H2I",0x80e9,1,0)
    component(solid+104,"Pocket upstream solid body",start=body_start(101),next_bytes=body_reference)
    component(pattern+296,"Pattern upstream solid body",start=body_start(102),next_bytes=body_reference)
    line = record("moLineRef_w",pattern,mirror)
    component(line+100,"Pattern direction line",start=COMPONENT,next_bytes=pack("<2I",4,TEMPLATE_EPOCH))
    # Six repeated display records use the same class alias and framing. Check
    # the six typed occurrences, bounded by the Pattern and Mirror declarations.
    display_prefix = DISPLAY_ALIAS + bytes(42) + COMPONENT_END
    display_marker = display_prefix + RELEASE + bytes(15)
    expected_pattern_displays = tuple(pattern+relative for relative in (1478,3019,4755,6251,8117,9699))
    display_at = tuple(i+len(display_prefix) for i in range(pattern,mirror) if payload.startswith(display_marker,i))
    _require(display_at == expected_pattern_displays,"Unexpected generated Pattern display handle schedule")
    for i, at in enumerate(display_at,1):
        component(at,f"Pattern display handle {i}",next_bytes=bytes(15))
    mirror_class = record("moMirrorPattern_c", pattern,mirror)
    _require(payload[mirror_class-32:mirror_class] == bytes(32),"Unexpected terminal Pattern padding")
    omit(mirror_class-1,b"\0","terminal Pattern padding")

    component(mirror+318,"Mirror upstream solid body",start=body_start(103),next_bytes=body_reference)
    mirror_plane = mirror+871
    component(mirror_plane,"Mirror reference plane",start=COMPONENT,next_bytes=pack("<2I",4,TEMPLATE_EPOCH))
    component(record("moCompEdge_c",fillet)+99,"Fillet selected edge",start=COMPONENT,next_bytes=b"\0\xa9\1")
    fillet_display = record("edgeRadiusObject_c",fillet)+662
    _require(payload.startswith(display_marker,fillet_display-len(display_prefix)), "Unexpected Fillet radius display handle")
    component(fillet_display,"Fillet radial display handle",next_bytes=bytes(15))
    three_d = record("ThreeDRadiusDim_c",fillet)
    component(three_d+1205,"Fillet backed-up selected edge",start=COMPONENT,next_bytes=b"\0\xa9\1")
    face = record("moCompFace_c",fillet)
    component(face+99,"Fillet produced face",start=body_start(104),next_bytes=b"\0"+body_reference)
    for i, relative in enumerate((317,653),1):
        component(face+relative,f"Fillet retained face {i}",start=body_start(104),next_bytes=b"\0\xa8\x81")

    if release == 15000:
        triplet = pack("<3iII12x",-12345,-12345,-12345,0,17000)
        backed_up = record("moPointBackedUpData_c",sketch,pad)
        _require(payload[backed_up-38:backed_up-6] == triplet,"Unexpected projected Origin fallback")
        omit(backed_up-6,NO_FALLBACK,"Origin terminal fallback")

        start_spec = record("moFromEndSpec_c",pad,cut_sketch)
        guard = pack("<5I12xiH",0,0xb660cff2,0,0x42f4d989,0x05a33420,-1,0x80c8)
        _require(payload[start_spec+len(_decl("moFromEndSpec_c")):cut_sketch] == guard,
                 "Unexpected generated Pad start specification")
        omit(cut_sketch-10,ZERO,"Pad plane start-spec padding")

        settings = _wide("") + bytes(30) + pack("<2H4I",1,1,2,3,1,2)
        radial_at = _unique(payload,settings,"Sketch2 radial favorite settings",radial,cut)
        omit(radial_at+len(_wide(""))+26,ZERO,"Sketch2 radial favorite padding")

        cut_tail = pack("<H6I",0x8110,0,0,0,0x42e4bb9e,0x005fea90,0x2799ee40) + pack("<3I",0,0,1)
        pattern_class = record("moLPattern_c",cut,pattern)
        _require(payload[pattern_class-len(cut_tail):pattern_class] == cut_tail,
                 "Unexpected generated Pocket start/extent tail")
        omit(pattern_class-16,pack("<I",0x2799ee40),"Pocket start-spec trailing word")

        for at, role in ((line+100,"Pattern line"),(mirror_plane,"Mirror plane")):
            _require(payload.startswith(triplet,at+42),f"Unexpected generated {role} fallback")
            omit(at+74,NO_FALLBACK,role+" terminal fallback")

        fillet_favorite = _wide("") + bytes(18) + pack("<H",0x81b3) + COMPONENT
        fillet_at = _unique(payload,fillet_favorite,"Fillet favorite and selected component",three_d,face)
        omit(fillet_at+len(_wide(""))+14,ZERO,"Fillet radial favorite padding")

    omissions.sort(key=lambda item: item.offset)
    _require(all(prev.offset+len(prev.value) <= following.offset for prev,following in zip(omissions,omissions[1:])),
             "Overlapping generated release contractions")
    return tuple(omissions)


def retarget(payload, leaf, *, release):
    """Emit compact earlier feature history, retaining original operands and IDs."""
    plan = omission_plan(payload,leaf,release=release)
    result = bytearray(payload)
    for item in reversed(plan):
        del result[item.offset:item.offset+len(item.value)]
    result = bytes(result)
    names, _ = _named_history(result)
    authored_values = tuple((item.object_id,item.value) for item in read_scalars(payload,read_names(payload)))
    retained = tuple((item.object_id,item.value) for item in read_scalars(result,names))
    _require(retained == authored_values,"Compact release contraction changed typed feature dimensions")
    return result
