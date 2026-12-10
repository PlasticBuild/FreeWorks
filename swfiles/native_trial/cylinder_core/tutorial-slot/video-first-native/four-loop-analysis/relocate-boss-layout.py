"""Rebind the generated plain-slot boss to a measured four-bore sketch roster."""

from argparse import ArgumentParser
from math import isfinite
from pathlib import Path
from struct import pack, pack_into, unpack_from


FIRST_WALL = 844
PLAIN_BOSS_INDEX = 257
ALIASES = {
    875: 0x8109, 891: 0x8110, 895: 0x8109, 911: 0x8110, 915: 0x8109, 931: 0x8110, 935: 0x8109,
    973: 0x8105, 1013: 0x8107, 1017: 0x8109, 1037: 0x8110, 1041: 0x8109, 1057: 0x8110,
    1061: 0x8109, 1077: 0x8110, 1081: 0x8109, 1097: 0x8110, 1101: 0x8109, 1239: 0x8103,
    1243: 0x8105, 1315: 0x8105, 1391: 0x8124,
}
OBJECTS = {
    877: 0x10c, 897: 0x10c, 917: 0x10c, 937: 0x10c, 1019: 0x10c, 1043: 0x10c, 1063: 0x10c,
    1083: 0x10c, 1103: 0x10c, 1221: 0x101, 1229: 0x101, 1283: 0x108, 1285: 0x111,
    1287: 0x113, 1289: 0x115, 1291: 0x117, 1355: 0x11a, 1357: 0x11c, 1359: 0x11e,
    1361: 0x120, 1363: 0x122, 1447: 0x101,
}


def marker(name):
    return pack("<3H", 0xffff, 1, len(name)) + name.encode("ascii")


def boss_start(history):
    declaration = marker("moExtrusion_c")
    if history.count(declaration) != 1:
        raise ValueError("Expected one archived blind boss")
    return history.index(declaration)


def anchors(suffix):
    if boss_start(suffix) != 0 or suffix.find(marker("moPerBodyChooserData_c")) != 244:
        raise ValueError("Expected a version-17000 slot boss and its first per-body chooser")
    handle = marker("moCStringHandle_c")
    path_at = suffix.index(handle) + len(handle)
    if suffix[path_at:path_at + 3] != b"\xff\xfe\xff":
        raise ValueError("Expected the short UTF-16 owner path")
    title_at = path_at + 4 + 2 * suffix[path_at + 3]
    if suffix[title_at + 2:title_at + 5] != b"\xff\xfe\xff":
        raise ValueError("Expected the short UTF-16 owner title")
    dx = suffix.index(marker("moFromSktEntSurfIdRep_c"), title_at) - FIRST_WALL
    if len(suffix) != 3503 + dx or suffix.index(marker("moBBoxCenterData_c")) != 1143 + dx:
        raise ValueError("Unexpected owner-path relocation or boss-tail length")
    return title_at, dx


def relocate(plain, *, boss_index, display_class, length_class, favorite_class, revision,
             mark_revision, cached_value, anchor_xy):
    """Encode the measured four-contour layout from an already generated plain boss."""
    title_at, dx = anchors(plain)
    delta = boss_index - PLAIN_BOSS_INDEX
    if not 0 < delta < 0x4000 or any(not 0 < alias < boss_index for alias in
                                      (display_class, length_class, favorite_class)):
        raise ValueError("Expected measured class indexes from the preceding sketch")
    x, y = anchor_xy
    if any(not isfinite(value) for value in (x, y, cached_value)):
        raise ValueError("Expected finite boss display and cache values")
    data = bytearray(plain)

    def set_checked(fmt, position, expected, value):
        if unpack_from(fmt, data, position)[0] != expected:
            raise ValueError(f"Plain boss guard failed at suffix offset {position}")
        pack_into(fmt, data, position, value)

    set_checked("<H", title_at, 0x810d, 0x810d + delta)
    for position, former in (ALIASES | OBJECTS).items():
        set_checked("<H", position + dx, former, former + delta)
    for position, former, current in ((1572, 226, display_class), (2299, 210, length_class),
                                      (2928, 230, favorite_class)):
        set_checked("<H", position + dx, 0x8000 | former, 0x8000 | current)
    state_fields = (("<B", 58, 0xc0), ("<I", 93, revision), ("<d", 114, cached_value),
                    ("<I", 777 + dx, 8), ("<I", 1465 + dx, mark_revision), ("<B", 2871 + dx, 0x82))
    previous = tuple(unpack_from(fmt, data, position)[0] for fmt, position, _ in state_fields)
    if previous not in {(0x40, 119, 0.0, 0, 7, 0x80), (0xc0, 133, 0.0, 8, 9, 0x82)}:
        raise ValueError("Unrecognized plain-boss saved state")
    for fmt, position, value in state_fields:
        pack_into(fmt, data, position, value)
    for offset, coordinate in ((2364, x), (2372, y), (2388, x), (2396, y),
                               (2561, -x), (2577, -y)):
        pack_into("<d", data, offset + dx, coordinate)
    return bytes(data)


EXACT_GEOMETRY_CASES = (
    dict(boss_index=265, display_class=230, length_class=214, favorite_class=234,
         revision=135, mark_revision=10, cached_value=0.016,
         anchor_xy=(0.07433941090877615, 0.020478801107224796)),
    dict(boss_index=287, display_class=252, length_class=214, favorite_class=256,
         revision=153, mark_revision=15, cached_value=0.0,
         anchor_xy=(0.07333941090877615, 0.020478801107224796)),
)

EXACT_CONSTRAINED_CASES = (
    dict(boss_index=318, display_class=271, length_class=218, favorite_class=275,
         revision=137, mark_revision=12, cached_value=0.015,
         anchor_xy=(0.07433941090877615, 0.020478801107224796)),
    dict(boss_index=318, display_class=271, length_class=218, favorite_class=275,
         revision=151, mark_revision=14, cached_value=0.015,
         anchor_xy=(0.07333941090877615, 0.020478801107224796)),
)


def verify(traces):
    cases = (traces / "cases.txt").read_text(encoding="utf-8").splitlines()
    histories = [(traces / f"{name}.history").read_bytes() for name in cases]
    if len(histories) != 4:
        raise ValueError("Expected plain native, R10 native, R9 native and generated plain controls")
    plain, radius10, radius9, generated = (history[boss_start(history):] for history in histories)
    for observed, case in zip((radius10, radius9), EXACT_GEOMETRY_CASES, strict=True):
        got = relocate(plain, **case)
        differences = {index for index, (before, after) in enumerate(zip(got, observed, strict=True)) if before != after}
        if differences != {182, 183, 184, 185}:
            raise ValueError(f"Unexpected bytes remain in the independently relocated boss: {sorted(differences)}")
        model = relocate(generated, **case)
        title_at, dx = anchors(model)
        assert unpack_from("<H", model, title_at)[0] == 0x810d + case["boss_index"] - PLAIN_BOSS_INDEX
        assert unpack_from("<d", model, 2364 + dx)[0] == case["anchor_xy"][0]
        print(f"Boss @{case['boss_index']} matches native after excluding the four saved-time bytes. "
              f"Generated owner strings retain their verified layout in {len(model)} bytes.")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path)
    verify(parser.parse_args().traces)
