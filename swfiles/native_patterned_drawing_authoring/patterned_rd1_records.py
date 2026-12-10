# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author and qualify typed local records for a patterned-bore RD1 diameter."""

from math import hypot
from pathlib import PureWindowsPath
from struct import pack, pack_into


from .. import native_patterned_drawing as drawing
from ..native_drawing_radius_records import formatted_diameter
from ..native_patterned_cut_radius_author import wide
from .patterned_rd1_refs import producer_records


def radial_display(label_mm, cap_height_m, view_scale=1.):
    """Emit the paper anchor of the Front reference diameter."""
    result = bytearray(578)
    tag = drawing.declaration("moDisplayRadialDim_c")
    result[:len(tag)] = tag
    for at, form, value in (
        (28, "H", 138), (38, "I", 1), (42, "H", 0xffff), (46, "B", 3),
        (47, "I", 0xffffffff), (63, "I", 14), (71, "f", 58.), (80, "H", 0x8000),
        (83, "B", 8), (200, "d", -1.), (212, "I", 1), (226, "I", 1),
        (248, "Q", 0xffffffffffffffff), (260, "I", 1), (290, "I", 4),
        (390, "I", 2), (470, "I", 17), (528, "d", 1e-6), (536, "d", 1e-6), (574, "I", 1),
    ):
        pack_into("<" + form, result, at, value)
    for at in (55, 218, 232, 270):
        pack_into("<f", result, at, -1.)
    for at in (168, 402, 426, 504, 562):
        pack_into("<d", result, at, 1.)
    result[442:446] = wide("")
    pack_into("<3d", result, 446, label_mm[0] / 1000, label_mm[1] / 1000, -cap_height_m * view_scale / 2)
    return bytes(result)


def reference_handle():
    return (drawing.declaration("moRefDimHandle_c") + drawing.declaration("moChainComponent_c") + pack("<H", 2)
            + drawing.declaration("moReferenceChain_c") + pack("<H", 0)
            + drawing.declaration("moExtFeatureList_c") + pack("<I", 1))


def external_component(model_alias, reference_index):
    """Emit the external view component that owns the selected model edge."""
    return (drawing.declaration("moExtFeature_c") + pack("<3HBI", 50, 51, 4, 0, 1792477989)
            + wide("") * 3 + bytes(1) + wide("") + pack("<IIBH", 0xffffffff, reference_index, 0, 0x802e)
            + wide(model_alias))


def component_reference(model_alias, center, outer_radius_m, fields):
    """Emit the component's projection bounds and four local selection witnesses."""
    result = bytearray(693)
    tag = drawing.declaration("moReferenceInternal_c")
    result[:len(tag)] = tag
    pack_into("<H", result, 27, 0x8035)
    for at, form, value in (
        (70, "H", 2368), (103, "I", 101), (118, "f", 58.), (132, "I", 2024282),
        (143, "H", 0xffff), (147, "B", 3), (148, "Q", 0xffffffffffffffff), (156, "f", -1.),
        (174, "I", 5), (184, "4I", (0xffffffff, 31293425, 3187441236, 1469841410)),
        (198, "I", 350108), (202, "I", 1), (206, "I", 1), (232, "d", 1.), (241, "B", 1),
        (322, "H", 45), (324, "I", 3), (360, "I", 102), (374, "I", 0xffffffff),
        (380, "I", 0xffffffff), (418, "H", 151), (444, "I", 101), (452, "I", 101),
        (468, "Q", 0xffffffffffffffff), (484, "I", 0xffffffff), (488, "I", 203),
        (532, "2Q", (0xffffffffffffffff, 0xffffffffffffffff)), (566, "f", 58.), (587, "I", 0xffffffff),
    ):
        pack_into("<" + form, result, at, *(value if isinstance(value, tuple) else (value,)))
    for at in (79, 138, 424, 428, 480):
        result[at:at + 4] = wide("")
    result[332:350] = wide("Default")
    x, y, z = center
    half_depth = z / 2
    pack_into("<6d", result, 258, half_depth, outer_radius_m, outer_radius_m, z, -outer_radius_m, -outer_radius_m)
    pack_into("<d", result, 314, hypot(half_depth, outer_radius_m, outer_radius_m))
    for at, value in zip((328, 410, 448, 476), fields, strict=True):
        pack_into("<I", result, at, value)
    for at in (593, 617, 641, 665):
        pack_into("<3d", result, at, x, y, 0.)
    # The measured local field positions are relative to a 15-code-unit name.
    result[29:63] = wide(model_alias)
    return bytes(result)


