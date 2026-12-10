# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the generic drawing managers before the linked-model body."""

from dataclasses import dataclass
from re import finditer
from struct import pack, pack_into

from .emit_definition_prefix import _declaration, _text, _typed_front


@dataclass(frozen=True)
class ManagerLayout:
    relation_scalar: float = .34
    unused_view_alias: int = 0x8130
    sketch_manager_slot: int = 0x013C
    sketch_clock: tuple[int, int] = (0x01DD7FF1, 0xBDE5EE52)
    two_views: bool = False

    @classmethod
    def fresh(cls, instances, relation_scalar):
        if type(instances) is not int or instances not in (2, 3, 4):
            raise ValueError("Expected two to four measured pattern instances")
        extra = 2 * (instances - 2)
        return cls(relation_scalar, 0x8130 + extra, 0x013C + extra)


@dataclass(frozen=True)
class StyleLayout:
    line_alias: int = 0x819E
    view_sketch: bool = True
    primary_font: str = "Sketch"
    environment_slot: int = 0x049B
    view_xy_m: tuple[float, float] = (.140, .102)
    view_scale: float = 1.
    two_views: bool = False

    @classmethod
    def fresh(cls, instances):
        if type(instances) is not int or instances not in (2, 3, 4):
            raise ValueError("Expected two to four measured pattern instances")
        return cls(line_alias=0x819E + 19 * (instances - 2))


LINE_USE_ORDER = (
    "Auxilliary", "ChamferDim", "LinearDim", "LinearDimExt", "ArcLenDim", "Hidden",
    "CosmeticThread", "Explodelines", "Callout", "BendDown", "AngOrdinateDim", "Visible",
    "Detail", "Section", "Dimensions", "BreakLines", "OrdinateDimExt", "ChamferDimExt",
    "Crosshatch", "ViewArrow", "EmphasizedOutline", "AngleDimExt", "Adjoining Component",
    "TanHidden", "ArcLenDimExt", "AngleDim", "DiameterDim", "EnvelopComponent", "DiameterDimExt",
    "OrdinateDim", "CalloutExt", "AngOrdinateDimExt", "TanVisible", "RadialDim", "Centerlines",
    "DetailBorder", "RadialDimExt", "SpeedpakVisible", "BendUp",
)


def _alias(record, offset, before, after):
    if record[offset:offset + 2] != pack("<H", before):
        raise ValueError("The shared Front class alias has changed")
    pack_into("<H", record, offset, after)


def emit_definition_managers(front, *, layout=ManagerLayout()):
    """Emit moRelMgr_c through the byte before moReferenceModel_c."""
    if (layout.relation_scalar not in (.34, .35, .35000000000000003)
            or (layout.unused_view_alias, layout.sketch_manager_slot) not in
            ((0x812E, 0x013A), (0x8130, 0x013C), (0x8132, 0x013E), (0x8133, 0x013F),
             (0x8134, 0x0140), (0x8135, 0x0141), (0x8136, 0x0142), (0x8138, 0x0144))):
        raise ValueError("Unmeasured patterned Front manager layout")
    fixed = _typed_front(front)
    owners = (
        (16475, "moRelMgr_c"), (33809, "moView_c"), (35256, "moSketchBlockMgr_c"),
        (35497, "moLayerMgr_c"), (35523, "moLayerMask_c"), (35618, "moDrwCompPropMgr_c"),
        (35648, "moReferenceModel_c"),
    )
    if not all(fixed.startswith(_declaration(name), start) for start, name in owners):
        raise ValueError("The shared drawing manager frame has changed")
    start, stop = owners[0][0], owners[-1][0]
    result = bytearray(fixed[start:stop])

    for offset in (1233, 2179, 2677, 3183, 3685, 4199, 4737, 5695):
        _alias(result, offset, 0x803A, 0x8045 if layout.two_views else 0x8039)
    pack_into("<d", result, 4721, layout.relation_scalar)

    view = owners[1][0] - start
    unused = front["WIDE"]("Unused")
    for offset in range(view + 162, view + 1283, 140):
        if result[offset + 2:offset + 2 + len(unused)] != unused:
            raise ValueError("Expected an unused named-view slot")
        _alias(result, offset, 0x8101, 0x8160 if layout.two_views else layout.unused_view_alias)
    pack_into("<I", result, view + 1435, 16 if layout.two_views else 15)

    sketch = owners[2][0] - start
    pack_into("<II", result, sketch + 151, *layout.sketch_clock)
    pack_into("<H", result, sketch + 189, 0x016C if layout.two_views else layout.sketch_manager_slot)
    result[owners[4][0] - start + 83] = 0x7F if layout.two_views else 0x73
    return bytes(result)


