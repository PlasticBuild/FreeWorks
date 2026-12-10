# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and update the measured Sketch2 radius metadata of the seven-operation part."""

from dataclasses import dataclass, replace
from functools import lru_cache
from math import cos, isclose, radians, sin
from pathlib import Path
import re
from runpy import run_path
from struct import pack_into, unpack_from

from .native_archive_cache import DISPLAY, omit_display
from .native_counterbore_pmi import INSTANCE, MAP_HEAD, MAP_TAIL, VALUE, short_string
from .native_patterned_cut_layout import DEFAULT_LAYOUT
from .native_patterned_cut_radius_geometry import rewrite as rewrite_geometry
from .sldtree.archive import read_names, read_scalars
from .sldtree.keywords import _parse_xml, read_history


CFG = "Contents/Config-0"
RF = CFG + "-ResolvedFeatures"
HEADER = CFG + "-ModelHeader"
PARTITION = CFG + "-Partition"
CNFG = "Contents/CnfgObjs"
KEYWORDS = "swXmlContents/KeyWords"
NS = "{http://www.solidworks.com/sw2003/schema}"
PMI = "Contents/PMISemanticDataDB"
OVERRIDES_EMPTY = bytes(4) + b"\xff\xfe\xff\x00" * 2
TIMELINE = ((26, 'Sketch1'), (32, 'Boss-Extrude1'), (33, 'Sketch2'), (40, 'Cut-Extrude1'),
            (47, 'LPattern1'), (48, 'Mirror1'), (50, 'Fillet1'))
KEYWORD = re.compile(rb'(<Sketch id="33" Name="Sketch2" Dissectable="true"><Dimension Name="D1">)'
                     rb'(R[0-9.]+)(</Dimension></Sketch>)')
RADIAL_OFFSETS = (0, 930, 1188)


def need(condition, message):
    if not condition:
        raise ValueError(message)


def near(a, b):
    return isclose(a, b, rel_tol=0., abs_tol=2.e-13)


@dataclass(frozen=True)
class Radius:
    value_m: float
    driving: bool
    offset: int
    pmi: int


def pmi_offset(payload):
    owner = b'\xa7cadText' + short_string(b'D1@Sketch2')
    need(len(payload) == 12288 and payload.startswith(b"unqlite\xdb|'\x12") and payload.count(owner) == 1,
         'Expected one measured Sketch2 radial PMI record')
    styles = MAP_HEAD + short_string(b'Radial') + MAP_TAIL + b'\x02' + VALUE
    start = payload.index(owner) + len(owner)
    offset = start + len(styles)
    reference = b'\xa7dimText' + short_string(b'R<DIM>') + b'\xa7dimType\x00\xa8iDString'
    need(payload.startswith(styles, start) and payload.startswith(reference, offset+8), 'Unexpected radial PMI format')
    at = offset + 8 + len(reference)
    code = payload[at]
    if code == 0xd9:
        count = payload[at+1]
        at += 2
    else:
        need(0xa0 <= code < 0xc0, 'Unexpected radial PMI owner encoding')
        count = code - 0xa0
        at += 1
    ref = payload[at:at+count]
    local = b'<objID=11>'
    qualified = local + b'<config Name=Default,ID=0><component Name='
    need((ref == local or (ref.startswith(qualified) and ref.endswith(b'>')))
         and payload.startswith(INSTANCE, at+count), 'Unexpected radial PMI owner')
    return offset


def inspect(data, layout=DEFAULT_LAYOUT, *, instances=2):
    need('_MO_VERSION_17000/History' in data and data.get(HEADER) == data.get('Header2')
         and data.get(CNFG) == OVERRIDES_EMPTY and CFG in data,
         'Expected the measured one-configuration native part')
    config = _parse_xml(data['swXmlContents/Features'])
    rows = config.findall(f'{NS}swConfigurationList/{NS}swConfiguration')
    need(config.tag == NS + 'swSolidWorks' and config.get('swVersion') == '17000' and len(rows) == 1,
         'Unexpected native part configuration index')
    row, = rows
    need({key: row.get(key) for key in ('swName', 'swID', 'swMostRecentConfiguration', 'swConfigurationNeedsUpdate',
                                       'swDefeatureConfiguration')} == {
           'swName': 'Default', 'swID': '0', 'swMostRecentConfiguration': 'YES', 'swConfigurationNeedsUpdate': 'NO',
           'swDefeatureConfiguration': 'NO'}, 'Unexpected native model/active configuration state')
    errors = []
    history = read_history(data, errors)
    ids, labels = zip(*TIMELINE, strict=True)
    feature_keys = [(node['source_id'], node['name']) for node in history
                    if node['source_id'] in ids or node['name'] in labels]
    need(not errors and sorted(feature_keys) == list(TIMELINE), 'The seven-operation index changed')

    value, driving, at = inspect_driver(data, layout, instances=instances)
    pmi = pmi_offset(data[PMI])
    need(near(unpack_from('>d', data[PMI], pmi)[0], value), 'The native PMI and driving Sketch radius disagree')
    return Radius(value, driving, at, pmi)