def reference_parameter(radius_m):
    """Emit the native RD1 length parameter owned by the reference dimension."""
    result = bytearray(198)
    parameter = (drawing.declaration("moRefDim1E_c") + pack("<I", 2)
                 + drawing.declaration("moLengthParameter_c") + pack("<H", 0x8035) + wide("RD1"))
    result[:len(parameter)] = parameter
    pack_into("<BI", result, 66, 0x40, 0xffffffff)
    result[75:79] = wide("")
    pack_into("<d", result, 81, 2 * radius_m)
    pack_into("<I", result, 92, 16)
    pack_into("<dBBd", result, 137, 1., 0, 1, 1.)
    return bytes(result)


def selected_component_edge():
    result = bytearray(109)
    tag = drawing.declaration("moCompEdge_c")
    result[:len(tag)] = tag
    pack_into("<4H", result, len(tag), 0x8090, 2, 147, 203)
    for at in (32, 36):
        pack_into("<I", result, at, 104)
    pack_into("<2Q", result, 68, 0xffffffffffffffff, 0xffffffffffffffff)
    pack_into("<f", result, 102, 58.)
    return bytes(result)


def selected_model_edge(handle, namespace):
    """Emit the persistent selected edge header ahead of its two face producers."""
    return (drawing.declaration("moEdgeRef_c")
            + pack("<5I2QH", 1, 0, 4, 0x200, handle, namespace, namespace, 0))


def empty_favorite():
    """Emit the reference annotation's measured no-favorite style record."""
    result = bytearray(284)
    tag = drawing.declaration("moFavoriteHandle_c")
    result[:len(tag)] = tag
    for at, form, value in (
        (28, "I", 0xffffffff), (36, "d", -1.), (44, "H", 1), (46, "H", 1),
        (48, "I", 0xe0e243fd), (88, "d", -25.), (96, "I", 1), (174, "I", 1),
        (178, "H", 0x7ffc), (250, "I", 0xffffffff), (254, "I", 1), (264, "I", 0x0f4a75),
    ):
        pack_into("<" + form, result, at, value)
    for at in (102, 134, 166, 206, 222):
        pack_into("<d", result, at, 1.)
    result[230:246] = wide("") * 4
    return bytes(result)


def backup_diameter(radius_m, center, *, mirrored=False):
    """Emit the reference dimension's fallback label and two witnesses on the rim."""
    result = bytearray(378)
    kind = drawing.declaration("moDimBackupDef_c") + pack("<IdH", 1, 2 * radius_m, 0)
    caption = wide("<MOD-DIAM>") + wide("") * 3 + bytes(4)
    printed = wide(f" <MOD-DIAM>{formatted_diameter(radius_m)} ")
    beginning = kind + caption + printed
    result[:len(beginning)] = beginning
    for at in (112, 116, 128):
        pack_into("<I", result, at, 1)
    result[164:172] = wide("") * 2
    pack_into("<I", result, 172, 0xffffffff)
    result[184:188] = wide("")
    result[192:196] = b"one1"
    result[228:232] = wide("")
    pack_into("<2H", result, 232, 134, 56)
    rim_x = center[0] - radius_m if mirrored else center[0] + radius_m
    for at in (284, 308):
        pack_into("<3d", result, at, rim_x, center[1], 0.)
    result[338:342] = wide("")
    pack_into("<H", result, 376, 1)
    return bytes(result)


def dimension_records(data, *, outer_radius_m, component_index, component_fields, selector_handle, selector_namespace,
                      projected_edge_id, owner=None, occurrence=1, native_leader=None, document_stamp=None):
    """Emit the complete matched RD1 sequence from typed inputs."""
    model_alias = PureWindowsPath(data.model_leaf).stem + "-1"
    return b"".join((
        radial_display(data.label_xy_mm, data.center_m[2], data.view_scale), reference_handle(),
        external_component(model_alias, component_index),
        component_reference(model_alias, data.center_m, outer_radius_m, component_fields),
        reference_parameter(data.radius_m), selected_component_edge(),
        selected_model_edge(selector_handle, selector_namespace),
        producer_records(data, projected_edge_id=projected_edge_id, owner=owner,
                         occurrence=occurrence, leader=native_leader, document_stamp=document_stamp),
        empty_favorite(), backup_diameter(data.radius_m, data.center_m, mirrored=occurrence == -1),
    ))
