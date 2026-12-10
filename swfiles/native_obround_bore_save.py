# SPDX-License-Identifier: LGPL-2.1-or-later
"""Standalone rewrite for the measured 2024 three-driver obround Pad."""
from hashlib import sha256
from math import dist, isclose, isfinite
from pathlib import Path
from struct import pack_into, unpack_from
from xml.etree.ElementTree import fromstring, tostring

from .native_archive_cache import omit_display
from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_mirror_labels import document_stamp, model_leaf
from .native_corner_pocket_append import _index
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_grid_labels import MODEL_HEADER
from .native_file_title_metadata import STREAM as FILE_INFORMATION, rewrite_file_identity
from .part_save_version import format_from_streams
from .sldtree import read_tree
from .sldtree.archive import read_classes
from .native_obround_bore_geometry import rewrite_partition
from .native_obround_bore_records import rewrite_history
from .native_obround_config import reframe_title
from .native_obround_pmi_identity import localize_obround_pmi
from .native_obround_hole_position import (
    inside_straight_sides, inspect_history, resize_positioned_leader, rewrite_history as move_bore,
)
from .native_obround_hole_position_geometry import rewrite_partition as move_bore_face
from .native_grid_restored_rows import restored_display_rows
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_ujoint_bundle import _model_state


MARKER = 'FreeWorksNativeObroundDiameter'
STATE = MARKER + 'State'


def live_bore(sketch, dimension_name):
    drivers = [(i, c) for i, c in enumerate(sketch.Constraints) if c.Name == dimension_name]
    require(len(drivers) == 1, 'The sketch needs its original named diameter')
    index, constraint = drivers[0]
    slot = constraint.First
    require(constraint.Type == 'Diameter' and sketch.getDriving(index) and
            0 <= slot < sketch.GeometryCount and sketch.Geometry[slot].TypeId == 'Part::GeomCircle'
            and not sketch.getConstruction(slot), 'The obround diameter must drive its original circle')
    diameter = sketch.getDatum(index).Value
    center = sketch.Geometry[slot].Center
    center_mm = (center.x, center.y)
    inside_straight_sides(tuple(v/1000 for v in center_mm), diameter/1000)
    require(0 < diameter < 10 and isclose(2 * sketch.Geometry[slot].Radius, diameter, rel_tol=0, abs_tol=1e-8),
            'The hole must fit inside the obround')
    return index, slot, diameter, center_mm


def bore_properties(root, dimension_name, index, slot, *, legacy_center=None, legacy_radius=None):
    geometries = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry")
    constraints = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain")
    circle = geometries[slot].find('Circle')
    row = constraints[index]
    require(circle is not None and row.get('Name') == dimension_name and row.get('First') == str(slot)
            and row.get('Type') == '18' and row.get('IsDriving') == '1',
            'The saved sketch diameter reference changed')
    circle.set('Radius', 'editable' if legacy_radius is None else format(legacy_radius,'.16f'))
    for field, axis in (('CenterX', 0), ('CenterY', 1)):
        circle.set(field, 'editable' if legacy_center is None else format(legacy_center[axis], '.16f'))
    row.set('Value', 'editable' if legacy_radius is None else format(2*legacy_radius,'.16f'))


