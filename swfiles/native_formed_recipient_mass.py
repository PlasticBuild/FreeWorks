"""Analytic regeneration of the measured centered emboss's native mass cache."""

from math import asin, comb, cos, fsum, isclose, pi, sin, sqrt
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree


CONFIG = "Contents/Config-0"
PARTITION = CONFIG + "-Partition"
CUTLIST = "docProps/Config-0-Cutlist-Properties.xml"
KEYWORDS = "swXmlContents/KeyWords"
DENSITY = 1000.0
WIDTH, HEIGHT, THICKNESS = .150, .120, .002
INNER_RIM, INNER_BLEND, OUTER_BLEND = .022, .003, .005
NO_MATERIAL = "Material <not specified>"
THREAD_CLASS = b"\xff\xff\x01\x00\x11\x00moCThreadRefMgr_c"
THREAD_FROM_END = 571
DENSITY_RECORDS = {66: (0, 1, 2, 1, 101), 70: (1, 2, 0, 1, 101)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def cosine_primitive(power, angle, sine, cosine):
    if power == 0:
        return angle
    if power == 1:
        return sine
    return (sine * cosine ** (power - 1) + (power - 1) * cosine_primitive(power - 2, angle, sine, cosine)) / power


def trig_primitive(i, j, angle):
    """Primitive of sin(angle)**i * cos(angle)**j for the four needed sine powers."""
    sine, cosine = sin(angle), cos(angle)
    if i == 0:
        return cosine_primitive(j, angle, sine, cosine)
    if i == 1:
        return -cosine ** (j + 1) / (j + 1)
    if i == 2:
        return cosine_primitive(j, angle, sine, cosine) - cosine_primitive(j + 2, angle, sine, cosine)
    if i == 3:
        return -cosine ** (j + 1) / (j + 1) + cosine ** (j + 3) / (j + 3)
    raise ValueError("Unexpected sine power in the measured circular section")


def arc_integral(arc, radial_power, height_power):
    """Integrate r**radial_power * z**height_power over dr for an exact circular arc."""
    center_r, center_z, radius, orientation, start, end = arc
    return fsum(
        comb(radial_power, i) * comb(height_power, j)
        * center_r ** (radial_power - i) * radius ** (i + 1)
        * center_z ** (height_power - j) * (orientation * radius) ** j
        * (trig_primitive(i, j + 1, end) - trig_primitive(i, j + 1, start))
        for i in range(radial_power + 1) for j in range(height_power + 1)
    )


def arc_area(arc):
    center_r, _, radius, _, start, end = arc
    return 2 * pi * radius * (center_r * (end - start) + radius * (cos(start) - cos(end)))


def profile(depth_mm):
    require(4.75 <= depth_mm <= 5.375, "The centered emboss depth is outside the measured geometry interval")
    depth = depth_mm / 1000
    total_blends = INNER_BLEND + OUTER_BLEND
    radial_separation = sqrt(total_blends ** 2 - (total_blends - depth) ** 2)
    rim = INNER_RIM + radial_separation
    tangent = asin(radial_separation / total_blends)

    def skin(offset):
        return (-depth - offset,
                (INNER_RIM, INNER_BLEND - depth, INNER_BLEND + offset, -1, 0, tangent),
                (rim, -OUTER_BLEND, OUTER_BLEND - offset, 1, -tangent, 0))

    return rim, skin(0), skin(THICKNESS)


def cache_report(depth_mm):
    """Generate the twelve SOLIDWORKS solid mass fields in SI units."""
    rim, upper, lower = profile(depth_mm)

    def skin_integral(skin, r_power, z_power):
        tip, inner, outer = skin
        flat = tip ** z_power * INNER_RIM ** (r_power + 1) / (r_power + 1)
        return fsum((flat, arc_integral(inner, r_power, z_power), arc_integral(outer, r_power, z_power)))

    def replacement(r_power, z_power):
        blank_integral = -(-THICKNESS) ** z_power * rim ** (r_power + 1) / (r_power + 1)
        return fsum((skin_integral(upper, r_power, z_power), -skin_integral(lower, r_power, z_power), -blank_integral))

    blank_volume = WIDTH * HEIGHT * THICKNESS
    volume = blank_volume + 2 * pi * replacement(1, 1)
    z_first = -blank_volume * THICKNESS / 2 + pi * replacement(1, 2)
    z_second = blank_volume * THICKNESS ** 2 / 3 + 2 * pi / 3 * replacement(1, 3)
    radial_second_correction = pi * replacement(3, 1)
    x_second = blank_volume * WIDTH ** 2 / 12 + radial_second_correction
    y_second = blank_volume * HEIGHT ** 2 / 12 + radial_second_correction
    center_z = z_first / volume
    centered_z_second = z_second - volume * center_z ** 2

    blank_area = 2 * (WIDTH * HEIGHT + (WIDTH + HEIGHT) * THICKNESS)
    added_area = fsum(arc_area(arc) for skin in (upper, lower) for arc in skin[1:])
    area = blank_area + added_area + 2 * pi * (INNER_RIM ** 2 - rim ** 2)
    # Reflection through either center plane makes all cross terms and X/Y COM analytically zero.
    return (0., 0., center_z, volume, area, DENSITY * volume,
            DENSITY * (y_second + centered_z_second), DENSITY * (x_second + centered_z_second),
            DENSITY * (x_second + y_second), 0., 0., 0.)


def reports_match(actual, calculated):
    for index, (raw, expected) in enumerate(zip(actual, calculated, strict=True)):
        # Native profile integrals are rounded doubles and the two independent saves
        # leave small nonzero residuals in mathematically symmetric positions.
        absolute = 1e-15 if index in (0, 1, 2) else (1e-19 if index >= 9 else 1e-20)
        if not isclose(raw, expected, rel_tol=2e-13, abs_tol=absolute):
            return False
    return True


def report_offset(config):
    thread_at = len(config) - THREAD_FROM_END
    require(thread_at >= 0 and config[thread_at:thread_at + len(THREAD_CLASS)] == THREAD_CLASS,
            "The measured thread-manager tail for the mass cache is missing")
    found = []
    for relative, prefix in DENSITY_RECORDS.items():
        density_at = thread_at + relative
        end = density_at + 13 * 8
        counter, = unpack_from("<I", config, density_at - 4)
        if (config[density_at-24:density_at-4] == pack("<5I", *prefix) and counter in (120, 124, 128)
                and config[end:end + 20] == b"\x01" + bytes(19)):
            found.append(density_at + 8)
    require(len(found) == 1, "The mass cache is outside its measured configuration record")
    return found[0]


def read_cache(streams):
    require(all(key in streams for key in (CONFIG, PARTITION, CUTLIST, KEYWORDS)),
            "Missing measured configuration or its material provenance")
    config = streams[CONFIG]
    start = report_offset(config)
    require(unpack_from("<d", config, start-8)[0] == DENSITY,
            "Part density is outside the qualified material-unset 1000 kg/m^3 case")
    raw_keywords = streams[KEYWORDS]
    require(raw_keywords.startswith(b"\x86<?xml "), "Unsupported native Keywords framing")
    try:
        cutlist = ElementTree.fromstring(streams[CUTLIST])
        keywords = ElementTree.fromstring(raw_keywords[1:])
    except ElementTree.ParseError as error:
        raise ValueError("The formed recipient material records cannot be read") from error
    materials = [entry.text for entry in cutlist.iter("CustomProperty") if entry.get("Name") == "MATERIAL"]
    material_features = [entry.get("Name") for entry in keywords.iter("Feature")
                         if entry.get("Type") == "SOLIDWORKS Materials"]
    addressed = [entry.get("Material") for entry in keywords.iter() if "Material" in entry.attrib]
    require(cutlist.tag == "Configuration" and cutlist.get("Name") == "Default"
            and keywords.tag == "Keywords" and materials == [NO_MATERIAL] and material_features and addressed
            and all(name == NO_MATERIAL for name in (*material_features, *addressed)),
            "Material or external density provenance is outside the measured recipient")
    return unpack_from("<12d", config, start)


def regenerate_mass_cache(streams, cache_depth_mm, geometry_depth_mm, *, xt, read_geometry):
    """Rewrite only the verified cache for the current primary, after geometry changes."""
    old, current = (cache_report(depth) for depth in (cache_depth_mm, geometry_depth_mm))
    require(reports_match(read_cache(streams), old),
            "The source mass cache disagrees with the measured prior depth or has overrides")
    shape = read_geometry(streams[PARTITION], xt)
    rim, _, _ = profile(geometry_depth_mm)
    shape_tuple = (shape.width_mm, shape.height_mm, shape.top_mm, shape.bottom_mm,
                   shape.tip_top_mm, shape.tip_bottom_mm, shape.rim_radius_mm, shape.volume_mm3)
    expected = (WIDTH * 1000, HEIGHT * 1000, 0., -THICKNESS * 1000, -geometry_depth_mm,
                -geometry_depth_mm - THICKNESS * 1000, rim * 1000, current[3] * 1e9)
    require(all(isclose(a, b, rel_tol=2e-13, abs_tol=1e-10) for a, b in zip(shape_tuple, expected, strict=True)),
            "The current native solid is outside the measured centered two-skin form")
    if cache_depth_mm == geometry_depth_mm:
        return {}
    config = bytearray(streams[CONFIG])
    pack_into("<12d", config, report_offset(config), *current)
    return {CONFIG: bytes(config)}
