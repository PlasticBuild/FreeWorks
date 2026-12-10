# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the qualified LongMover occurrence state with no CAD runtime."""

from functools import lru_cache
from hashlib import sha256
from math import hypot, isclose, isfinite, sqrt
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from

from .native_named_configuration_records import NS, XML_ASSEMBLY, XML_PART, config_records, require


_SOURCES = {
    "729ed8d41e8248eb76dc57d4e79c062fbe053bfadca0c3fffb9a1e106fe6b76d": (85047, 0, 14., 327),
    "6776550137f58ec0d7587c60f9bf0d46b173d0b7ef9a22c8cf07e33ffba81e00": (85890, 32, 11., 328),
}
_RESOLVE_SOURCES = {
    "926676dc97507853f48f4265c90be7406fc54e2c7d8b7c091f423baa1d9da473": (0, 14., 218, 8970, 10731, "007"),
    "6f6e952926cc4f9d51aeedaa574c06f14eaef79e07a93d1e0db897dbd208bb12": (32, 11., 219, 9034, 10827, "008"),
}
_MOVING_SIDECAR = "0317538ad4c82453be2787d93e3ebd6f7a85cab9daa08bdc7cf1735ea50e8edc"
_FIXED_SIDECAR = "e56547e6571f485b9170d2cd1312cb783f95f19c37f98748881d1580645e2e02"
_STOCK_SUPPRESSED = "c3e88ef2666101f8647a0bc3066d80078fc32206bba248b363c2fcac4fff3026"
_CONFIG = "Contents/Config-1"
_HEADER = _CONFIG + "-ModelHeader"
_RESOLVED = _CONFIG + "-ResolvedFeatures"
_MATES = _CONFIG + "-MatesList"
_LW = _CONFIG + "-LWDATA"
_DEFINITION = "Contents/Definition"
_CMGR = "Contents/CMgr"
_CMGR_HEADER = "Contents/CMgrHdr2"


@lru_cache(maxsize=1)
def _archive_codec():
    path = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"
    return run_path(str(path))


def _replace_once(raw, previous, updated):
    require(raw.count(previous) == 1, f"Expected a unique XML field {previous!r}")
    return raw.replace(previous, updated, 1)


def _node_tag(raw, kind, identity):
    matches = re.findall(rb"<" + kind + rb' id="' + identity + rb'" [^>]*>', raw)
    require(len(matches) == 1, f"Expected a unique XML owner {identity!r}")
    return matches[0]


def _attribute(tag, name):
    matches = re.findall(rb" " + name + rb'="[^"]*"', tag)
    require(len(matches) == 1, f"Expected a unique XML attribute {name!r}")
    return matches[0]


def _instance_tree(streams):
    source = streams[XML_ASSEMBLY]
    configs, active, models, _ = config_records(streams, XML_ASSEMBLY, "ASSEMBLY")
    require(active == 1 and configs[0][0] == "Default" and configs[1][0] == "LongMover",
            "Expected the saved LongMover assembly configuration")
    assembly = configs[1][1]
    refs = {ref.get("swID"): ref for ref in assembly.findall(NS + "swReference")}
    require(assembly.get("id") == "11" and set(refs) == {"24", "25"}
            and refs["24"].get("swModelRef") == "5" and refs["25"].get("swModelRef") == "14"
            and refs["25"].get("id") == "13" and refs["25"].get("swConfigurationName") == "LongTravel"
            and models["14"].get("swConfigurationName") == "LongTravel"
            and refs["24"].get("swTransform") == "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1",
            "The qualified LongMover occurrence ownership changed")

    moving_ref = _node_tag(source, b"swReference", b"13")
    updated_ref = _replace_once(moving_ref, b'swSuppressed="NO" swHidden="NO"',
                                b'swSuppressed="YES" swHidden="YES"')
    active_model = _node_tag(source, b"swModel", b"11")
    fixed_model = _node_tag(source, b"swModel", b"5")
    moving_model = _node_tag(source, b"swModel", b"14")
    reduced_model = moving_model
    for name in (b"swLastModifiedStamp", b"swConfigurationFlags", b"swBoundingBox"):
        reduced_model = _replace_once(reduced_model, _attribute(moving_model, name), b"")
    updated_model = _replace_once(active_model, _attribute(active_model, b"swBoundingBox"),
                                  _attribute(fixed_model, b"swBoundingBox"))
    # The proven instance index has an incremented XML view stamp. Retain all
    # binary stamps and clocks from the source envelope.
    stamp = int(assembly.attrib["swLastModifiedStamp"])
    updated_model = _replace_once(updated_model, _attribute(active_model, b"swLastModifiedStamp"),
                                  f' swLastModifiedStamp="{stamp + 1}"'.encode("ascii"))
    updated = _replace_once(source, moving_ref, updated_ref)
    updated = _replace_once(updated, active_model, updated_model)
    return _replace_once(updated, moving_model, reduced_model)


