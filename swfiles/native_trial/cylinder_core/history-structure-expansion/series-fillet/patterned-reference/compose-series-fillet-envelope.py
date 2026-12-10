"""Compose the non-history records for the measured mirrored cylinder with a round."""

from dataclasses import replace
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree
from zlib import compress


HERE = Path(__file__).resolve().parent
STRUCTURE = HERE.parents[1]
BINDINGS = run_path(str(HERE / "encode-cylinder-fillet-binding.py"))
MEMBERS = run_path(str(HERE / "encode-manager-members.py"))
SERIES = MEMBERS["SERIES"]
BASE, CORE, HEADER = (SERIES[name] for name in ("BASE", "CORE", "HEADER"))
MANAGER = MEMBERS["MANAGER"]
NATIVE_ROUND = run_path(str(STRUCTURE / "outer-fillet/generate-rounded-cylinder.py"))

EPOCH_DOCUMENT = 0x6b0a7e28
EPOCH_BOSS = 0x6b0a7e2b
EPOCH_CUT = EPOCH_BOSS + 1
EPOCH_PATTERN = EPOCH_CUT + 1
EPOCH_MIRROR = EPOCH_PATTERN
EPOCH_ROUND = EPOCH_MIRROR + 1
MIRROR_REVISION = 244
MIRROR_CONFIG_MARK = 154
MIRROR_BODY_MATCH = 3948
MIRROR_STAMPS = ((40, 0x01dd7f07, 0x6bcdbd4d),
                 (47, 0x01dd7f07, 0x6bcdf81c),
                 (48, 0x01dd7f07, 0x6bce46d9),
                 (32, 0x01dd7f07, 0x6bcd4810))


def complete_history(cut, fillet=None):
    epoch = HEADER["Event"]
    stamp = HEADER["Stamp"]
    item = HEADER["ObjectLog"]
    rows = (
        (cut.first_sketch_id, "Sketch1", EPOCH_BOSS, True),
        (cut.boss_id, "Boss-Extrude1", EPOCH_BOSS, False),
        (cut.cut_sketch_id, "Sketch2", EPOCH_CUT, True),
        (cut.cut_id, "Cut-Extrude1", EPOCH_CUT, False),
        (47, "LPattern1", EPOCH_PATTERN, False),
        (48, "Mirror1", EPOCH_MIRROR, False),
    )
    if fillet is not None:
        rows += ((fillet.feature, "Fillet1", fillet.epoch, False),)
    return tuple(item(identifier, label, (stamp(epoch.CREATED, when),)
                      + ((stamp(epoch.MODIFIED, when),) if changed else ()))
                 for identifier, label, when, changed in rows)


def header(cut, path, author, fillet=None):
    source = HEADER["cylinder_header"](path, author, cut.outer_radius, cut.depth)
    standard = tuple(replace(item, stamps=tuple(replace(stamp, time=EPOCH_DOCUMENT) for stamp in item.stamps))
                     if item.object_id >= 17 else item for item in source.log[:-2])
    log = standard + complete_history(cut, fillet)
    snapshot = EPOCH_MIRROR + 1 if fillet is None else fillet.epoch + 1
    revision = MIRROR_REVISION + (fillet is not None)
    built = bytearray(HEADER["encode"](replace(
        source, log=log, next_object_id=log[-1].object_id + 1,
        document_time=EPOCH_DOCUMENT, snapshot_time=snapshot, revision=revision,
    )))
    state = built.index(MANAGER["wide"]("Default"), built.index(b"moExtObject_c"))
    mark = MIRROR_CONFIG_MARK if fillet is None else MIRROR_CONFIG_MARK + 12
    pack_into("<I", built, state + 34, mark)
    return bytes(built)


def configuration(title, cut, series, binding):
    if not series.mirror or binding.active_body != 104 or binding.previous_feature != 48:
        raise ValueError("The round requires the measured four-body rollback roster")
    initial = SERIES["configuration"](series, cut, title)
    return BINDINGS["advance_active_atom"](initial, binding)


