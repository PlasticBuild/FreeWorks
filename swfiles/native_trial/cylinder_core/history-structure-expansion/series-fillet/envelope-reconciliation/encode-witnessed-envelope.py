"""Typed non-history envelope corrections for the newly witnessed combined part."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
CONTROL = HERE.parent / "native-control-0716"
TRIAL = HERE.parent / "patterned-reference"
BASE = run_path(str(TRIAL / "compose-series-fillet-envelope.py"))
ARCHIVE, MANAGER, HEADER, SERIES = BASE["BASE"]["API"], BASE["MANAGER"], BASE["HEADER"], BASE["SERIES"]
DECL, WIDE = MANAGER["class_tag"], MANAGER["wide"]
CONFIG = "Contents/Config-0"
CMGR = "Contents/CMgr"
MODEL_HEADER = "Contents/Config-0-ModelHeader"
ROW_START = (101, 102, 103, 104)
ROWS = ((101, 1, 32, 32), (102, 1, 40, 40), (103, 1, 47, 47))
MARKER_ANCHOR = pack("<4I", 0xaaaaaaaa, 0xbbbbbbbb, 0, 1)
DISPLAY_ANCHOR = pack("<4sI2H4s", WIDE(""), 0xffffffff, 0x0180, 0x8040, WIDE(""))


@dataclass(frozen=True)
class SaveState:
    body_match: int
    next_marker: int
    env_revision: int
    env_filetime: tuple[int, int]
    producer: int
    revision: int
    stamps: tuple[tuple[int, int, int], ...]
    header_mark: int
    owner_snapshot: int
    tail_snapshot: int
    created: int | None
    modified: int | None


def _one(payload, marker, start=0, end=None):
    limit = len(payload) if end is None else end
    first = payload.find(marker, start, limit)
    if first < 0 or payload.find(marker, first + 1, limit) >= 0:
        raise ValueError("Missing or ambiguous envelope record")
    return first


def _atom_start(payload):
    marker = DECL("moAtom_c")
    at = _one(payload, marker)
    if unpack_from("<I", payload, at - 4)[0] != 4:
        raise ValueError("Expected the measured four-body rollback roster")
    return at + len(marker)


def _config_offsets(payload):
    marker = _one(payload, MARKER_ANCHOR) + 94
    environment = _one(payload, DECL("moEnvFolder_c"))
    return marker, environment + 1377, environment + 1462


def _manager_pieces(payload):
    members = _one(payload, DECL("moLinkedAtomIdNode_c")) - 8
    owner = _one(payload, DECL("moExtObject_c"), members)
    log = _one(payload, DECL("suObList"), owner) + len(DECL("suObList"))
    mode, count = unpack_from("<HI", payload, log)
    if mode != 0 or count not in (4, 5) or len(payload) - (log + 6 + 12 * count) != 82:
        raise ValueError("Expected the measured create/rebuild stamp list")
    return members, owner, log, count


def _header_clock(payload):
    owner = _one(payload, DECL("moExtObject_c"))
    default = _one(payload, WIDE("Default"), owner)
    return owner, default


def collect(configuration, manager, header):
    atoms = _atom_start(configuration)
    copied_matches = [unpack_from("<3I", configuration, atoms + i * 88 + 70) for i in range(4)]
    match = copied_matches[0][0]
    if copied_matches != [(match, 1, match)] * 4:
        raise ValueError("Atom body matches disagree")
    marker, env, envtime = _config_offsets(configuration)
    members, _owner, log, count = _manager_pieces(manager)
    display = _one(manager, DISPLAY_ANCHOR, 0, members) + len(DISPLAY_ANCHOR)
    producer, revision = unpack_from("<2I", manager, display)
    stamps = tuple(unpack_from("<3I", manager, log + 6 + i * 12) for i in range(count))
    owner, default = _header_clock(header)
    if unpack_from("<I", header, owner - 4)[0] != revision:
        raise ValueError("ModelHeader and CMgr save revisions disagree")
    mirror = _one(header, WIDE("Mirror1"), 0, owner) + len(WIDE("Mirror1"))
    created, modified = None, None
    if producer == 50:
        log_count = unpack_from("<H", header, mirror + 2)[0]
        if log_count not in (1, 2):
            raise ValueError("Expected one creation and optionally one modification")
        created = unpack_from("<I", header, mirror + 12)[0]
        modified = unpack_from("<I", header, mirror + 42)[0] if log_count == 2 else None
    return SaveState(match, unpack_from("<I", configuration, marker)[0], unpack_from("<I", configuration, env)[0],
                     unpack_from("<2I", configuration, envtime), producer, revision, stamps,
                     unpack_from("<I", header, default + 34)[0], unpack_from("<I", header, default - 16)[0],
                     unpack_from("<I", header, default + 72)[0], created, modified)


def apply_configuration(payload, state):
    first = _atom_start(payload)
    by_body = {}
    for index in range(4):
        at = first + 88 * index
        row = bytearray(payload[at:at + 86])
        body, rolled_back, producer, previous = unpack_from("<4I", row, 34)
        expected = next((item for item in ROWS if item[0] == body), None)
        if body == 104:
            if (rolled_back, previous) != (0, 48) or producer not in (48, 50):
                raise ValueError("Unsupported active mirror body producer chain")
            pack_into("<I", row, 42, state.producer)
        elif (body, rolled_back, producer, previous) != expected:
            raise ValueError("Unsupported predecessor atom")
        match, one, match2 = unpack_from("<3I", row, 70)
        if one != 1 or match != match2 or body in by_body:
            raise ValueError("Invalid or repeated atom record")
        pack_into("<3I", row, 70, state.body_match, 1, state.body_match)
        by_body[body] = row

    result = bytearray(payload)
    for index, body in enumerate(ROW_START):
        at = first + 88 * index
        result[at:at + 86] = by_body[body]
    marker, env, envtime = _config_offsets(payload)
    pack_into("<I", result, marker, state.next_marker)
    pack_into("<I", result, env, state.env_revision)
    pack_into("<2I", result, envtime, *state.env_filetime)
    return bytes(result)


def apply_manager(payload, state):
    first, owner, log, count = _manager_pieces(payload)
    display = _one(payload, DISPLAY_ANCHOR, 0, first) + len(DISPLAY_ANCHOR)
    operations = ((101, (32,)), (102, (40,)), (103, (47,)),
                  (104, (48, 50) if state.producer == 50 else (48,)))
    members = bytearray(BASE["MEMBERS"]["members"](operations, ROW_START))
    # This field stays 1 even when the last body has two producer records.
    pack_into("<I", members, len(members) - 4, 1)
    head = bytearray(payload[:first])
    pack_into("<2I", head, display, state.producer, state.revision)
    if tuple(feature for feature, *_stamp in state.stamps) != ((40, 47, 48, 32, 50) if state.producer == 50
                                                            else (40, 47, 48, 32)):
        raise ValueError("The body manager stamp order differs from the witnessed lane")
    stamps = pack("<HI", 0, len(state.stamps)) + b"".join(pack("<3I", *row) for row in state.stamps)
    return bytes(head) + members + payload[owner:log] + stamps + payload[log + 6 + count * 12:]


def header(cut, filename, state, *, author="FreeWorks"):
    source = HEADER["cylinder_header"](filename, author, cut.outer_radius, cut.depth)
    standard = tuple(replace(item, stamps=tuple(replace(stamp, time=BASE["EPOCH_DOCUMENT"]) for stamp in item.stamps))
                     if item.object_id >= 17 else item for item in source.log[:-2])
    fillet = None if state.created is None else BASE["BINDINGS"]["Producer"](50, state.created)
    log = standard + BASE["complete_history"](cut, fillet)
    if state.modified is not None:
        modified = HEADER["Stamp"](HEADER["Event"].MODIFIED, state.modified)
        log = (*log[:-1], replace(log[-1], stamps=(*log[-1].stamps, modified)))
    result = bytearray(HEADER["encode"](replace(source, log=log, next_object_id=log[-1].object_id + 1,
                                                 revision=state.revision, document_time=BASE["EPOCH_DOCUMENT"],
                                                 snapshot_time=state.owner_snapshot)))
    _owner, default = _header_clock(result)
    pack_into("<I", result, default + 34, state.header_mark)
    pack_into("<I", result, default + 72, state.tail_snapshot)
    return bytes(result)


def compose(title, cut, series, state):
    """Generate the three compact streams without opening a native document."""
    chronology = tuple(reversed(SERIES["configured_atoms"](series, cut)))
    if chronology != ((101, 32), (102, 40), (103, 47), (104, 48)):
        raise ValueError("The corrected envelope is scoped to the witnessed mirror stack")
    return {
        CONFIG: apply_configuration(SERIES["configuration"](series, cut, title), state),
        CMGR: apply_manager(BASE["BASE"]["model_manager"](title, chronology, document_time=BASE["EPOCH_DOCUMENT"]),
                            state),
        MODEL_HEADER: header(cut, f"{title}.SLDPRT", state),
    }


def verify(directory):
    paths = tuple(sorted(directory.glob("0[0-4]-*.SLDPRT")))
    if len(paths) != 5:
        raise ValueError("Expected the exact five native before, add, resave, edit, and resave controls")
    samples = []
    for path in paths:
        part = ARCHIVE["read_archive"](path)
        samples.append(tuple(part.streams[name].expanded for name in (CONFIG, CMGR, MODEL_HEADER)))
    cut = BASE["BASE"]["Cut"]()
    states = []
    for path, (config, manager, model_header) in zip(paths, samples, strict=True):
        state = collect(config, manager, model_header)
        states.append(state)
        assert apply_configuration(samples[0][0], state) == config
        assert apply_manager(samples[0][1], state) == manager
        typed_h = header(cut, path.name, state)
        marker, owner = DECL("suObList"), DECL("moExtObject_c")

        def object_history(stream):
            start = stream.index(marker)
            return stream[start:stream.index(owner, start)]

        expected, actual = object_history(model_header), object_history(typed_h)
        assert expected == actual, [(i, x, y) for i, (x, y) in enumerate(zip(expected, actual)) if x != y][:12]
        assert collect(config, manager, typed_h) == state
        print(f"{path.name}: exact Config-0, exact CMgr, exact ModelHeader object log and save fields", flush=True)

    assert tuple(state.body_match for state in states) == (936, 1809, 2761, 3713, 4681)
    print("All five native envelope states reproduced using the measured fields")
    return states[2]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--controls", type=Path, default=CONTROL)
    parser.add_argument("--emit", type=Path, help="Optional new directory for the three generated state-02 streams")
    args = parser.parse_args()
    state = verify(args.controls)
    if args.emit is not None:
        args.emit.mkdir()
        streams = compose("Combined-R2p35-Experimental", BASE["BASE"]["Cut"](), SERIES["Series"](True), state)
        for name, content in streams.items():
            with (args.emit / (name.rsplit("/", 1)[-1] + ".bin")).open("xb") as handle:
                handle.write(content)


if __name__ == "__main__":
    main()