def _patch(record, offset, previous, updated):
    require(len(previous) == len(updated) and record[offset:offset + len(previous)] == previous,
            f"Unrecognized native suppression field at offset {offset}")
    record[offset:offset + len(previous)] = updated


def _number(record, offset, fmt, previous, updated):
    _patch(record, offset, pack("<" + fmt, previous), pack("<" + fmt, updated))


def _active_records(streams, path_growth, moving_state):
    config = bytearray(streams[_CONFIG])
    header = bytearray(streams[_HEADER])
    resolved = bytearray(streams[_RESOLVED])
    mates = bytearray(streams[_MATES])
    light = bytearray(streams[_LW])
    definition = bytearray(streams[_DEFINITION])
    # The saved path length changes the extended occurrence region once and
    # the active model header three times. The first occurrence is before it.
    header_growth = 3 * path_growth
    require(len(config) == 25311 + path_growth and len(header) == 3642 + header_growth
            and header == streams["Header2"] and header.count("LongMover".encode("utf-16-le")) == 1
            and unpack_from("<I", config, 1186 + path_growth)[0] == 25
            and config[1124 + path_growth:1178 + path_growth] == "FreeWorks-Mate-Moving-R12-1".encode("utf-16-le")
            and config[1523 + path_growth:1543 + path_growth] == "LongTravel".encode("utf-16-le"),
            "The native active occurrence binding changed")

    # All active bounds derive from the fixed occurrence's existing vector.
    fixed = bytes(config[394:474])
    require(config[390:394] == b"\xf0\x3f\x00\x01"
            and unpack_from("<9d", fixed) == (0., 0., .0075, .01, .01, .015, -.01, -.01, 0.),
            "The fixed occurrence bounds changed")
    old_bounds = bytes(header[3482 + header_growth:3562 + header_growth])
    _patch(config, 3677 + path_growth, old_bounds, fixed)
    _patch(config, 3758 + path_growth, old_bounds, fixed)
    _patch(header, 3482 + header_growth, old_bounds, fixed)
    _patch(light, 4, old_bounds, fixed)

    # Remove the moving instance's optional computed extents and update its
    # record length. Its placement and part-configuration link remain intact.
    bounds_start, bounds_end = 1429 + path_growth, 1509 + path_growth
    require(unpack_from("<3d", config, bounds_start) == (0., 0., .01125)
            and config[bounds_end:bounds_end + 6] == b"\x05\x00\x03\x00\x00\x00"
            and config[25036 + path_growth:25040 + path_growth] == b"\x02\x00\x00\x00",
            "The moving component's optional geometry record changed")
    _number(config, 1239 + path_growth, "d", moving_state, 0.)
    _number(config, bounds_start - 1, "B", 1, 0)
    region_length = 3820 + path_growth
    _number(config, 18, "I", region_length, region_length - (bounds_end - bounds_start))
    _number(config, 476, "H", 4, 3)
    _number(config, 25040 + path_growth, "I", 3, 1)
    del config[bounds_start:bounds_end]

    require(definition[3507:3521] == b"moBomInfoMgr_c" and resolved[5104:5117] == b"moMateGroup_c",
            "The native definition or mate group layout changed")
    _number(definition, 3484, "I", 2, 1)
    _number(header, 3454 + header_growth, "I", 2, 1)
    _number(resolved, 5194, "d", 2., 1.)
    for offset in (253, 3082, 3897, 6502):
        _number(mates, offset, "I", 0, 1)
    return {_CONFIG: bytes(config), _HEADER: bytes(header), "Header2": bytes(header),
            _DEFINITION: bytes(definition), _RESOLVED: bytes(resolved), _MATES: bytes(mates),
            _LW: bytes(light)}


