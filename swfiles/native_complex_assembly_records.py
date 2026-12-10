# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write measured native assembly records for the variable linked bracket."""

from functools import lru_cache
from math import atan2, cos, degrees, hypot, isclose, isfinite, radians, sin
from pathlib import Path, PureWindowsPath
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import escape


CONFIG = 'Contents/Config-0'
MATES = CONFIG + '-MatesList'
HEADER = CONFIG + '-ModelHeader'
HISTORY = CONFIG + '-ResolvedFeatures'
MANAGER = 'Contents/CMgr'
TREE = 'swXmlContents/COMPINSTANCETREE'
BIO = '_MO_VERSION_17000/Biography'
STREAMS = (MANAGER, CONFIG, MATES, HEADER, HISTORY, 'Contents/Definition',
           '_MO_VERSION_17000/History', BIO, TREE)
SCHEMA = '{http://www.solidworks.com/sw2003/schema}'
XML_POSE_FIXED = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
MOVE_Z = .025
FIXED = 'FreeWorks-Mate-Fixed-R10.SLDPRT'
MOVER = 'FreeWorks-Complex-Component.SLDPRT'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def numeric(text, count):
    values = tuple(map(float, text.split()))
    require(len(values) == count and all(map(isfinite, values)), f'Expected {count} finite coordinates')
    return values


def near(a, b):
    return isclose(a, b, rel_tol=1e-11, abs_tol=1e-12)


def equal(a, b):
    return len(a) == len(b) and all(near(x, y) for x, y in zip(a, b))


def qualified_box(values):
    values = tuple(values)
    require(len(values) == 6 and all(map(isfinite, values))
            and all(lo < hi for lo, hi in zip(values[:3], values[3:])), 'Expected finite native model or assembly bounds')
    return tuple(0. if abs(value) < 1e-15 else value for value in values)