def _line_settings(front, fixed, layout):
    # The 39 line-use rows are named and can be reordered without changing the
    # line-use styles. The last row is followed by a shared array-end word.
    rows = []
    for marker in finditer(rb"\xff\xfe\xff", fixed):
        start = marker.start()
        end = start + 4 + fixed[start + 3] * 2
        if fixed[end:end + 2] == pack("<H", 0x8130):
            rows.append((start, end, fixed[start + 4:end].decode("utf-16-le")))
    first = 50
    if (len(rows) != 39 or rows[0][0] != first or len({name for _, _, name in rows}) != 39
            or fixed[-2:] != pack("<H", 1)):
        raise ValueError("Unexpected shared drawing line-font configuration")
    by_use = {
        name: fixed[end + 2:after[0]]
        for (_, end, name), after in zip(rows, (*rows[1:], (len(fixed) - 2, 0, "")))
    }
    if layout.primary_font == "Sketch":
        by_use["ArcLenDim"] = by_use.pop("Sketch")
        order = LINE_USE_ORDER
    else:
        order = tuple(name for _, _, name in rows)
    if set(order) != by_use.keys():
        raise ValueError("Unexpected line-use names in the drawing style table")
    alias = pack("<H", layout.line_alias + 10)
    return fixed[:first] + b"".join(front["WIDE"](name) + alias + by_use[name] for name in order) + fixed[-2:]


def emit_definition_style_tail(front, *, author="FreeWorks", layout=StyleLayout()):
    """Emit the final uoSketch, line preferences and empty bill-of-materials records."""
    _text(author)
    if (layout.line_alias, layout.view_sketch, layout.primary_font, layout.environment_slot) not in (
        *((alias, True, "Sketch", 0x049B) for alias in (
            0x819C, 0x819E, 0x81A2, 0x81AF, 0x81B1, 0x81B5, 0x81C2, 0x81C4, 0x81C8,
        )),
        (0x81B1, False, "ArcLenDim", 0x049B),
        (0x81C4, False, "ArcLenDim", 0x049B), (0x81B2, False, "Sketch", 0x03E2),
        (0x81C5, False, "ArcLenDim", 0x03E2),
        (0x81EC, True, "Sketch", 0x049B),
    ):
        raise ValueError("Unmeasured patterned Front style layout")
    fixed = _typed_front(front)
    owners = (
        (36373, "uoSketch"), (36507, "moISO_c"), (36524, "moLineStyle_c"),
        (37020, "uiLineFontMgr_c"), (37065, "uiLFConfig_c"),
        (39365, "uiUserModelEnv_c"), (39644, "moBomInfoMgr_c"),
    )
    if not all(fixed.startswith(_declaration(name), start) for start, name in owners):
        raise ValueError("The shared drawing style frame has changed")

    start, stop = owners[0][0], owners[3][0]
    result = bytearray(fixed[start:stop])
    pack_into("<I", result, 14, 21 if layout.two_views else (13 if layout.view_sketch else 6))
    offset = 19
    center = layout.view_xy_m if layout.view_sketch else (0., 0.)
    pack_into("<4d", result, offset, *center, 0., layout.view_scale if layout.view_sketch else .5)
    pack_into("<4d", result, 88, .03730947600883355, .003955678041203031, 0., .9623268757980665)
    for offset in (68, 121, 210, 275, 344, 397):
        _alias(result, owners[2][0] - start + offset, 0x8126, layout.line_alias)

    # Counted initial line preference, then header and all named uses.
    result += fixed[stop:stop + 23] + front["WIDE"](layout.primary_font)
    result += _line_settings(front, fixed[owners[4][0]:owners[5][0]], layout)
    environment_at = owners[5][0]
    environment = bytearray(fixed[environment_at:])
    pack_into("<I", environment, 38, 0x07CD)
    pack_into("<H", environment, 52, layout.environment_slot)
    result += environment[:22] + front["WIDE"](author) + environment[38:]
    return bytes(result)