def _configuration_manager(streams, path_growth, population_extent):
    manager = bytearray(streams[_CMGR])
    header = bytearray(streams[_CMGR_HEADER])
    active, default = 1194, 3777 + path_growth
    require(len(manager) == 4647 + path_growth and len(header) == 227
            and manager[171:188] == b"moConfiguration_c" and manager[1043:1059] == b"moConfigObject_c"
            and manager[210:228] == header[169:187] == "LongMover".encode("utf-16-le")
            and manager[365:369] == b"\xff\xfe\xff\x00" and manager[373:377] == b"\x80\x00\x04\x80"
            and manager[active:active + 20] == manager[default:default + 20]
            and manager[active:active + 4] == b"\x0a\x80\x07\x80"
            and unpack_from("<5I", manager, active + 4) == (2, 1, 1, 0, 2)
            and unpack_from("<I", manager, default + 20)[0] == 2
            and unpack_from("<I", manager, 385)[0] == unpack_from("<I", header, 161)[0],
            "The qualified configuration manager record layout changed")
    _number(manager, 369, "I", 2, 1)
    _number(manager, active + 20, "I", 2, 0)
    _number(header, 211, "I", population_extent, population_extent - 109)
    return {_CMGR: bytes(manager), _CMGR_HEADER: bytes(header)}


def suppress(raw: bytes) -> bytes:
    """Suppress the measured occurrence 25 in LongMover on the qualified source."""
    layout = _SOURCES.get(sha256(raw).hexdigest()) if isinstance(raw, bytes) and len(raw) in (85047, 85890) else None
    require(layout is not None and len(raw) == layout[0],
            "This assembly source has not been qualified for standalone LongMover suppression")
    _, path_growth, moving_state, population_extent = layout
    codec = _archive_codec()
    archive = codec["parse_archive"](raw)
    streams = {name: member.expanded for name, member in archive.streams.items()}
    updated = {XML_ASSEMBLY: _instance_tree(streams), **_active_records(streams, path_growth, moving_state),
               **_configuration_manager(streams, path_growth, population_extent)}
    encoded = codec["rewrite_archive"](archive, updated)
    result = codec["parse_archive"](encoded)
    require(len(encoded) == len(raw) and result.central == archive.central and result.footer == archive.footer,
            "Standalone suppression changed the archive envelope")
    require(all((result.streams[name].local, result.streams[name].central) == (member.local, member.central)
                for name, member in archive.streams.items()), "Standalone suppression moved native stream records")
    return encoded


def _xml_bounds(vector):
    values = unpack_from("<10d", vector)
    require(all(map(isfinite, values)), "Invalid retained native graphics bounds")
    return " ".join(format(value, ".16g") for value in (*values[6:9], *values[3:6]))


def _restore_instance_tree(streams, moving, scene, local, moving_stamp):
    source = streams[XML_ASSEMBLY]
    configs, active, models, _ = config_records(streams, XML_ASSEMBLY, "ASSEMBLY")
    part_config, _, _, _ = config_records(moving, XML_PART, "PART")
    require(active == 1 and configs[1][0] == "LongMover" and configs[1][1].attrib["id"] == "11"
            and part_config[1][0] == "LongTravel" and models["8"].attrib["swLastModifiedStamp"] == str(moving_stamp)
            and local == moving["Contents/Config-1-LWDATA"][4:84],
            "The retained occurrence and linked LongTravel configuration disagree")

    ref = _node_tag(source, b"swReference", b"13")
    ref_updated = _replace_once(ref, b'swSuppressed="YES" swHidden="YES"', b'swSuppressed="NO" swHidden="NO"')
    model = _node_tag(source, b"swModel", b"14")
    active_model = _node_tag(source, b"swModel", b"11")
    part_flags = part_config[1][1].attrib["swConfigurationFlags"]
    updated_model = _replace_once(model, b' swFileRef="9"/>', (
        f' swLastModifiedStamp="{moving_stamp}" swConfigurationFlags="{part_flags}"'
        f' swFileRef="9" swBoundingBox="{_xml_bounds(local)}"/>').encode("ascii"))
    updated_active = _replace_once(active_model, _attribute(active_model, b"swBoundingBox"),
                                   f' swBoundingBox="{_xml_bounds(scene)}"'.encode("ascii"))
    initial_stamp = int(configs[1][1].attrib["swLastModifiedStamp"]) - 1
    updated_active = _replace_once(updated_active, _attribute(active_model, b"swLastModifiedStamp"),
                                   f' swLastModifiedStamp="{initial_stamp}"'.encode("ascii"))
    result = _replace_once(source, ref, ref_updated)
    result = _replace_once(result, model, updated_model)
    return _replace_once(result, active_model, updated_active)


