# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and edit the measured two-part native mate angle records."""

from math import cos, degrees, isclose, isfinite, radians, sin, tan
from struct import pack, pack_into, unpack_from


FIXED = 'FreeWorks-Mate-Fixed-R10-1'
MOVER = 'FreeWorks-Complex-Component-1'
NEUTRAL_TITLE = 'Assembly'
RELATIVE_CASE_SIZE = 8604
DECLARATIONS = (
    (6, 'moMateCoincident'), (274, 'moPlaneRef_w'), (894, 'moAbsoluteRefPlnData_c'),
    (2320, 'moChainComponent_c'), (2346, 'moReferenceChain_c'), (2372, 'moExtFeatureList_c'),
    (3486, 'moMatePlanarAngleDim_c'), (6738, 'moDisplayAngularDim_c'),
    (7317, 'moFeatureDimHandle_c'), (7450, 'AngleDim_c'), (7470, 'moAngleParameter_c'),
    (8075, 'moFavoriteHandle_c'),
)
ALIASES = (
    (FIXED, 2), (MOVER, 2),
    ('Right Plane@' + FIXED, 1), ('Right Plane@' + MOVER, 1),
    ('Front Plane@' + FIXED, 1), ('Front Plane@' + MOVER, 1),
)
REFERENCE_SPANS = (
    (363, FIXED), (483, 'Right Plane@' + FIXED),
    (1346, MOVER), (1544, 'Right Plane@' + MOVER),
    (3823, FIXED), (3943, 'Front Plane@' + FIXED),
    (4780, MOVER), (4978, 'Front Plane@' + MOVER),
)
DRIVE = 7526, 8063
# Offsets measured after normalizing the eight counted CString identities.
FRAME_FIELDS = {
    'sin': (1475, 3035, 3143, 3357, 3389, 4909, 6287, 6395, 6641),
    'cos': (1467, 1499, 3027, 3059, 3135, 3167, 3365, 4901, 4933, 5437, 5678, 6279, 6311, 6387, 6419,
            6576, 6617, 6649),
    'negative_sin': (1491, 3051, 3159, 4925, 5429, 5670, 6303, 6411, 6568, 6625),
    'negative_cos': (3381,),
    'z_cos': (3405, 7597),
    'negative_z_cos': (6673,),
    'negative_z_sin': (3413, 6665),
    'half_sin': (7658, 7690, 8486),
    'half_cos': (7666, 8494, 8518),
    'negative_half_cos': (7682,),
    'negative_half_sin': (8510,),
    'callout_transverse': (7706, 7821),
    'negative_callout_transverse': (7869,),
    'callout_transverse_span': (8039,),
    'callout_vertical': (7714, 7829, 7877),
    'callout_length': (8542, 8558),
    'negative_callout_length': (7613,),
    'callout_origin': (7589,),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wide(text):
    raw = text.encode('utf-16-le')
    require(len(raw) <= 508, 'Expected a compact Unicode native mate label')
    return b'\xff\xfe\xff' + bytes((len(raw) // 2,)) + raw


def class_record(label):
    value = label.encode('ascii')
    return pack('<3H', 0xffff, 1, len(value)) + value


def replace_aliases(payload, old_title, new_title):
    require(old_title and new_title, 'Expected the native assembly title')
    for name, count in ALIASES:
        before, after = (wide(f'{name}@{title}') for title in (old_title, new_title))
        require(payload.count(before) == count, 'Unexpected component and datum mate reference identities')
        payload = payload.replace(before, after)
    return payload


def _near(a, b):
    return isclose(a, b, rel_tol=1e-12, abs_tol=1e-13)


def values(angle):
    s, c = sin(angle), cos(angle)
    half_s, half_c = sin(angle / 2), cos(angle / 2)
    length = .025 / tan(angle)
    transverse = length * half_s
    return {'sin': s, 'cos': c, 'negative_sin': -s, 'negative_cos': -c,
            'z_cos': .025 * c, 'negative_z_cos': -.025 * c, 'negative_z_sin': -.025 * s,
            'half_sin': half_s, 'half_cos': half_c,
            'negative_half_sin': -half_s, 'negative_half_cos': -half_c,
            'callout_transverse': transverse, 'negative_callout_transverse': -transverse,
            'callout_transverse_span': 2 * transverse, 'callout_vertical': length * half_c,
            'callout_length': length, 'negative_callout_length': -length,
            'callout_origin': -2 * transverse * half_s}


def validate_normalized(payload):
    require(len(payload) == RELATIVE_CASE_SIZE and payload[:6] == b'\xa7\x00\x00\x00\x02\x00',
            'Unexpected native two-mate archive framing')
    require(all(payload.startswith(class_record(label), offset) for offset, label in DECLARATIONS),
            'Unexpected Coincident, Planar Angle or display record class scaffold')
    require(payload.startswith(wide('FreeWorks-Right-Plane-Coincident'), 30)
            and payload.startswith(wide('FreeWorks-Front-Plane-Angle'), 3516)
            and payload.startswith(wide('D1'), 7496),
            'Unexpected native mate names or driving dimension')
    require(all(payload.startswith(wide(f'{name}@{NEUTRAL_TITLE}'), offset) for offset, name in REFERENCE_SPANS),
            'Native mate planes or component references are assigned to different records')
    result, repeated = (unpack_from('<d', payload, at)[0] for at in DRIVE)
    require(isfinite(result) and radians(30) - 1e-13 <= result <= radians(45) + 1e-13 and _near(result, repeated),
            'The two recorded angle scalars disagree or are outside the measured interval')
    current = values(result)
    for key, offsets in FRAME_FIELDS.items():
        require(all(_near(unpack_from('<d', payload, at)[0], current[key]) for at in offsets),
                f'Native mate field {key} disagrees with its bound angle')
    return result


def read_angle_mates(payload, assembly_title):
    """Return the current native angle in degrees after qualifying its records."""
    return degrees(validate_normalized(replace_aliases(payload, assembly_title, NEUTRAL_TITLE)))


def rewrite_angle_mates(payload, assembly_title, old_degrees, new_degrees):
    """Return bytes for a changed driving angle in the measured native layout."""
    normal = replace_aliases(payload, assembly_title, NEUTRAL_TITLE)
    old = validate_normalized(normal)
    require(isfinite(old_degrees) and _near(degrees(old), old_degrees), 'Native angle differs from the source setting')
    require(isfinite(new_degrees) and 30 <= new_degrees <= 45, 'Choose a native angle between 30 and 45 degrees')
    if _near(old_degrees, new_degrees):
        return payload
    target = radians(new_degrees)
    changed = bytearray(normal)
    for offset in DRIVE:
        pack_into('<d', changed, offset, target)
    updated = values(target)
    for field, offsets in FRAME_FIELDS.items():
        for offset in offsets:
            pack_into('<d', changed, offset, updated[field])
    result = replace_aliases(bytes(changed), NEUTRAL_TITLE, assembly_title)
    require(len(result) == len(payload) and _near(read_angle_mates(result, assembly_title), new_degrees),
            'Native mate angle failed exact layout readback')
    return result