def fingerprint(doc, body, dimension_name, *, legacy_depth=None, legacy_center=None, appended=()):
    pad = appended[-1].BaseFeature if appended else body.Tip
    require(pad is not None and pad.TypeId == 'PartDesign::Pad', 'Expected an obround Pad')
    sketch = pad.Profile[0]
    stack = [obj for obj in body.Group if obj.TypeId != 'PartDesign::Plane']
    require(sketch.TypeId == 'Sketcher::SketchObject' and stack == [sketch, pad, *appended],
            'Expected one obround sketch followed by its Pad')
    index, slot, diameter, center_mm = live_bore(sketch, dimension_name)
    def sketch_properties(root):
        bore_properties(root,dimension_name,index,slot,legacy_center=legacy_center)

    allow = {body.Name: {'Shape'}, sketch.Name: {'Shape'}, pad.Name: {'Shape', 'AddSubShape'}}
    # The regenerated plane display face changes on FCStd restore. Its placement,
    # attachment, dimensions and owner are independently serialized and checked.
    allow.update({o.Name: {'Shape'} for o in body.Group if o.TypeId == 'PartDesign::Plane'})
    normal = {o.Name: _origin_axis for o in body.Origin.OriginFeatures if o.TypeId == 'App::Line'}
    normal.update({body.Name: _body_touched, sketch.Name: sketch_properties})
    if legacy_depth is None:
        allow[pad.Name].add('Length')
    else:
        # Older development FCStd files fingerprinted the original unedited Pad length.
        def original_length(root):
            length = root.find(".//Property[@name='Length']/Float")
            require(length is not None, 'The original Pad length is missing')
            length.set('value', format(legacy_depth, '.16f'))
        normal[pad.Name] = original_length
    if appended:
        from .native_obround_pocket_profile import project_body, project_pad
        previous_pad = normal.get(pad.Name)
        def before_pocket(root):
            _body_touched(root)
            project_body(root, pad, appended)
        def former_tip(root):
            project_pad(root)
            if previous_pad:
                previous_pad(root)
        normal[body.Name] = before_pocket
        normal[pad.Name] = former_tip
    omit = (*_default_tree_rows(doc, body), *restored_display_rows(doc, body), *(o.Name for o in appended))
    state = _model_state(doc, editable_properties=allow, omitted_objects=omit, property_normalizers=normal,
                         stable_body_link=True, stable_planar_attacher=True)
    prefix = 'P3:' if legacy_center is None else ('P2:' if legacy_depth is None else '')
    return prefix + state, diameter, center_mm


def definition(tree, *, expected_span_mm=None):
    require(not tree.get('errors'), 'The original feature tree contains unresolved records')
    model = [f for f in tree['features'] if f.get('kind') != 'plane']
    require(len(model) == 2 and not any(f.get('suppressed') for f in model), 'Expected one sketch and Pad')
    feature, pad = model
    depth = pad.get('depth', 0)
    require(pad.get('kind') == 'extrude' and pad.get('end') == 'blind' and isfinite(depth) and depth > 0
            and pad.get('operation') == 'join' and pad.get('start') in (None, 0)
            and not any(pad.get(k) for k in ('reverse', 'both_directions', 'draft', 'second_end', 'thin'))
            and pad.get('parents') == [feature['name']], 'Expected a forward blind Pad from the obround sketch')
    dimension = pad.get('dimensions', ())
    require(len(dimension) == 1 and dimension[0]['name'] == 'D1@' + pad['name']
            and isclose(dimension[0]['system_value'] * 1000, depth, rel_tol=0, abs_tol=1e-9),
            'The Pad length differs from its native driving dimension')
    profile = feature.get('sketch', {})
    drivers = profile.get('native_obround_drivers', ())
    require(len(drivers) == 3 and len(profile.get('native_shared_endpoints', ())) == 4,
            'Expected the three native sketch dimensions and four shared endpoints')
    by_kind = {kind:(name, slot, value) for name, kind, slot, value in drivers}
    require(by_kind.keys() == {'Diameter', 'Distance', 'Radius'}, 'The stock sketch has different driving dimensions')
    if expected_span_mm is None:
        require(by_kind['Distance'][2] == 20 and by_kind['Radius'][2] == 5,
                'The original 20 mm span or the 5 mm outer radius changed')
    else:
        for kind,value in (('Distance',expected_span_mm),('Radius',5.)):
            name,_,actual = by_kind[kind]
            owned = [d for d in profile['dimensions'] if d['name'] == name+'@'+feature['name'] and d.get('driving')]
            require(len(owned) == 1 and isclose(owned[0]['system_value']*1000,value,abs_tol=1e-10,rel_tol=0)
                    and isclose(actual,value,abs_tol=1e-8,rel_tol=0),
                    'The stored sketch driver disagrees with its selected original rail or cap')
    hole_name, slot, mm = by_kind['Diameter']
    circle = profile['segments'][slot]
    require(circle['full_circle'] and len(circle['center']) == 3 and circle['center'][2] == 0,
            'Expected a complete bore circle in the sketch plane')
    inside_straight_sides(tuple(v/1000 for v in circle['center'][:2]), mm/1000)
    captures = [dim for dim in profile['dimensions'] if dim['name'] == hole_name+'@'+feature['name']]
    require(len(captures) == 1 and captures[0].get('driving') and isclose(mm, 1000*captures[0]['system_value'], abs_tol=1e-8, rel_tol=0),
            'The native driving diameter does not identify the inner circle')
    return feature['name'], pad['name'], hole_name, captures[0]['system_value'], dimension[0]['system_value']


