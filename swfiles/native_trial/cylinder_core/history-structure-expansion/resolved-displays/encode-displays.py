"""Generate native sketch and blind-boss dimension display objects."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack_into


HERE = Path(__file__).resolve().parent
DEFAULTS = run_path(str(HERE.parent / "resolved-defaults" / "encode-defaults.py"))
RF = DEFAULTS["RF"]
API = RF["API"]
DECL, WIDE, le = RF["DECL"], RF["WIDE"], RF["le"]
RESOLVED, PARTITION, KEYWORDS = RF["RESOLVED"], RF["PARTITION"], RF["KEYWORDS"]


@dataclass(frozen=True)
class Display:
    radius_mm: float
    depth_mm: float
    radial_text_x: float = 0.013000000000000001
    radial_text_y: float = 0.011


class Layout:
    """Build a native fixed-layout record whose unused fields start zeroed."""

    def __init__(self, size):
        self.raw = bytearray(size)

    def set(self, offset, fmt, *fields):
        pack_into("<" + fmt, self.raw, offset, *fields)

    def text(self, offset, value=""):
        wire = WIDE(value)
        self.raw[offset:offset + len(wire)] = wire


def dimension_style(title, identifier, point, mode):
    layout = Layout(556)
    layout.set(16, "h", -1)
    layout.set(20, "Bi", 3, -1)
    layout.set(29, "f", -1.0)
    layout.set(37, "I", 10 if mode == 20 else 0)
    layout.set(47, "I", 17000)
    layout.set(55, "BH", 0x80, 0x800)
    layout.set(142, "d", 1.0)
    layout.set(151, "2I", 1, identifier)
    layout.set(178, "d", -1.0)
    layout.set(190, "I", 1)
    layout.set(196, "f", -1.0)
    layout.set(204, "I", 1)
    layout.set(210, "f", -1.0)
    layout.set(226, "q", -1)
    layout.set(238, "I", 1)
    layout.set(248, "f", -1.0)
    layout.set(268, "I", 4)
    layout.set(368, "I", 2)
    layout.set(380, "d", 1.0)
    layout.set(404, "d", 1.0)
    layout.text(420)
    layout.set(424, "3dI", *point, mode)
    layout.set(482, "d", 1.0)
    layout.set(506, "2d", 1e-6, 1e-6)
    layout.set(540, "dII", 1.0, 0, 1)
    return DECL(title) + layout.raw


def handle_component():
    return bytes(42) + bytes([255]) * 16 + bytes(20) + le("I", 17000) + bytes(15) + le("i", -1) + bytes(6)


def radial_handle(radius):
    fields = Layout(340)
    fields.set(0, "6H", 0x00b9, 0, 0, 1, 1, 0)
    fields.text(12, "R")
    for position in (18, 22, 26, 292, 336):
        fields.text(position)
    direction = (0.7633862853691146, 0.6459422414661738)
    fields.set(30, "7d", *direction, 0.0, 1.70293863659264, 0.007029386365926401, radius, -1.0)
    fields.set(216, "4H2d", 4, 2, 3, 2, *direction)
    fields.set(276, "4H", 2, 2, 0x427, 0x8000)
    fields.set(300, "id4Id", -1, radius, 8, 16, 1, 1, radius)
    return DECL("moSkDimHandleRadial_c") + handle_component() + fields.raw


def favorite_base(*, radial):
    layout = Layout(436)
    layout.set(4, "i", -1)
    layout.set(12, "d2HI", -1.0, 1, 1, 0xe0e243fd if radial else 0xe0e241fd)
    layout.set(64, "dH", -25.0, 1)
    for position in (78, 110, 142, 182, 198):
        layout.set(position, "d", 1.0)
    layout.set(150, "IH", 1, 0x7ffc)
    for position in (206, 210, 214, 218, 314, 318, 334, 378):
        layout.text(position)
    layout.set(226, "iI", -1, 1)
    layout.set(240, "I", 0x000f4a75)
    for position in (262, 266, 278):
        layout.set(position, "I", 1)
    layout.set(322, "i", -1)
    if radial:
        layout.set(342, "I", 0x66455f65)
        layout.set(382, "I", 0x00380096)
    return layout.raw


def radial_favorite_and_settings():
    fields = Layout(248)
    fields.text(52)
    fields.set(86, "2H4I", 2, 1, 2, 4, 1, 2)
    fields.set(106, "10I", *([1] * 10))
    fields.set(150, "I", 1)
    fields.text(162)
    fields.set(166, "HfiiI", 0xffff, -1.0, -1, 1, 0xffffffff)
    fields.set(208, "2I", 4, 1)
    fields.set(244, "2H", 0x8052, 1)
    return DECL("moFavoriteHandle_c") + favorite_base(radial=True) + fields.raw


def boss_handle():
    return (DECL("moFeatureDimHandle_c") + handle_component()
            + DECL("ParallelPlaneDistanceDim_c") + le("I", 1))


def boss_placement(radius, depth, *, match_display_depth=False):
    fields = Layout(564)
    display_depth = depth if match_display_depth else .015
    for offset, value in (
            (0, radius), (24, radius), (40, depth), (90, 1.0), (98, 1.0), (125, 1.0),
            (165, 1.0), (181, -1.0), (197, -radius), (221, 1.0), (254, 1.0),
            (278, 0.5), (286, 0.002), (302, -1.0), (366, -display_depth), (390, -display_depth), (456, -1.0)):
        fields.set(offset, "d", value)
    fields.set(72, "I", 1)
    fields.set(122, "2H", 1, 1)
    fields.set(220, "B", 0x80)
    fields.set(232, "2H", 1, 1)
    for position in (238, 242, 246, 250, 516, 560):
        fields.text(position)
    fields.set(440, "4H", 5, 2, 3, 2)
    fields.set(500, "4H", 2, 2, 0x427, 0x8000)
    fields.set(524, "id4Id", -1, depth, 8, 16, 1, 1, depth)
    return fields.raw


def boss_favorite():
    depth_options = le("4H", 0, 1, 0x100, 0) + bytes(56) + le("I", 1) + bytes(8)
    return le("H", 0x80d5) + favorite_base(radial=False) + depth_options


def build_displays(options, *, match_display_depth=False):
    """Generate the three observed display spans without reading native data."""
    radius, depth = options.radius_mm / 1000, options.depth_mm / 1000
    radial = dimension_style("moDisplayRadialDim_c", 200, (options.radial_text_x, options.radial_text_y, 0.0001), 20)
    linear = dimension_style("moDisplayDistanceDim_c", 201, (0.0, 0.0, 0.0), 18)
    return {
        "sketch display, radial handle and setting objects": (7306, 9070, radial + radial_handle(radius) + radial_favorite_and_settings()),
        "boss display and distance handle": (10737, 11490, linear + boss_handle()),
        "boss display placement and favorite": (11555, 12633,
                                                 boss_placement(radius, depth, match_display_depth=match_display_depth)
                                                 + boss_favorite()),
    }


def encode_history(binding, options, *, chooser_matches_geometry=False, match_display_depth=False):
    """Assemble the complete typed history, with no fixture or binary payload."""
    if not all(isfinite(value) and value > 0 for value in (options.radius_mm, options.depth_mm)):
        raise ValueError("Centered cylinder dimensions must be finite positive millimetre values")
    entries = {
        "defaults": (0, 5835, DEFAULTS["encode"]()),
        "circle-to-dimension group transition": (6954, 6978, bytes(22) + le("H", 1)),
    }
    entries.update(RF["PREVIOUS"]["build_pieces"](options.radius_mm, options.depth_mm))
    entries.update(RF["build_additions"](binding, box=(options.radius_mm, options.depth_mm)
                                         if chooser_matches_geometry else (10.0, 15.0)))
    entries.update(build_displays(options, match_display_depth=match_display_depth))
    result = bytearray()
    cursor = 0
    for name, (start, end, segment) in sorted(entries.items(), key=lambda item: item[1][0]):
        if start != cursor:
            raise ValueError(f"Missing or overlapping modeled history after {cursor}")
        if end - start != len(segment) and name != "per-body chooser and producer identity hops":
            raise ValueError(f"Unexpected fixed-layout record size for {name}")
        result.extend(segment)
        cursor = end
    if cursor != 12694:
        raise ValueError("Missing modeled history bytes at the end of the stream")
    return bytes(result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("core", type=Path)
    parser.add_argument("model_path", help="Original model path associated with the core owner")
    parser.add_argument("output", nargs="?", default=HERE, type=Path)
    args = parser.parse_args()
    source = API["read_archive"](args.core)
    binding = RF["Binding"](args.model_path, PureWindowsPath(args.model_path).stem)
    history = source.streams[RESOLVED].expanded
    base = Display(6.95, 20.4)
    RF["qualify"](history, build_displays(base))
    complete = encode_history(binding, base)
    changed = [i for i, (want, ours) in enumerate(zip(history, complete, strict=True)) if want != ours]
    if any(not 6260 <= i < 6276 for i in changed):
        raise ValueError(f"Unexpected generated native history changes at {changed[:30]}")
    variant = encode_history(binding, replace(base, radial_text_x=0.014))
    RF["PREVIOUS"]["save_control"](API, source, args.output / "01-fully-generated-resolved-history.SLDPRT",
                                  {RESOLVED: variant})
    print(f"Generated all {len(complete)} history bytes. Baseline differs only in rounding at {changed!r}.")


if __name__ == "__main__":
    main()
