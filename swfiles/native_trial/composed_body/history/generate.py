"""Assemble expanded v17000 composed-Copy streams for the measured bracket family."""

from functools import lru_cache
import json
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack


ASSETS = Path(__file__).resolve().with_name('generated-history-records-clean.json')
HISTORY = 'Contents/Config-0-ResolvedFeatures'
HEADER = 'Contents/Config-0-ModelHeader'
TITLE = 'FreshFW'
SEED_TITLE = 'FreeWorks-Fresh-Composed-Copy.SLDPRT'
FEATURE_IDS = (43, 47, 48)
SEED_PREVIOUS, SEED, REFLECTED, DUPLICATE = (101, 102, 103, 104)
BODY_ORDER = (DUPLICATE, SEED, REFLECTED)
WIDTH, HEIGHT = .030, .020
CREATED, SAVE_STAMP = (1728388800, 234)
DEFAULT_PROFILE = WIDTH, HEIGHT, WIDTH / 2, HEIGHT / 2, .003


def class_tag(name):
    value = name.encode('ascii')
    return pack('<3H', 0xffff, 1, len(value)) + value


def wide(text):
    value = text.encode('utf-16-le')
    return b'\xff\xfe\xff' + bytes((len(value) // 2,)) + value


def self_path(width):
    base = 'C:\\FreeWorks\\Native\\'
    leaf = f'\\{TITLE}.SLDPRT'
    return base + 'A' * (width - len(base) - len(leaf)) + leaf


def envelope(depth, translation, scale, profile=DEFAULT_PROFILE):
    x, y, z = translation
    width, height, *_ = profile
    lower = (-width * scale, 0., 0.)
    upper = (x * scale, (height + y) * scale, (depth + z) * scale)
    center = tuple((start + end) / 2 for start, end in zip(lower, upper))
    half = tuple((end - start) / 2 for start, end in zip(lower, upper))
    return (*center, *upper, *lower, hypot(*half))


def viewport_extent(bounds, axis, multiplier):
    lower, upper = bounds[6 + axis], bounds[3 + axis]
    if lower == 0. or multiplier == 1.:
        return bounds[axis] * multiplier
    half = (upper - lower) / 2
    if multiplier == -.1:
        return lower - .1 * half
    if multiplier == 2.1:
        return upper + .1 * half
    return half * multiplier


def field_value(spec, depth, translation, factor, bounds, path):
    key, *operands = spec
    if key == 'depth':
        return pack('<d', depth * operands[0])
    if key == 'translate':
        return pack('<d', translation[operands[0]])
    if key == 'dimension_point':
        axis, offset, sign = operands
        return pack('<d', (translation[axis] + (depth / 2 if offset is None else offset)) * sign)
    if key == 'factor':
        return pack('<d', factor)
    if key == 'bounds':
        return pack('<10d', *bounds)
    if key == 'view_extent':
        return pack('<d', viewport_extent(bounds, *operands))
    if key == 'mirror_extent':
        axis, multiplier = operands
        return pack('<d', bounds[axis] * multiplier)
    if key == 'body_id':
        return pack('<I', {'seed_previous': SEED_PREVIOUS, 'seed': SEED,
                           'reflected': REFLECTED, 'reflected_copy': DUPLICATE}[operands[0]])
    if key == 'copy_count':
        return pack('<III', 1, 1, 0)
    if key == 'scale_body_count':
        return pack('<H', len(BODY_ORDER))
    if key == 'self_path':
        return path.encode('utf-16-le')
    if key == 'title':
        return TITLE.encode('utf-16-le')
    if key == 'seed_title':
        return SEED_TITLE.encode('utf-16-le')
    raise ValueError(f'Unknown composed history field {key}')


@lru_cache(maxsize=1)
def layout_constants():
    return json.loads(ASSETS.read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def profile_codec():
    return run_path(str(Path(__file__).resolve().with_name('profile_history.py')))


def assemble_records(records, depth, translation, factor, bounds, path):
    payload = bytearray()
    for record in records:
        for field in record['fields']:
            value = bytes.fromhex(field) if isinstance(field, str) else field_value(
                field, depth, translation, factor, bounds, path)
            payload.extend(value)
    return bytes(payload)


def override_record(factor):
    return (pack('<H', 1) + class_tag('moPartConfigObject_c')
            + pack('<IIIH16xH3dIHi22x', 0, FEATURE_IDS[-1], 0, 0, 1, factor, factor, factor, 1, 1, -1)
            + wide('') * 2)


def biography_record():
    # Standard empty version biography: no recovered machine or author history.
    return class_tag('moBiography_c') + pack('<I', 0)


def version_record():
    # Same typed single-version records used by the standalone v17000 cylinder.
    first = pack('<I6xI', 1, 0x6ad70b1f) + wide('') + pack('<I', 17000)
    dates = pack('<5I10x', 1, 2024282 | 1 << 24, 0, 0xffffffff, 20)
    return class_tag('moVersionHistory_c') + first + class_tag('moDateCodeHistory_c') + dates


XML = '<?xml version="1.0" encoding="UTF-8"?>\r\n'


def feature_index(path):
    return (XML + '<swSolidWorks xmlns="http://www.solidworks.com/sw2003/schema" swObjCount="3" swVersion="17000">'
            '<swHeader swObjCount="1">'
            f'<swFile id="3" swDocType="PART" swCreationTime="{CREATED}" swPath="{path}"/></swHeader>'
            f'<swModelList swObjCount="1"><swModel id="2" swName="{path}" swConfigurationName="Default" '
            f'swConfigurationId="0" swLastModifiedStamp="{SAVE_STAMP}" swConfigurationFlags="-2143288960" '
            'swFileRef="3"/></swModelList><swConfigurationList swObjCount="1">'
            f'<swConfiguration id="1" swName="Default" swID="0" swReference="{TITLE}" '
            'swMostRecentConfiguration="YES" swConfigurationNeedsUpdate="NO" swDefeatureConfiguration="NO" '
            'swModelRef="2"/></swConfigurationList><swExtFeatureList swObjCount="0"/></swSolidWorks>\r\n').encode('ascii')


def display_length(value):
    return f'{value / .0254:.2f}'.rstrip('0').rstrip('.')


def parameters(values):
    return ''.join(f'<Dimension Name="D{i}">{display_length(value)}</Dimension>'
                   for i, value in enumerate(values, 1))


def feature(id_number, name, kind=None, children='', *, tag='Feature', extra=''):
    opening = f'<{tag} id="{id_number}" Name="{name}"'
    if kind is not None:
        opening += f' Type="{kind}"'
    opening += extra
    return opening + (f'>{children}</{tag}>' if children else '/>')


def keyword_index(depth, translation):
    folders = (
        (1, 'Annotations', 'Annotations'), (10, 'Surface Bodies', 'Surface Bodies'),
        (11, 'Material &lt;not specified&gt;', 'SOLIDWORKS Materials'), (12, 'Ambient', 'Ambient'),
        (13, 'Directional1', 'Directional'), (14, 'Directional2', 'Directional'),
        (15, 'Directional3', 'Directional'), (16, 'Equations', 'Equations'), (17, 'Notes', 'Notes'),
        (18, 'Notes1___EndTag___', 'Notes'), (19, '', 'Exploded Views'), (2, 'Front Plane', 'Plane'),
        (21, 'Markups', 'Markups'), (22, 'Sensors', 'Sensors'), (23, 'Favorites', 'Favorites'),
        (24, 'History', 'History'), (25, 'Selection Sets', 'Selection Sets'),
        (3, 'Top Plane', 'Plane'), (4, 'Right Plane', 'Plane'),
    )
    trailing = ((6, 'Lights and Cameras', 'Lights and Cameras'), (7, 'Design Binder', 'Design Binder'),
                (8, 'Comments', 'Comments'), (9, 'Solid Bodies', 'Solid Bodies'))
    model = (
        f'<Keywords id="{CREATED}" Name="{TITLE}">',
        '<Configuration id="0" Name="Default" Type="ConfigurationManager" Material="Material &lt;not specified&gt;"/>',
        feature(34, 'Boss-Extrude1', 'Boss-Extrude', parameters((depth,)), tag='Extrusion'),
        feature(42, 'Cut-Extrude1', tag='Extrusion', extra=' Dissectable="true" DissectableChildren="35" DissectableRoot="true"'),
        *(feature(*row) for row in folders),
        feature(FEATURE_IDS[0], 'Control-body-mirror', 'Mirror'),
        feature(FEATURE_IDS[1], 'Control-copy', 'Body-Move/Copy', parameters(translation)),
        feature(FEATURE_IDS[2], 'Control-scale', 'Scale'),
        *(feature(*row) for row in trailing),
        feature(26, 'Sketch1', children=parameters((HEIGHT, WIDTH)), tag='Sketch', extra=' Dissectable="true"'),
        feature(35, 'Sketch2', tag='Sketch', extra=' Dissectable="true"'),
        feature(5, 'Origin', 'Origin', tag='Sketch'),
        '</Keywords>\r\n',
    )
    return b'\x86' + (XML + ''.join(model)).encode('ascii')


def generate(depth_m, translation_m, factor, *, profile=DEFAULT_PROFILE):
    """Return expanded stream bytes except the active Parasolid Partition."""
    codec = profile_codec()
    profile = codec['validate_profile'](profile)
    translation = tuple(translation_m)
    if (len(translation) != 3 or not all(map(isfinite, translation))
            or translation[0] - 2 * profile[0] <= 1e-6 or not 0 < translation[1] <= .030
            or not 0 < translation[2] <= .030 or not isfinite(factor) or not 1. <= factor <= 1.625
            or not isfinite(depth_m) or depth_m <= 1e-6):
        raise ValueError('Expected positive depth and measured three-solid Copy and Scale range')
    layout = layout_constants()
    if layout['schema'] != 1:
        raise ValueError('Unsupported composed history record schema')
    path = self_path(layout['self_path_code_units'])
    bounds = envelope(depth_m, translation, factor, profile)
    if not all(map(isfinite, bounds)):
        raise ValueError('Native world bounds must be finite')
    streams = {name: assemble_records(records, depth_m, translation, factor, bounds, path)
               for name, records in layout['reference_records'].items()}
    if set(streams) != {'Contents/CMgr', 'Contents/Config-0', HEADER, HISTORY, 'Contents/Definition'}:
        raise ValueError('Incomplete composed history record inventory')
    keywords = keyword_index(depth_m, translation)
    if profile != DEFAULT_PROFILE:
        history = codec['transform_profile_history'](streams[HISTORY], DEFAULT_PROFILE, profile)
        drive_offsets = codec['copy_drive_offsets'](history)
        streams[HISTORY] = codec['transform_copy_anchors'](history, drive_offsets, DEFAULT_PROFILE, profile,
                                                         translation, translation)
        keywords = codec['rewrite_profile_index'](keywords, profile)
    return {**streams, 'Contents/CnfgObjs': override_record(factor), 'Contents/eModelLic': pack('<I', 4),
            'Header2': streams[HEADER], '_MO_VERSION_17000/Biography': biography_record(),
            '_MO_VERSION_17000/History': version_record(),
            'swXmlContents/Features': feature_index(path), 'swXmlContents/KeyWords': keywords}