def diameter_keywords(data, config, sketch, name, before, after):
    start = data.index(b'<?xml ')
    require(start in (0, 1), 'Unexpected index framing')
    xml = fromstring(data[start:])
    owners = [s for s in xml.findall('Sketch') if s.get('Name') == sketch]
    require(len(owners) == 1 and owners[0].get('id') == '26', 'The index belongs to a different sketch')
    dims = [d for d in owners[0].findall('Dimension') if d.get('Name') == name]
    require(len(dims) == 1 and dims[0].text.startswith('<MOD-DIAM>'), 'Expected one named diameter caption')
    unit, places = _length_format(config, read_classes(config))
    require((unit, places) == (.0254, 2), 'The diameter display uses an unverified unit or precision')
    display = lambda value: format(value/unit, '.2f').rstrip('0').rstrip('.')
    require(dims[0].text == '<MOD-DIAM>'+display(before), 'The indexed and native diameter values disagree')
    dims[0].text = '<MOD-DIAM>'+display(after)
    return data[:data.index(b'?>', start)+2]+b'\r\n'+tostring(xml, encoding='utf-8')+b'\r\n'


def edit_geometry(streams, sketch, pad, hole, before, old_depth, after, depth, center_mm):
    """Change the owned sketch, Pad, solid, dimension annotations and rollback coordinates."""
    require(isfinite(depth) and depth > 0, 'Choose a positive blind Pad depth')
    source_center = inspect_history(streams[HISTORY], sketch, pad, hole, before).center
    center = source_center if center_mm is None else tuple(v/1000 for v in center_mm)
    inside_straight_sides(center, after)
    if dist(source_center, center) < 1e-12:
        center = source_center
    radius_changed = not isclose(before, after, rel_tol=0, abs_tol=1e-15)
    depth_changed = not isclose(old_depth, depth, rel_tol=0, abs_tol=1e-15)
    if not radius_changed:
        after = before
    if not depth_changed:
        depth = old_depth
    history = streams[HISTORY]
    # When enlarging the hole, move the smaller circle first. When shrinking,
    # its smaller radius fits the new position before translation.
    if center != source_center and after >= before:
        history = move_bore(history, sketch, pad, hole, before, source_center, center)
    if radius_changed:
        history = rewrite_history(history, sketch, pad, hole, before, after)
        history = resize_positioned_leader(history, sketch, pad, hole, before, after)
    if center != source_center and after < before:
        history = move_bore(history, sketch, pad, hole, after, source_center, center)
    streams[HISTORY] = history
    partition = streams[PARTITION]
    canonical = (.01, 0.)
    if radius_changed or depth_changed:
        # The native cap and rollback checks use the original centered frame.
        if source_center != canonical:
            partition = move_bore_face(partition, source_center, canonical, before, old_depth)
        partition = rewrite_partition(partition, before, after, depth=old_depth)
        if depth_changed:
            from .native_obround_pad_geometry import rewrite_partition as resize_pad
            partition = resize_pad(partition, old_depth, depth)
        if center != canonical:
            partition = move_bore_face(partition, canonical, center, after, depth)
    else:
        partition = move_bore_face(partition, source_center, center, before, old_depth)
    streams[PARTITION] = partition
    pmi = bytearray(streams[PMI])
    at = caption_offset(pmi, (hole+'@'+sketch).encode(), b'<MOD-DIAM><DIM>', b'Diameter',
                        object_id=12, reference_owner=b'<objID=12>')
    require(unpack_from('>d', pmi, at)[0] == before, 'The semantic annotation differs from the driving dimension')
    pack_into('>d', pmi, at, after)
    streams[PMI] = bytes(pmi)
    streams[KEYWORDS] = diameter_keywords(streams[KEYWORDS], streams[CONFIG], sketch, hole, before, after)
    if depth_changed:
        from .native_obround_pad_annotations import rewrite_annotations
        from .native_obround_pad_history import rewrite_depth
        streams[HISTORY] = rewrite_depth(streams[HISTORY], sketch, pad, old_depth, depth)
        streams.update(rewrite_annotations(streams, pad, old_depth, depth, local_pmi=True))
    return after, depth, center, radius_changed or depth_changed or center != source_center