def manager(title, cut, series, binding, fillet_stamp):
    order = SERIES["configured_atoms"](series, cut)
    chronology = tuple(reversed(order))
    baseline = BASE["model_manager"](title, chronology)
    data = bytearray(baseline)
    first_member = data.index(MANAGER["class_tag"]("moLinkedAtomIdNode_c")) - 8
    owner_start = data.index(MANAGER["class_tag"]("moExtObject_c"), first_member)
    old_state = pack("<4sI2H4s2I", MANAGER["wide"](""), 0xffffffff, 0x0180, 0x8040,
                     MANAGER["wide"](""), binding.previous_feature, 134)
    state = data.index(old_state, 0, first_member) + len(old_state) - 8
    pack_into("<2I", data, state, binding.fillet.feature, MIRROR_REVISION + 1)
    ops = tuple((body, (producer, binding.fillet.feature) if body == binding.active_body else (producer,))
                for body, producer in chronology)
    members = MEMBERS["members"](ops, tuple(body for body, _ in order))
    log_key = MANAGER["class_tag"]("suObList")
    log_start = data.index(log_key, owner_start) + len(log_key)
    pattern_count = len(chronology)
    if unpack_from("<HI", data, log_start) != (0, pattern_count):
        raise ValueError("The manager's existing history roster differs")
    stamps = (*MIRROR_STAMPS[:-1], (binding.fillet.feature, *fillet_stamp), MIRROR_STAMPS[-1])
    log = pack("<HI", 0, len(stamps)) + b"".join(pack("<3I", *stamp) for stamp in stamps)
    return bytes(data[:first_member]) + members + bytes(data[owner_start:log_start]) + log + bytes(
        data[log_start + 6 + pattern_count * 12:])


def geometry(cut, series, fillet_radius, schema):
    if not series.mirror or series.count < 2:
        raise ValueError("Expected a linear pattern and one reflection")
    centers = [cut.hole_x + index*series.pitch for index in range(series.count)]
    centers.append(-cut.hole_x)
    holes = [NATIVE_ROUND["HOLE"](center, cut.hole_y, cut.hole_radius)
             for center in centers]
    xt = NATIVE_ROUND["GRAPH"]["load_xt"](schema)
    _, raw = NATIVE_ROUND["generate_partition"](xt, cut.outer_radius, cut.depth, fillet_radius, holes)
    body = compress(raw, 9)
    return (pack("<I", len(body) + 32) + CORE["PARTITION_MARKER"]
            + pack("<II", len(raw), len(body)) + body + bytes(8))


def keywords(title, cut, series, binding, radius):
    root = ElementTree.fromstring(SERIES["keywords"](series, cut, title)[1:])
    feature = ElementTree.SubElement(root, "Feature", id=str(binding.fillet.feature), Name="Fillet1", Type="Fillet")
    ElementTree.SubElement(feature, "Dimension", Name="D1").text = f"R{radius / 25.4:.2f}"
    return SERIES["CARRIER"]["xml_stream"](root, b"\x86")


def check():
    witness = BASE["API"]["read_archive"](STRUCTURE.parent / "feature-oracle/07-mirror-resave.SLDPRT")
    native = witness.streams[HEADER["STREAM_NAME"]].expanded
    title = "Combined-Control"
    cut = BASE["Cut"]()
    series = SERIES["Series"](True)
    rebuilt = header(cut, title + ".SLDPRT", "FreeWorks")
    after_color = MANAGER["class_tag"]("suObList")
    owner_class = MANAGER["class_tag"]("moExtObject_c")
    assert native[native.index(after_color):native.index(owner_class)] == rebuilt[
        rebuilt.index(after_color):rebuilt.index(owner_class)]
    parsed = BINDINGS["Binding"](
        active_body=104, previous_feature=48,
        fillet=BINDINGS["Producer"](50, EPOCH_ROUND), radius_parameter=49, body_match=MIRROR_BODY_MATCH,
    )
    updated = configuration(title, cut, series, parsed)
    expected = ((104, 0, 50, 48), (103, 1, 47, 47), (102, 1, 40, 40), (101, 1, 32, 32))
    assert tuple(unpack_from("<4I", atom, 34) for atom in SERIES["atom_entries"](updated)) == expected
    stamp = (0x01dd7f07, 0x6bce6da8)
    control = manager(title, cut, series, parsed, stamp)
    marker = MANAGER["class_tag"]("moExtObject_c")
    scope = control.index(marker) + len(marker)
    log = control.index(after_color, scope) + len(after_color)
    assert unpack_from("<HI", control, log) == (0, 5)
    assert unpack_from("<3I", control, log + 42) == (50, *stamp)
    assert pack("<IHIHIH", 104, 1, 48, 1, 50, 1)[:-2] in MEMBERS["slice_members"](control)
    print("Native 17000 mirror ModelHeader object-log bytes matched exactly")
    print("Generated Config-0 retained four rollback entries and advanced body 104 from feature 48 to 50")
    print("Generated CMgr retained the mirror body graph and emitted the fifth operation stamp")


if __name__ == "__main__":
    check()