def _retained_bounds(streams, first, second, face_name):
    display = streams["Contents/DisplayLists"]
    tessellations = streams["FaceTessellations/000-000-" + face_name]
    scene = display[8:88]
    local = display[first:first + 80]
    require(display[:8] == b"\x01\0\0\0" * 2 and scene == display[4369:4449]
            and local == display[second:second + 80] == tessellations[14804:14884]
            and display[first + 82:first + 86] == b"\xff\xfe\xff\x0a"
            and display[first + 86:first + 106] == "LongTravel".encode("utf-16-le")
            and len(scene) == len(local) == 80 and scene != local,
            "The assembly no longer carries the qualified LongTravel graphics records")
    return scene, local


def _restored_records(streams, moving, scene, local, path_growth, state, population_extent, *, model_stamp=None):
    config = bytearray(streams[_CONFIG])
    header = bytearray(streams[_HEADER])
    light = bytearray(streams[_LW])
    header_growth = 3 * path_growth
    insert = 1429 + path_growth
    require(header == streams["Header2"] and unpack_from("<I", config, 1186 + path_growth)[0] == 25
            and config[insert:insert + 6] == b"\x05\0\x03\0\0\0"
            and config[1443 + path_growth:1463 + path_growth] == "LongTravel".encode("utf-16-le"),
            "The suppressed component binding changed")
    moving_stamp = unpack_from("<I", config, insert + 6)[0]
    if model_stamp is not None:
        _number(config, insert + 6, "I", moving_stamp, model_stamp)
        moving_stamp = model_stamp
    fixed = bytes(config[394:474])
    _patch(config, 3597 + path_growth, fixed, scene)
    _patch(config, 3678 + path_growth, fixed, scene)
    _patch(header, 3482 + header_growth, fixed, scene)
    _patch(light, 4, fixed, scene)
    _number(config, 18, "I", 3740 + path_growth, 3820 + path_growth)
    _number(config, 476, "H", 3, 4)
    _number(config, 1239 + path_growth, "d", 0., state)
    _number(config, insert - 1, "B", 0, 1)
    _number(config, 24960 + path_growth, "I", 1, 3)
    config[insert:insert] = local
    _number(header, 3454 + header_growth, "I", 1, 2)

    changes = {_CONFIG: bytes(config), _HEADER: bytes(header), "Header2": bytes(header), _LW: bytes(light),
               XML_ASSEMBLY: _restore_instance_tree(streams, moving, scene, local, moving_stamp)}
    scalars = {
        _DEFINITION: ((3484, "I", 1, 2),),
        _RESOLVED: ((5194, "d", 1., 2.),),
        _MATES: tuple((offset, "I", 1, 0) for offset in (253, 3082, 3897, 6502)),
        _CMGR: ((369, "I", 1, 2), (1214, "I", 0, 2)),
        _CMGR_HEADER: ((211, "I", population_extent, population_extent + 109),),
    }
    for name, fields in scalars.items():
        payload = bytearray(streams[name])
        for field in fields:
            _number(payload, *field)
        changes[name] = bytes(payload)
    return changes


def _part_bounds(part, slot):
    prefix = f"Contents/Config-{slot}"
    bounds = part[prefix + "-LWDATA"][4:84]
    require(len(bounds) == 80 and part[prefix].count(bounds) == 1, "The linked model has ambiguous local bounds")
    return bounds


def _placed_scene(fixed, local, transform):
    a, b = (unpack_from("<10d", box) for box in (fixed, local))
    first, second, axis, origin = (transform[off:off + 3] for off in (0, 4, 8, 12))
    center = tuple(offset + b[2] * normal for offset, normal in zip(origin, axis, strict=True))
    direction = tuple(tip - root for root, tip in zip(a[:3], center, strict=True))
    distance = sqrt(sum(delta * delta for delta in direction))
    require(distance > abs(a[-1] - b[-1]), "The linked fit spheres do not have the measured layout")
    fit_radius = (distance + a[-1] + b[-1]) / 2
    scale = (fit_radius - a[-1]) / distance
    target = tuple(root + scale * delta for root, delta in zip(a[:3], direction, strict=True))
    radial = tuple(b[3] * hypot(x, y) for x, y in zip(first, second, strict=True))
    ends = tuple(normal * b[5] for normal in axis)
    maximum = tuple(max(a[3 + i], origin[i] + max(0, ends[i]) + radial[i]) for i in range(3))
    minimum = tuple(min(a[6 + i], origin[i] + min(0, ends[i]) - radial[i]) for i in range(3))
    return pack("<10d", *target, *maximum, *minimum, fit_radius)