def wide(value):
    encoded = value.encode('utf-16-le')
    require(len(encoded) // 2 < 255, 'Expected compact Unicode CArchive reference')
    return b'\xff\xfe\xff' + bytes((len(encoded) // 2,)) + encoded


def replace_unique(payload, old, new, context):
    require(payload.count(old) == 1, f'Expected one qualified record in {context}')
    return payload.replace(old, new)


def compact_streams(streams):
    result = {name: streams[name] for name in STREAMS}
    label = b'moBiography_c'
    result[BIO] = pack('<3H', 0xffff, 1, len(label)) + label + bytes(4)
    return result


def bindings(xml):
    require(b'<!' not in xml and b'swVersion="17000"' in xml, 'Expected native assembly version 17000')
    root = fromstring(xml)
    files = {node.attrib['id']: node for node in root.findall(f'{SCHEMA}swHeader/{SCHEMA}swFile')}
    models = {node.attrib['id']: node for node in root.findall(f'{SCHEMA}swModelList/{SCHEMA}swModel')}
    require(files.keys() == {'3', '6', '9'} and models.keys() == {'2', '5', '8'},
            'Unexpected native component file and model roster')
    require(tuple(models[key].attrib['swFileRef'] for key in ('2','5','8')) == ('3','6','9'),
            'The assembly and part models do not bind to the expected native files')
    require(tuple(files[key].attrib['swDocType'] for key in ('3','6','9')) == ('ASSEMBLY','PART','PART'),
            'Unexpected linked document types')
    refs = {node.attrib['swID']: node for node in models['2'].findall(f'{SCHEMA}swReference')}
    require(refs.keys() == {'24', '25'} and tuple(refs[key].attrib['swModelRef'] for key in ('24','25')) == ('5','8'),
            'Expected the two original native component instances and their model links')
    require(all(ref.attrib.get('swReferenceNumber') == '1' and ref.attrib.get('swSuppressed') == 'NO'
                for ref in refs.values()), 'The linked component instance state changed')
    return files, models, refs


def xml_attr(payload, element, identity, attribute, old, value, *, identity_name=b'id'):
    match = rb'<'+element+rb'\s+[^<>]*\b'+identity_name+rb'="'+identity.encode('ascii')+rb'"[^<>]*>'
    prefix = b' '+attribute+b'="'
    old, new = (prefix + escape(item, {'"':'&quot;'}).encode('utf-8') + b'"' for item in (old,value))
    result, count = re.subn(match, lambda row: replace_unique(row[0], old, new, element.decode()), payload)
    require(count == 1, f'Expected unique XML {element!r} record {identity}')
    return result


def center_and_radius(box):
    center = tuple((lo + hi) / 2 for lo, hi in zip(box[:3], box[3:]))
    return center, hypot(*(hi - value for hi, value in zip(box[3:], center)))


def record_bounds(box, *, center=None, radius=None):
    measured, diagonal = center_and_radius(box)
    return (*(measured if center is None else center), *box[3:], *box[:3], diagonal if radius is None else radius)


def world_bounds(box, mover):
    center, _ = center_and_radius(box)
    _, radius = center_and_radius(mover)
    # Native fit is centered vertically on the bracket, at or above its datum,
    # while the envelope still includes the separate grounded cylinder.
    return record_bounds(box, center=(*center[:2], (box[5] + MOVE_Z) / 2), radius=radius)


def posed_box(fixed, mover, pose):
    c, s = pose[5:7]
    lower = (mover[0], c * mover[1] - s * mover[5], MOVE_Z + s * mover[1] + c * mover[2])
    upper = (mover[3], c * mover[4] - s * mover[2], MOVE_Z + s * mover[4] + c * mover[5])
    return tuple(map(min, zip(fixed[:3], lower))) + tuple(map(max, zip(fixed[3:], upper)))


def write_box(payload, at, old, new, context):
    require(0 <= at <= len(payload) - 80 and equal(unpack_from('<10d', payload, at), old),
            f'Unrecognized {context} bounding record at {at}')
    if not equal(old, new):
        pack_into('<10d', payload, at, *new)


def compact_pose(pose):
    return (*pose[:3], *pose[4:7], *pose[8:11], *pose[12:])


def set_moving_pose(data, boundary, old_pose, pose, stamp):
    token = pack('<13d', *compact_pose(old_pose))
    prefix = data[:boundary]
    require(prefix.count(token) == 1, 'Expected one native moving-component placement record')
    offset = prefix.index(token)
    require(offset + 228 <= boundary and 0 <= stamp < 0xffffffff
            and unpack_from('<I', data, offset + 224)[0] == stamp,
            'The moving-component placement stamp disagrees with the file index')
    pack_into('<13d', data, offset, *compact_pose(pose))
    pack_into('<I', data, offset + 224, stamp + 1)


def config_records(payload, owner, relative, old_fixed, old_mover, mover, old_world, world, pose_update=None):
    boundary = unpack_from('<I', payload, 18)[0] + 22
    require(22 <= boundary <= len(payload) - 4 and unpack_from('<I', payload, boundary)[0] == len(payload) - boundary - 4,
            'Unexpected Config-0 relative length fields')
    data = bytearray(payload)
    title_length = len(PureWindowsPath(owner).stem.encode('utf-16-le'))
    fixed_box_at = 334 + title_length
    expected_fixed = record_bounds(old_fixed)
    write_box(data, fixed_box_at, expected_fixed, expected_fixed, 'fixed component')
    path_at = data.find(wide(owner), fixed_box_at + 80, boundary)
    require(path_at >= 0, 'Missing assembly path in the configuration link prefix')
    mover_box_at = path_at + len(wide(owner)) + 472 + title_length
    write_box(data, mover_box_at, record_bounds(old_mover), record_bounds(mover), 'linked bracket')
    for gap in (165, 84):
        write_box(data, boundary - gap, world_bounds(old_world, old_mover), world_bounds(world, mover), 'assembly')
    if pose_update is not None:
        set_moving_pose(data, boundary, *pose_update)
    prefix = bytearray(replace_unique(bytes(data[:boundary]), wide(owner), wide(relative), CONFIG))
    require(wide(owner) not in data[boundary:], 'Unexpected assembly path in configuration tail')
    pack_into('<I', prefix, 18, len(prefix) - 22)
    return bytes(prefix) + bytes(data[boundary:])


def validate_angle(refs, mates):
    require(equal(numeric(refs['24'].attrib['swTransform'], 16), XML_POSE_FIXED), 'The grounded component moved')
    pose = numeric(refs['25'].attrib['swTransform'], 16)
    theta = atan2(pose[6], pose[5])
    require(30 - 1e-9 <= degrees(theta) <= 45 + 1e-9, 'Expected the measured native mate-angle range')
    require(equal(pose, (1., 0., 0., 0., 0., pose[5], pose[6], 0., 0., -pose[6], pose[5], 0., 0., 0., MOVE_Z, 1.)),
            'Unexpected linked bracket placement')
    parameter = b'moAngleParameter_c'
    offset = mates.find(parameter)
    require(mates[4:6] == b'\x02\x00' and mates.count(b'moMatePlanarAngleDim_c') == 1
            and mates.count(parameter) == 1 and mates[offset + 20:offset + 28] == wide('D1')
            and offset + 595 < len(mates)
            and all(near(unpack_from('<d', mates, offset + delta)[0], theta) for delta in (50, 587)),
            'Expected two native mates and one matching typed driving angle')
    return pose, degrees(theta)


def rewrite_expanded(streams, published, fixed_leaf, mover_leaf, angle_degrees, fixed_box_m, mover_box_m, assembly_box_m):
    files, models, refs = bindings(streams[TREE])
    sources = {key: files[key].attrib['swPath'] for key in ('3','6','9')}
    relative = {key: PureWindowsPath(value).name for key, value in sources.items()}
    require((relative['6'], relative['9'], fixed_leaf, mover_leaf) == (FIXED, MOVER, FIXED, MOVER),
            'The selected part files do not match the native assembly bindings')
    require(published.suffix.casefold() == '.sldasm', 'Expected a native assembly destination')
    for identity, file_id in (('24','6'), ('25','9')):
        require(refs[identity].attrib['swComponentName'] == PureWindowsPath(relative[file_id]).stem,
                'A native component alias changed')
    old_world, old_fixed, old_mover = [numeric(models[key].attrib['swBoundingBox'], 6) for key in ('2','5','8')]
    fixed, mover, world = map(qualified_box, (fixed_box_m, mover_box_m, assembly_box_m))
    require(equal(old_fixed, fixed), 'The grounded native cylinder changed')
    old_pose, old_angle = validate_angle(refs, streams[MATES])
    require(isfinite(angle_degrees) and 30 <= angle_degrees <= 45, 'The driving angle must be between 30 and 45 degrees')
    pose = old_pose
    pose_update = None
    if not near(old_angle, angle_degrees):
        c, s = cos(radians(angle_degrees)), sin(radians(angle_degrees))
        pose = (1., 0., 0., 0., 0., c, s, 0., 0., -s, c, 0., 0., 0., MOVE_Z, 1.)
        stamp = int(refs['25'].attrib['swTransformStamp'])
        pose_update = (old_pose, pose, stamp)
    projected = posed_box(fixed, mover, pose)
    require(all(low - 1e-12 <= value for low, value in zip(projected[:3], world[:3]))
            and all(high + 1e-12 >= value for high, value in zip(projected[3:], world[3:])),
            'Assembly solids extend outside the posed native component envelope')
    # SOLIDWORKS serializes the rotated whole-component envelope. Its Y range can
    # be wider than the union of three individually transformed, separated solids.
    world = projected

    result = compact_streams(streams)
    result[CONFIG] = config_records(result[CONFIG], sources['3'], relative['3'], old_fixed,
                                    old_mover, mover, old_world, world, pose_update)
    result[MANAGER] = replace_unique(result[MANAGER], wide(sources['3']), wide(relative['3']), MANAGER)
    header = bytearray(result[HEADER])
    write_box(header, len(header) - 160, world_bounds(old_world, old_mover), world_bounds(world, mover), 'ModelHeader')
    header = bytes(header)
    xml = result[TREE]
    for key, original in sources.items():
        leaf = relative[key]
        header = replace_unique(header, wide(original), wide(leaf), HEADER)
        xml = xml_attr(xml, b'swFile', key, b'swPath', original, leaf)
    for key, changed in (('2', world), ('8', mover)):
        old = models[key].attrib['swBoundingBox']
        xml = xml_attr(xml, b'swModel', key, b'swBoundingBox', old, ' '.join(f'{value:.17g}' for value in changed))
    expected_mover = dict(refs['25'].attrib)
    if pose_update is not None:
        from .native_complex_angle_records import rewrite_angle_mates

        title = models['2'].attrib['swName']
        result[MATES] = rewrite_angle_mates(result[MATES], title, old_angle, angle_degrees)
        new_transform = ' '.join(f'{value:.17g}' for value in pose)
        new_stamp = str(pose_update[-1] + 1)
        for name, value in (('swTransform', new_transform), ('swTransformStamp', new_stamp)):
            xml = xml_attr(xml, b'swReference', '25', name.encode('ascii'), expected_mover[name], value,
                           identity_name=b'swID')
            expected_mover[name] = value
    result[HEADER], result[TREE] = header, xml
    after_files, after_models, after_refs = bindings(xml)
    require(all(after_files[key].attrib['swPath'] == relative[key] for key in sources)
            and after_refs['24'].attrib == refs['24'].attrib and after_refs['25'].attrib == expected_mover
            and equal(numeric(after_models['2'].attrib['swBoundingBox'], 6), world)
            and equal(numeric(after_models['8'].attrib['swBoundingBox'], 6), mover),
            'Relative references or edited bounding metadata failed readback')
    require(near(validate_angle(after_refs, result[MATES])[1], angle_degrees),
            'The saved moving placement and driving angle disagree')
    return result


@lru_cache(maxsize=1)
def codecs():
    runtime = Path(__file__).resolve().with_name('native_trial')
    archive = run_path(str(runtime / 'standalone-feature-writer.py'))
    build = run_path(str(runtime / 'cylinder_core/source-less-native-structure/native-container.py'))['build']
    return archive, build


def write_assembly(source, target, published, fixed_source, moving_source, angle_degrees,
                   fixed_box_m, mover_box_m, assembly_box_m, *, archive_tools=None):
    """Write the assembly member of a portable same-leaf three-file bundle."""
    archive, build = codecs() if archive_tools is None else archive_tools
    original = archive['read_archive'](Path(source))
    streams = {name: row.expanded for name, row in original.streams.items()}
    result = rewrite_expanded(streams, Path(published), Path(fixed_source).name, Path(moving_source).name,
                              angle_degrees, fixed_box_m, mover_box_m, assembly_box_m)
    payload = build(result)
    readback = archive['parse_archive'](payload)
    require({name: row.expanded for name, row in readback.streams.items()} == result,
            'Native assembly archive failed exact readback')
    with Path(target).open('xb') as pending:
        pending.write(payload)