def inspect_driver(data, layout, *, instances=2):
    rf = data[RF]
    names = read_names(rf)
    owners = {ident: [name.offset for name in names if (name.object_id, name.value) == (ident, label)]
              for ident, label in TIMELINE}
    need(all(len(items) == 1 for items in owners.values()), 'Feature or Sketch resolver ownership is ambiguous')
    need(list(owners.values()) == sorted(owners.values()), 'The seven native feature owners changed order')
    sketch, cut = (owners[ident][0] for ident in (33, 40))
    offsets = {name.offset: name.value for name in names if sketch < name.offset < cut}
    candidates = [scalar for scalar in read_scalars(rf, names)
                  if scalar.name_offset in offsets and offsets[scalar.name_offset] == 'D1']
    need(len(candidates) == 1, 'Expected one named compact Sketch2 radius')
    scalar, = candidates
    at = scalar.offset
    driving = scalar.radial_driving
    need(driving is not None and scalar.object_id == 51 and
         (at-sketch, cut-sketch) in ((694, 2905), (679, 2875)),
         'Unmeasured Sketch2 radius mode or feature scope')
    seam, copies = driver_slots(rf, at)
    value = scalar.value
    layout.check_radius(value, instances=instances)
    need(all(near(unpack_from('<d', rf, at+n)[0], value) for n in copies),
         'The driving Sketch radius and dependent radial values disagree')
    x, y = unpack_from('<2d', rf, at + seam)
    need(near(x, layout.x + value * cos(radians(17))) and near(y, layout.y + value * sin(radians(17))),
         'The Sketch2 rim point disagrees with the measured circle')
    values = KEYWORD.findall(data[KEYWORDS])
    need(len(values) == 1 and values[0][1] == imperial_text(value), 'The indexed Sketch2 radius disagrees')
    return value, driving, at


def driver_slots(rf, offset):
    if rf.startswith(b'\xd8\x80\0\0\0\0\xda\x80', offset - 40):
        return -278, (0, 915, 1173)
    return -293, RADIAL_OFFSETS


def imperial_text(radius_m):
    return f'R{radius_m/.0254:.2f}'.encode('ascii')


def replacements(streams, old, new, layout):
    """Change the driving radius at the current center before any translation."""
    need(old.driving, 'The native Sketch2 radius is a driven reference')
    if new == old.value_m:
        return {}
    rf = bytearray(streams[RF])
    angle = radians(17)
    seam, copies = driver_slots(rf, old.offset)
    pack_into('<2d', rf, old.offset + seam, layout.x + new * cos(angle), layout.y + new * sin(angle))
    for relative in copies:
        pack_into('<d', rf, old.offset+relative, new)
    pmi = bytearray(streams[PMI])
    pack_into('>d', pmi, old.pmi, new)
    text = KEYWORD.sub(lambda hit: hit[1] + imperial_text(new) + hit[3], streams[KEYWORDS], count=1)
    result = {RF: bytes(rf), PMI: bytes(pmi), KEYWORDS: text}
    return {name: data for name, data in result.items() if data != streams[name]}

@lru_cache(maxsize=1)
def archive_codec():
    return run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))


def support_replacements(streams, source, target):
    from .native_patterned_cut_depth_records import depth_replacements, inspect_depth
    from .native_patterned_cut_outer_records import inspect_outer, outer_replacements

    edits = {}
    if source.outer != target.outer:
        circle = inspect_outer(streams)
        need(near(circle.value_m, source.outer), 'The original Sketch1 radius disagrees with the boss')
        edits.update(outer_replacements(streams, circle, target.outer))
    if source.depth != target.depth:
        depth = inspect_depth(streams | edits, target.outer)
        need(near(depth.value_m, source.depth), 'The original Pad depth disagrees with the boss')
        edits.update(depth_replacements(streams | edits, depth, target.depth, target.outer, target.fillet))
    return edits


