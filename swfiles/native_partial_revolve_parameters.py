# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and edit the measured angular fields of one native partial revolution.

These replacements cover the driving parameter and its display values. The
caller also needs to update the solid, topology references and model caches.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import cos, degrees, isclose, isfinite, pi, sin
import re
from struct import pack_into, unpack_from

from .native_counterbore_pmi import PMI, caption_offset
from .native_revolution_angle_record import read_angle, rewrite_partial
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.keywords import _parse_xml


HISTORY = 'Contents/Config-0-ResolvedFeatures'
KEYWORDS = 'swXmlContents/KeyWords'
PARTIAL_CLASSES = {
    -280: 'moLineRef_w', -263: 'moCompSketchEntHandle_c',
    0: 'moRevEndSpec_c', 72: 'moDisplayAngularDim_c', 655: 'moFeatureDimHandle_c',
    788: 'AngleDim_c', 808: 'moAngleParameter_c', 1413: 'moFavoriteHandle_c',
}


@dataclass(frozen=True)
class Sweep:
    end_spec: int
    feature_id: int
    feature_name: str
    radians: float


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def operands(angle):
    x, z = cos(angle), sin(angle)
    return {
        864: angle,
        919: .001 * x,
        935: -.001 * z,
        1207: .001 * (x - 1),
        1215: .001 * z,
        1377: .002 * sin(angle / 2),
        1401: angle,
        1824: -x,
        1832: -z,
    }


def inspect_history(payload):
    classes = dict(read_classes(payload))
    selected = [offset for offset, kind in classes.items() if kind == 'moRevEndSpec_c']
    active = [offset for offset, kind in classes.items() if kind == 'moRevolution_c']
    require(len(selected) == len(active) == 1, 'Expected one native revolution feature and end specification')
    end, = selected
    feature, = active
    require(feature < end - 280 and end + 1908 <= len(payload)
            and all(classes.get(end + delta) == kind for delta, kind in PARTIAL_CLASSES.items()),
            'Unexpected native angular dimension class framing')
    require(payload[end + 20:end + 48] == b'\x01' + b'\x00' * 27
            and payload[end + 1808:end + 1824] == bytes.fromhex('00000000000000fffeff000000010000'),
            'Unexpected native partial sweep mode or display transform')
    names = read_names(payload)
    owner = [item for item in names if item.offset == feature + 20 and item.object_id]
    label = [item for item in names if item.offset == end + 832 and item.value == 'D1']
    require(len(owner) == len(label) == 1, 'The native angular parameter lost its owning feature or name')
    values = [item for item in read_scalars(payload, names) if item.name_offset == label[0].offset]
    require(len(values) == 1 and values[0].object_id and values[0].offset == end + 864,
            'The native D1 is ambiguous or outside the typed angular parameter')
    current = values[0].value
    require(pi < current < 1.5 * pi, 'The native revolve lies outside the measured partial-sweep sector')
    expected = operands(current)
    expected.update({1255: -.001, 1840: 0., 1848: -1., 1856: 0., 1864: 0., 1872: -.001,
                     1880: 0., 1888: -.001, 1896: 0.})
    for offset, value in expected.items():
        actual, = unpack_from('<d', payload, end + offset)
        require(isclose(actual, value, rel_tol=0., abs_tol=2e-14),
                f'Native angular operand at {offset} disagrees with the driving sweep')
    return Sweep(end, owner[0].object_id, owner[0].value, current)


def edit_history(payload, sweep, angle):
    owner = read_angle(payload, feature_id=sweep.feature_id)
    require((owner.end_spec, owner.name, owner.radians) ==
            (sweep.end_spec, sweep.feature_name, sweep.radians),
            'The native angular dimension no longer belongs to the selected feature')
    result = rewrite_partial(payload, owner, angle)
    checked = inspect_history(result)
    require(checked == Sweep(sweep.end_spec, sweep.feature_id, sweep.feature_name, angle),
            'Native revolve parameter readback changed its identity')
    return result


def edit_keywords(payload, sweep, angle, *, feature_type="Revolve"):
    xml = _parse_xml(payload)
    owner = [item for item in xml.findall('Feature') if item.get('id') == str(sweep.feature_id)]
    require(len(owner) == 1 and owner[0].get('Name') == sweep.feature_name and owner[0].get('Type') == feature_type,
            'The native Keywords feature identity and resolved history disagree')
    dimension = owner[0].findall('Dimension[@Name="D1"]')
    require(len(dimension) == 1 and dimension[0].text and dimension[0].text.endswith('°'),
            'The native Keywords angle is unavailable')
    previous = dimension[0].text
    require(isclose(float(previous[:-1]), degrees(sweep.radians), rel_tol=0., abs_tol=.0051),
            'The native Keywords angle and resolved dimension disagree')
    # The native XML keeps its own display precision. A genuine 150.625°
    # edit writes 150.63°, independently of the full-precision driving value.
    rounded = Decimal(str(degrees(angle))).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    display = previous if angle == sweep.radians else format(rounded, 'f').rstrip('0').rstrip('.') + '°'
    identity = str(sweep.feature_id).encode('ascii')
    record = re.compile(rb'<Feature\b[^<>]*\bid="' + identity + rb'"[^<>]*>[^<>]*<Dimension Name="D1">(' +
                        re.escape(previous.encode('utf-8')) + rb')</Dimension>[^<>]*</Feature>')
    matches = list(record.finditer(payload))
    require(len(matches) == 1, 'The native Keywords angle has unexpected text framing')
    start, end = matches[0].span(1)
    result = payload[:start] + display.encode('utf-8') + payload[end:]
    checked = _parse_xml(result).find(f'Feature[@id="{sweep.feature_id}"]/Dimension[@Name="D1"]')
    require(checked is not None and checked.text == display, 'Native Keywords angle failed readback')
    return result


def parameter_replacements(streams, angle):
    """Return new parameter streams for the measured, unchanged sketch and axis."""
    require(isfinite(angle) and pi < angle < 1.5 * pi, 'Choose a partial sweep in the measured 180°–270° sector')
    history, pmi, keywords = (streams[key] for key in (HISTORY, PMI, KEYWORDS))
    sweep = inspect_history(history)
    require(len(pmi) == 12288 and pmi.startswith(b"unqlite\xdb|'\x12"), 'Unexpected native PMI page framing')
    caption = f'D1@{sweep.feature_name}'.encode('utf-8')
    offset = caption_offset(pmi, caption, b'<DIM>', b'Angle', dimension_type=1)
    observed, = unpack_from('>d', pmi, offset)
    require(observed == sweep.radians, 'The native PMI angle and resolved dimension disagree')
    new_keywords = edit_keywords(keywords, sweep, angle)
    if isclose(angle, sweep.radians, rel_tol=0, abs_tol=1e-14):
        return {}
    updated_pmi = bytearray(pmi)
    pack_into('>d', updated_pmi, offset, angle)
    return {HISTORY: edit_history(history, sweep, angle), PMI: bytes(updated_pmi), KEYWORDS: new_keywords}
