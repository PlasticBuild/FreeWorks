"""Decode the measured three-boss shared-sketch selected-region archive."""

from math import isclose, isfinite, sqrt
from struct import pack, unpack_from

from .selected_contour_records import ContourCursor, declaration, node_name


_OUTER = ((4, 2, 3), (3, 1, 2), (2, 4, 1), (1, 3, 4), (8, 8, 8), (7, 7, 7), (6, 6, 6), (5, 5, 5))
_DISK = ((16, 16, 16),)
_BOSS1 = declaration("moExtrusion_c") + node_name("Boss-Extrude1")
_BOSS2 = declaration("moICE_c") + node_name("Boss-Extrude2")
_BOSS3_NAME = node_name("Boss-Extrude3")
_LINE_SUPPORT = pack("<2HiI", 0x80c2, 0, -1, 0)
_COMPACT_SIZE = 44357


def _read_region(cursor, count, owner, *, saved=False):
    region = cursor.region(count)
    cursor.require(cursor.word() == 1, "Expected one selected-region bounds object")
    coordinates = cursor.bounds_header()
    kind, stored_owner, group, reserved, _flags = cursor.read("IHI12sI")
    cursor.require((kind, stored_owner, reserved) == (1, owner, bytes(12)), "Invalid bounds owner or context")
    if saved:
        cursor.require(cursor.read("HI") == (1, 100000 + group - 1), "Invalid persisted sketch region ID")
    return region, coordinates, group


def _match_geometry(cursor, region, coordinates, trims, bounds):
    cursor.require(region.trim_references == trims and
                   all(isclose(a, b, rel_tol=0, abs_tol=1e-13) for a, b in zip(coordinates, bounds, strict=True)),
                   "Selected trim references or bounds disagree with the measured sketch region")


def _region(cursor, trims, bounds, owner, group, *, saved=False):
    region, coordinates, stored_group = _read_region(cursor, len(trims), owner, saved=saved)
    cursor.require(stored_group == group, "Invalid sketch region group")
    _match_geometry(cursor, region, coordinates, trims, bounds)


def _annulus(cursor, owner, *, saved=False):
    region, coordinates, group = _read_region(cursor, 2, owner, saved=saved)
    cursor.require(group in (1, 2, 3, 4), "Invalid annular region group")
    x, y = 0.06433941090877615, 0.020478801107224796
    bounds = (x if group <= 2 else -x, y if group % 2 else -y, 0, 0.0282842712474619)
    trims = tuple((edge,) * 3 for edge in (4 + group, 11 + group))
    _match_geometry(cursor, region, coordinates, trims, bounds)
    return group


def _chooser(cursor, offset, index, count):
    cursor.offset, cursor.next_index = offset, index
    cursor.object("moContourChooser_c")
    cursor.require(cursor.word() == count, "Unexpected selected-region count")


def _group_prefix(cursor, owner, previous_regions, next_group, group_count):
    cursor.require(cursor.read("I H I I H I H") == (1, owner, 0, 1, 0, previous_regions, 3),
                   "Invalid shared sketch chooser tail")
    cursor.require(cursor.take(len(_LINE_SUPPORT)) == _LINE_SUPPORT, "Invalid shared sketch line support")
    cursor.require(cursor.read("IH") == (next_group, group_count), "Unexpected shared sketch group count")
    cursor.next_index += 1