def rewrite(payload, radius_mm, layout=DEFAULT_LAYOUT, *, instances=2):
    """Edit the original circle, sketch driver, boss, pattern and fillet."""
    from .native_patterned_cut_center_records import center_replacements, inspect_center
    from .native_patterned_cut_count_records import count_replacements, inspect_count
    from .native_patterned_cut_depth_bounds import bounds_replacements
    from .native_patterned_cut_depth_records import inspect_depth
    from .native_patterned_cut_fillet_records import fillet_replacements, inspect_fillet
    from .native_patterned_cut_owner import MANAGER, legacy_owner_replacement
    from .native_patterned_cut_outer_records import inspect_outer
    from .native_patterned_cut_pitch_records import inspect_pitch, pitch_replacements

    codec = archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: item.expanded for name, item in archive.streams.items()}
    old_count = inspect_count(streams)
    center = inspect_center(streams)
    old_pitch = inspect_pitch(streams, center.x_m)
    old_fillet = inspect_fillet(streams)
    new_x = center.x_m if near(layout.x, center.x_m) else layout.x
    new_y = center.y_m if near(layout.y, center.y_m) else layout.y
    new_outer = old_fillet.outer_m if near(layout.outer, old_fillet.outer_m) else layout.outer
    new_depth = old_fillet.depth_m if near(layout.depth, old_fillet.depth_m) else layout.depth
    new_pitch = old_pitch.value_m if near(layout.pitch, old_pitch.value_m) else layout.pitch
    new_fillet = old_fillet.value_m if near(layout.fillet, old_fillet.value_m) else layout.fillet
    source_layout = replace(layout, x=center.x_m, y=center.y_m, outer=old_fillet.outer_m, depth=old_fillet.depth_m,
                            pitch=old_pitch.value_m, fillet=old_fillet.value_m)
    target_layout = replace(layout, x=new_x, y=new_y, outer=new_outer, depth=new_depth, pitch=new_pitch,
                            fillet=new_fillet)
    old = inspect(streams, source_layout, instances=old_count.count)
    requested_radius = radius_mm / 1000
    new_radius = old.value_m if near(requested_radius, old.value_m) else requested_radius
    target_layout.check_radius(new_radius, instances=instances)
    edits = replacements(streams, old, new_radius, source_layout)
    manager = legacy_owner_replacement(streams.get(MANAGER, b""), streams[HEADER])
    if manager is not None:
        edits[MANAGER] = manager
    edits.update(pitch_replacements(streams | edits, old_pitch, new_pitch, center.x_m))
    new_center = replace(center, x_m=new_x, y_m=new_y)
    if center != new_center:
        edits.update(center_replacements(streams | edits, center, new_x, new_y))
    # Enlarge support before changing the fillet, then apply any reductions.
    enlarged = replace(source_layout, outer=max(source_layout.outer, new_outer),
                       depth=max(source_layout.depth, new_depth))
    edits.update(support_replacements(streams | edits, source_layout, enlarged))
    fillet = inspect_fillet(streams | edits, enlarged.outer, enlarged.depth)
    edits.update(fillet_replacements(streams | edits, fillet, new_fillet, enlarged.outer, enlarged.depth))
    edits.update(support_replacements(streams | edits, enlarged, target_layout))
    edits.update(bounds_replacements(streams, source_layout.outer, source_layout.depth, new_depth,
                                     outer_after=new_outer))
    if instances != old_count.count:
        updated = streams | edits
        edits.update(count_replacements(updated, inspect_count(updated), instances))
    partition = rewrite_geometry(streams[PARTITION], old.value_m, new_radius, source_layout,
                                 pitch=new_pitch, fillet=new_fillet, depth=new_depth, outer=new_outer,
                                 center=(new_x, new_y), source_instances=old_count.count, instances=instances)
    if not edits:
        return payload
    edits[PARTITION] = partition
    written = codec["rewrite_archive"](archive, edits, relocate=True)
    result = omit_display(codec, parse(written))
    reopened = {name: item.expanded for name, item in parse(result).streams.items()}
    expected = {name: data for name, data in (streams | edits).items() if name != DISPLAY}
    radial = inspect(reopened, target_layout, instances=instances)
    need(reopened == expected and radial.driving and radial.value_m == new_radius and
         inspect_count(reopened).count == instances and
         inspect_pitch(reopened, new_x).value_m == new_pitch and inspect_center(reopened) == new_center and
         inspect_fillet(reopened, new_outer, new_depth).value_m == new_fillet and
         (new_depth == source_layout.depth or inspect_depth(reopened, new_outer).value_m == new_depth) and
         (new_outer == source_layout.outer or inspect_outer(reopened).value_m == new_outer),
         "The rewritten sketch, boss, pattern and fillet did not reopen")
    return result
