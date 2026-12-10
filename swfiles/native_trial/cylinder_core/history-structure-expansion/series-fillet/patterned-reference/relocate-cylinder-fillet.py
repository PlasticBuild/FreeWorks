"""Rebind the measured simple fillet's archive pointers after the mirror stack."""

import csv
from dataclasses import dataclass
from pathlib import Path
from struct import pack, unpack_from


TRACE_DIR = Path(__file__).with_name("archive-trace")


@dataclass(frozen=True)
class Object:
    at: int
    body: int
    tag: int
    alias: int
    index: int
    name: str


def trace(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return [Object(int(row["at"]), int(row["body"]), int(row["tag"], 16), int(row["class_index"]),
                       int(row["object_index"]), row["class"])
                for row in csv.DictReader(stream, delimiter="\t")]


def by_class(rows, name):
    matches = [item for item in rows if item.name == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one {name} record, observed {len(matches)}")
    return matches[0]


def roster(initial, rows):
    output = {}
    for index, name in (*initial, *((row.alias, row.name) for row in rows)):
        output.setdefault(name, set()).add(index)
    return output


def config(path):
    return [(int(index), name) for line in path.read_text(encoding="utf-8").splitlines()
            for index, name in (line.split("\t"),)]


def references(path):
    return [tuple(map(int, line.split("\t"))) for line in path.read_text(encoding="utf-8").splitlines()]


def relocate(fragment, trace_directory=TRACE_DIR, target_prefix="mirror"):
    """Join role-matched owner references and allocate new short CArchive indices."""
    simple = trace(trace_directory / "fillet.trace.tsv")
    mirror = trace(trace_directory / f"{target_prefix}.trace.tsv")
    if target_prefix != "mirror":
        prefix_end = by_class(mirror, "Fillet_c").at
        mirror = [row for row in mirror if row.at < prefix_end]
    call = by_class(simple, "Fillet_c")
    cutoff = call.at
    suffix = [item for item in simple if item.at >= cutoff]
    mirrored = by_class(mirror, "moMirrorPattern_c")
    if mirror[-1].at <= mirrored.at or mirror[-1].name != "moUnitComponent_c":
        raise ValueError("The measured mirror walk has not reached its Right Plane support")
    predefined = config(trace_directory / f"{target_prefix}.config.tsv")
    classes = roster(predefined, mirror)
    counter = max(item.index for item in mirror) + 1
    if not 0 < counter < 0x7fff:
        raise ValueError("Expected the measured short-index target archive")

    target = {}
    changes = []
    for row in suffix:
        left, right = row.at - cutoff, row.body - cutoff
        if unpack_from("<H", fragment, left)[0] != row.tag:
            raise ValueError(f"Unexpected original class tag for {row.name} at {left}")
        known = classes.get(row.name, set())
        if not known:
            if row.tag != 0xffff:
                raise ValueError(f"The first {row.name} needs its measured class declaration")
            tag = fragment[left:right]
            classes[row.name] = {counter}
            counter += 1
        else:
            if len(known) != 1:
                raise ValueError(f"Ambiguous class map for {row.name}")
            tag = pack("<H", 0x8000 | next(iter(known)))
        target[row.index] = counter
        counter += 1
        changes.append((left, right, tag))

    simple_owner = by_class(simple, "moExtObject_c")
    mirror_owner = by_class(mirror, "moExtObject_c")
    target[simple_owner.index] = mirror_owner.index
    refs = [(offset, index, size) for offset, index, size in references(
        trace_directory / "fillet.references.tsv") if offset >= cutoff]
    # Two ID representations also include the Fillet object's raw u16 at
    # the start of their class body. The archive reader does not visit it
    # as a pointer, but its identity is shared with the new feature record.
    for name in ("moSurfaceIdRep_c", "moFilletSurfIdRep_c"):
        origin = next(item for item in suffix if item.name == name)
        refs.append((origin.body, call.index, 2))
    for offset, index, size in refs:
        at = offset - cutoff
        if size != 2 or unpack_from("<H", fragment, at)[0] != index or index not in target:
            raise ValueError(f"Unresolved object index {index} at feature offset {at}")
        changes.append((at, at + 2, pack("<H", target[index])))

    output = []
    previous = 0
    for start, end, value in sorted(changes):
        if start < previous or end > len(fragment):
            raise ValueError("Overlapping archive fields in the relocation map")
        output.extend((fragment[previous:start], value))
        previous = end
    output.append(fragment[previous:])
    return b"".join(output), target, classes, counter