def read_center_contours(payload, radius_mm):
    """Validate both serialized copies of all three selectors and their shared owners."""
    if len(payload) not in (53077, _COMPACT_SIZE, _COMPACT_SIZE + 32) or not payload.startswith(pack("<IH", 112, 21)):
        raise ValueError("Unsupported three-boss archive map")
    compact = len(payload) != 53077
    # The second compact return adds two longer path/title strings inside the first owner's record.
    shift = len(payload) - _COMPACT_SIZE if compact else 0
    first, second, third = (31274 + shift, 34284 + shift, 40644 + shift) if compact else (34594, 37604, 48764)
    third_alias = pack("<H", 0x8288 if compact else 0x82b4)
    chooser2, chooser3 = second + 280, third + 269
    sketch = declaration("moProfileFeature_c") + node_name("Sketch1")
    if (not payload.startswith(sketch, 6073) or unpack_from("<I", payload, 6125)[0] != 26 or
            not payload.startswith(_BOSS1, first) or not payload.startswith(_BOSS2, second) or
            not payload.startswith(third_alias + _BOSS3_NAME, third) or unpack_from("<H", payload, first + 79)[0] != 191):
        raise ValueError("Invalid Sketch1 and blind boss archive bindings")
    for offset, name in ((second + 73, "Sketch1<5>"), (third + 62, "Sketch1<6>")):
        if not payload.startswith(pack("<H", 0x80be) + node_name(name), offset):
            raise ValueError("Missing shared ProfileFeature occurrence")
    for offset, preceding_groups in ((chooser2, 4), (chooser3, 5)):
        if unpack_from("<IH", payload, offset - 6) != (preceding_groups, 191):
            raise ValueError("The preceding feature does not refer to the authoritative Sketch1")

    exterior = (0, 0, 0, 0.19170811146114813)
    disk = (0, 0, 0, radius_mm * 2 * sqrt(2) / 1000)
    start = 26697
    cursor = ContourCursor(payload, start - 6, len(payload), 358, max_segment=16)
    cursor.require(cursor.read("IH") == (100002, 2), "Expected two authoritative sketch region groups")
    groups = {1: (_OUTER, exterior), 2: (_DISK, disk)}
    for group in ((1, 2) if compact else (2, 1)):
        trims, bounds = groups[group]
        _region(cursor, trims, bounds, 191, group, saved=True)
    cursor.require(cursor.offset == (28865 + shift if compact else 29185) and
                   cursor.take(len(_LINE_SUPPORT)) == _LINE_SUPPORT,
                   "The first sketch region table does not end at its line support")

    _chooser(cursor, 29032 + shift if compact else 29352, cursor.next_index + 3, 2)
    _region(cursor, _OUTER[:4] + _DISK + _OUTER[4:], exterior, 191, 1)
    _region(cursor, _DISK, disk, 191, 2)
    cursor.require(cursor.offset == (30698 + shift if compact else 34018), "Unexpected first boss chooser extent")

    owner2, owner3 = (651, 862) if compact else (695, 970)
    _chooser(cursor, chooser2, owner2 + 2, 4)
    annuli = {1, 2, 3, 4}
    cursor.require({_annulus(cursor, owner2) for _ in range(4)} == annuli, "The chooser omits an annulus")
    _group_prefix(cursor, owner2, 0 if compact else 4, 100004, 4)
    cursor.require({_annulus(cursor, owner2, saved=True) for _ in range(4)} == annuli,
                   "The stored region group omits an annulus")
    cursor.require(cursor.offset == (37592 + shift if compact else 45712), "Unexpected annulus chooser extent")

    _chooser(cursor, chooser3, owner3 + 2, 1)
    _region(cursor, _DISK, disk, owner3, 1)
    _group_prefix(cursor, owner3, 0 if compact else 5, 100001, 1)
    _region(cursor, _DISK, disk, owner3, 1, saved=True)
    cursor.require(cursor.offset == (41403 + shift if compact else 50123), "Unexpected center disk chooser extent")


def center_depth_offsets(payload):
    if len(payload) == 53077:
        return 47617, 51926
    shift = len(payload) - _COMPACT_SIZE
    return 39497 + shift, 43206 + shift


def read_center_radius(payload, names, scalars):
    """Tie the named driving radius directly to the fixed-origin circle's native handle."""
    record, = (item for item in scalars if item.offset == 12749 and item.object_id == 53)
    radius = record.value
    if (not isfinite(radius) or not 0 < radius < 0.038 or
            not any(item.offset == record.name_offset and item.value == "CenterBossRadius" for item in names) or
            unpack_from("<I", payload, 12158) != (11,) or
            unpack_from("<HHIdiH", payload, 12226) != (25, 25, 1, -1.0, 1, 24) or
            unpack_from("<Hdd", payload, 10336) != (30, 0.0, 0.0) or
            unpack_from("<Hdd", payload, 10478) != (30, radius, 0.0) or
            unpack_from("<IHIHHHHii", payload, 13665) != (17, 2, 0, 0xfffe, 0, 0x80b7, 24, -1, 0) or
            unpack_from("<HIH", payload, 12778) != (0, 3, 2) or
            unpack_from("<HHii", payload, 12792) != (0x80d0, 10, -1, 0)):
        raise ValueError("The center radius is not directly bound to the fixed-origin circle")
    return radius * 1000


def blind_depth(payload, names, scalars, scalar_at, scalar_id):
    """Resolve D1 against its own six blind end-spec values inside the feature."""
    record, = (item for item in scalars if item.offset == scalar_at and item.object_id == scalar_id)
    depth = record.value
    signs = ((0, 1), (71, 1), (397, -1), (421, -1), (559, 1), (583, 1))
    if (not isfinite(depth) or depth <= 0 or
            not any(item.offset == record.name_offset and item.value == "D1" for item in names) or
            any(unpack_from("<d", payload, scalar_at + offset)[0] != sign * depth for offset, sign in signs) or
            unpack_from("<4I", payload, scalar_at + 567) != (8, 16, 1, 1)):
        raise ValueError("Expected six mutually consistent native blind depth fields")
    return depth * 1000