def _rewrite(source, target, dia, depth_mm, raw, *, center_mm=None):
    tree = read_tree(str(source))
    sketch, pad, hole, before, old_depth = definition(tree)
    codec = codecs()[0]
    archive = codec['parse_archive'](raw)
    base = {name:stream.expanded for name, stream in archive.streams.items()}
    require({k for k in base if k.startswith('Contents/Config-') and k.endswith(('-Partition', '-ResolvedFeatures'))}
            == {PARTITION, HISTORY}, 'Expected just one native obround configuration')
    require(format_from_streams(base) == 17000 and base['Header2'] == base[MODEL_HEADER],
            'The measured obround requires a SOLIDWORKS 2024 single-configuration part')
    streams = model_leaf(base, target.name)
    original_name, streams[CONFIG] = reframe_title(base[CONFIG], streams[CONFIG])
    streams[PMI] = localize_obround_pmi(base[PMI], original_name)
    if FILE_INFORMATION in base:
        streams[FILE_INFORMATION] = rewrite_file_identity(base[FILE_INFORMATION], target.name)
    after, depth, center, changed_geometry = edit_geometry(
        streams, sketch, pad, hole, before, old_depth, dia/1000, depth_mm/1000, center_mm)
    index = 'swXmlContents/Features'
    streams[index] = _index(base[index], target.name, document_stamp(base), document_stamp(streams))
    changes = {name:data for name, data in streams.items() if data != base[name]}
    result = codec['rewrite_archive'](archive, changes, relocate=True)
    result = omit_display(codec, codec['parse_archive'](result))
    if changed_geometry:
        from .native_obround_thumbnails import omit_stale_thumbnails
        result = omit_stale_thumbnails(codec, codec['parse_archive'](result))
    with target.open('xb') as handle:
        handle.write(result)
    final_tree = read_tree(str(target))
    final = definition(final_tree)
    require(final[:3] == (sketch, pad, hole) and final[3] == after
            and isclose(final[4], depth, abs_tol=1e-15, rel_tol=0),
            'The returned native tree lost its hole diameter or Pad depth')
    saved_sketch = next(f['sketch'] for f in final_tree['features'] if f.get('sketch'))
    saved_circle, = [g for g in saved_sketch['segments'] if g.get('full_circle')]
    require(dist(saved_circle['center'][:2], [v*1000 for v in center]) < 1e-7,
            'The returned native sketch lost its bore position')
    require(source.read_bytes() == raw, 'The original file changed while writing the obround')


def remember(doc, body, path, tree):
    try:
        sketch, _, name, _, _ = definition(tree)
        if body.Tip.Profile[0].Label != sketch:
            return
        state, _, _ = fingerprint(doc, body, name)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(Path(path).read_bytes()).hexdigest(), STATE: state}


def write(doc, body, source, target, same_solid):
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], 'The native source changed since the obround was opened')
    _, _, name, _, source_depth = definition(read_tree(str(source)))
    state, diameter, center = fingerprint(doc, body, name)
    stored = doc.Meta.get(STATE, '')
    comparison = state
    if not stored.startswith('P3:'):
        # Earlier stamps required the original bore center at (10, 0) mm.
        old_length = None if stored.startswith('P2:') else 1000 * source_depth
        comparison = fingerprint(doc, body, name, legacy_depth=old_length, legacy_center=(10., 0.))[0]
    require(comparison == stored, 'Saving this obround supports changing its hole position, diameter and Pad depth. '
            'Save other sketch, Pad or property edits as FCStd.')
    _rewrite(source, target, diameter, body.Tip.Length.Value, raw, center_mm=center)
    require(same_solid(body, target), 'The written obround geometry differs from the FreeCAD model')
    return {MARKER: sha256(target.read_bytes()).hexdigest(), STATE: state}