def _datum_bounds(box):
    _, _, _, right, far, high, left, near, low, _ = unpack_from("<10d", box)
    hx, hy, hz = (length / 2 + length * .05 for length in (right - left, far - near, high - low))
    y, z = (near + far) / 2, (low + high) / 2
    return ((-hx, y + hy, 0), (hx, -hx, hy, -hy), (0, y, 0),
            (-hx, 0, z - hz), (hx, -hx, hz, -hz), (0, 0, z),
            (0, y + hy, z + hz), (hz, -hz, hy, -hy), (0, y, z))


def _stock_records(streams, fixed_part, moving):
    configs, active, models, _ = config_records(streams, XML_ASSEMBLY, "ASSEMBLY")
    refs = {int(row.attrib["swID"]): row for row in configs[active][1].findall(NS + "swReference")}
    require(active == 1 and refs[25].get("swConfigurationName") == "LongTravel"
            and refs[25].get("swSuppressed") == "YES" and refs[24].get("swSuppressed") == "NO",
            "The active occurrence role changed")
    transform = tuple(map(float, refs[25].attrib["swTransform"].split()))
    require(len(transform) == 16 and transform[3::4] == (0, 0, 0, 1), "Invalid native occurrence placement")
    fixed, local = _part_bounds(fixed_part, 0), _part_bounds(moving, 1)
    require(fixed == streams[_CONFIG][394:474], "The grounded source bounds changed")
    scene = _placed_scene(fixed, local, transform)
    stamp = int(models["8"].attrib["swLastModifiedStamp"])
    changes = _restored_records(streams, moving, scene, local, 0, 12., 218, model_stamp=stamp)

    # The stock file's datum plane display was derived while the mover was absent.
    features = bytearray(changes[_RESOLVED])
    require(features[5104:5117] == b"moMateGroup_c", "The typed mate group changed")
    offsets = (2796, 2943, 2990, 3315, 3509, 3556, 3885, 4079, 4126)
    for offset, prior, target in zip(offsets, _datum_bounds(fixed), _datum_bounds(scene), strict=True):
        kind = f"<{len(prior)}d"
        actual = unpack_from(kind, features, offset)
        require(all(isclose(a, b, rel_tol=0, abs_tol=1e-15) for a, b in zip(prior, actual, strict=True)),
                "The native suppressed datum plane display fields changed")
        pack_into(kind, features, offset, *target)
    changes[_RESOLVED] = bytes(features)
    return changes


def resolve(raw: bytes, moving_raw: bytes, fixed_raw: bytes | None = None) -> bytes:
    """Resolve a qualified suppressed LongMover using its linked moving part."""
    source_pin = sha256(raw).hexdigest() if isinstance(raw, bytes) and len(raw) in (85047, 85890, 78229) else None
    layout = _RESOLVE_SOURCES.get(source_pin)
    stock = source_pin == _STOCK_SUPPRESSED
    require(layout is not None or stock, "This suppressed source has not been qualified for standalone LongMover resolution")
    require(isinstance(moving_raw, bytes) and sha256(moving_raw).hexdigest() == _MOVING_SIDECAR,
            "Standalone LongMover resolution requires the original linked LongTravel part")
    codec = _archive_codec()
    archive = codec["parse_archive"](raw)
    streams = {name: member.expanded for name, member in archive.streams.items()}
    moving_archive = codec["parse_archive"](moving_raw)
    moving = {name: member.expanded for name, member in moving_archive.streams.items()}
    if stock:
        require(isinstance(fixed_raw, bytes) and sha256(fixed_raw).hexdigest() == _FIXED_SIDECAR,
                "Stock LongMover resolution requires the original grounded part")
        fixed = {name: member.expanded for name, member in codec["parse_archive"](fixed_raw).streams.items()}
        changes = _stock_records(streams, fixed, moving)
    else:
        path_growth, moving_state, population_extent, first, second, face_name = layout
        scene, local = _retained_bounds(streams, first, second, face_name)
        changes = _restored_records(streams, moving, scene, local, path_growth, moving_state, population_extent)
    # The suppressed stream's reported packed size can be smaller than the
    # resolved payload. Keep opaque gaps and update the established index offsets.
    return codec["rewrite_archive"](archive, changes, relocate=True)
