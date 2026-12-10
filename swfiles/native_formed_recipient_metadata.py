"""Rewrite the measured placed-sheet bounds in native recipient metadata."""

from math import isclose, isfinite, sqrt
from struct import pack_into, unpack_from


CONFIG = "Contents/Config-0"
MODEL_HEADER = CONFIG + "-ModelHeader"
HEADER = "Header2"
LIGHTWEIGHT = CONFIG + "-LWDATA"
DISPLAY_STAMP = "_DL_VERSION_17000/DLUpdateStamp"
HEADER_BOX_FROM_END = 160
TIGHT_FIELDS = (2, 8, 9)
PADDED_FIELDS = (2, 5, 8, 9)
PLANE = b"\xff\xff\x01\x00\x15\x00moTransRefPlaneData_c"
HEADER_CLASS = b"\xff\xff\x01\x00\x0a\x00moHeader_c"
HEADER_BOX_PREFIX = b"\x06\x80" + bytes(10) + b"\x01\x00\x00\x00"
HEADER_BOX_SUFFIX = b"\xff" * 12 + b"\x02\x00\x00\x00"
VIEW_CLASS = b"\xff\xff\x01\x00\x0a\x00gcXhatch_c"
THICKNESS = .002


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def near(a, b):
    return isclose(a, b, rel_tol=0.0, abs_tol=2e-14)


def boxes(depth_mm):
    require(isfinite(depth_mm) and 0 < depth_mm < 8, "The circular emboss depth must be between 0 and 8 mm")
    half_x, half_y = .075, .060
    minimum_z = -(depth_mm / 1000 + THICKNESS)
    center_z = minimum_z / 2
    tight_radius = sqrt(half_x * half_x + half_y * half_y + center_z * center_z)
    tight = (0, 0, center_z, half_x, half_y, 0, -half_x, -half_y, minimum_z, tight_radius)

    # Native orthographic view limits add a 10% allowance to each half-axis.
    px, py = half_x + .10 * half_x, half_y + .10 * half_y
    pz = -.55 * minimum_z
    high, low = center_z + pz, center_z - pz
    padded_center = (high + low) / 2
    xy = (0, 0, 0, px, py, 0, -px, -py, 0, sqrt(px * px + py * py))
    xz = (0, 0, padded_center, px, 0, high, -px, 0, low, sqrt(px * px + pz * pz))
    yz = (0, 0, padded_center, 0, py, high, 0, -py, low, sqrt(py * py + pz * pz))
    return tight, xy, xz, yz, (pz, -pz)


def patch_checked(payload, at, expected, desired, fields):
    actual = unpack_from(f"<{len(expected)}d", payload, at)
    require(all(near(value, reference) for value, reference in zip(actual, expected, strict=True)),
            f"Unexpected native formed-sheet bounds at {at}")
    for field in fields:
        if expected[field] != desired[field]:
            pack_into("<d", payload, at + field * 8, desired[field])


def rewrite_metadata(streams, before_mm, after_mm):
    """Return expanded replacements for matched tight and viewport bounds.

    The Config mass report, DisplayLists and other saved caches stay unchanged.
    The enclosing writer must separately qualify the actual formed feature tree
    and primary Parasolid before using these metadata replacements.
    """
    before, after = boxes(before_mm), boxes(after_mm)
    keys = (CONFIG, MODEL_HEADER, HEADER, LIGHTWEIGHT, DISPLAY_STAMP, "ModelStamps")
    require(all(key in streams for key in keys), "The formed recipient lacks a measured metadata stream")
    config, model_header, header, light, stamp, revisions = (streams[key] for key in keys)
    plane_at = config.find(PLANE, 2300, 2500)
    require(plane_at >= 0 and config.find(PLANE, plane_at + 1, 2500) < 0,
            "Expected the unique measured recipient configuration plane record")
    config_at = plane_at + 52
    box_at = len(model_header) - HEADER_BOX_FROM_END
    require(config[config_at-8:config_at] == bytes(7) + b"\x01",
            "Recipient configuration bounds are outside the measured plane record")
    require(header == model_header and box_at >= len(HEADER_BOX_PREFIX) and model_header.startswith(HEADER_CLASS)
            and model_header[box_at - len(HEADER_BOX_PREFIX):box_at] == HEADER_BOX_PREFIX
            and model_header[box_at + 80:box_at + 80 + len(HEADER_BOX_SUFFIX)] == HEADER_BOX_SUFFIX,
            "Recipient model headers disagree or have an unsupported bounds record")
    require(len(light) == 1437 and light[92:92 + len(VIEW_CLASS)] == VIEW_CLASS
            and len(stamp) == 6 and len(revisions) == 12 and light[:4] == stamp[:4] == revisions[4:8],
            "Recipient lightweight viewport records or display stamps disagree")
    require(config[config_at:config_at + 80] == model_header[box_at:box_at + 80] == light[4:84],
            "Recipient tight model bounds disagree across Config, ModelHeader and LWDATA")

    changed_config, changed_header, changed_light = map(bytearray, (config, model_header, light))
    for payload, offset in ((changed_config, config_at), (changed_header, box_at), (changed_light, 4)):
        patch_checked(payload, offset, before[0], after[0], TIGHT_FIELDS)
    for i, position in enumerate((341, 735, 1133), 1):
        patch_checked(changed_light, position, before[i], after[i], PADDED_FIELDS if i != 1 else ())
    for position in (955, 1337):
        patch_checked(changed_light, position, before[4], after[4], (0, 1))

    expected = {CONFIG: config, MODEL_HEADER: model_header, HEADER: header, LIGHTWEIGHT: light}
    new_header = bytes(changed_header)
    result = {CONFIG: bytes(changed_config), MODEL_HEADER: new_header, HEADER: new_header,
              LIGHTWEIGHT: bytes(changed_light)}
    return {name: payload for name, payload in result.items() if payload != expected[name]}
