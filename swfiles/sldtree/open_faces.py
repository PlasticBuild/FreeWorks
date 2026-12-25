"""The faces a Shell leaves open, by the names the file gives them.

A Shell's record holds one reference for each picked face, in front of its size D1.  A reference is the name of the face
and then those of its neighbours, in the layout of end_face.py.  A name's number is that of the face within the
extrusion which made it: an end face has 1 where Direction 1 ends and 0 at the other end, a side has the number of the
sketch segment it stands on.
"""
from __future__ import annotations

from .end_face import _name, _name_at, names_like
from .operations import _owner_intervals, _shared_sketch_owners
from .selections import _MARKER

_FACE = b"\x00\x03\x00\x00"        # 8 bytes before a marker: the reference is to a face (2: an edge)
_SIZE = b"\xff\xfe\xff\x02D\x001\x00"


def _picked(payload: bytes, start: int, end: int) -> list[int]:
    """The markers of the picked faces.  The last reference of the record belongs to the size, not to the Shell."""
    found, at = [], payload.find(_MARKER, start, end)
    while at >= 0:
        found.append(at)
        at = payload.find(_MARKER, at + 1, end)
    size = payload.find(_SIZE, start, end)
    found = [at for at in found if at < size] if size >= 0 else found[:-1]
    return found if all(payload[at - 8:at - 4] == _FACE for at in found) else []


def sketch_of(items: dict, maker: dict) -> dict:
    """The sketch that this extrusion or revolve stands on, {} when there is none with segments."""
    sketch = next((items[parent]["sketch"] for parent in maker.get("parents", ())
                   if parent in items and (items[parent].get("sketch") or {}).get("segments")), None)
    if sketch is None and not maker.get("parents"):
        # no start record, so no sketch is named: it stands on the one before it (rebuild_api.profile does the same)
        before = list(items.values())[:list(items).index(maker["name"])]
        sketch = next((item["sketch"] for item in reversed(before) if (item.get("sketch") or {}).get("segments")), None)
    return sketch or {}


def _made_by(items: dict, maker: dict | None, name: tuple) -> dict | None:
    """The extrusion that made the face with this name, and the segments of its sketch with the number of the face."""
    if maker is None or maker.get("kind") != "extrude":
        return None
    sketch = sketch_of(items, maker)
    return {"feature": maker["name"],
            "segments": [segment["index"] for segment in sketch.get("segments", ())
                         if name[2] in (segment.get("native_id"), *segment.get("native_twins", ()))]}


def _made_by_rib(items: dict, maker: dict | None, name: tuple, listed: list) -> dict | None:
    """The rib that made the face with this name: one of its two walls ("wall", numbers 1 and 2) or the side along a
    segment of its sketch, which have another class of names. Not told apart when the sketch has no number over 2."""
    if maker is None or maker.get("kind") != "rib":
        return None
    numbers = {}
    for other in listed:
        if other[:2] == name[:2]:
            numbers.setdefault(other[3], set()).add(other[2])
    if len(numbers) != 2 or sorted(max(found) > 2 for found in numbers.values()) != [False, True]:
        return None
    sketch = sketch_of(items, maker)
    segments = [segment["index"] for segment in sketch.get("segments", ()) if name[2] == segment.get("native_id")]
    if max(numbers[name[3]]) <= 2:
        return {"feature": maker["name"], "segments": [], "wall": True} if name[2] in (1, 2) else None
    return {"feature": maker["name"], "segments": segments} if len(segments) == 1 else None


def annotate_drafted_faces(tree: dict, names: list) -> None:
    """Completes the names of the drafted faces of a Draft that has no points (native_draft.py) the way "open_faces" are;
    a Draft with a face of another feature than an extrusion (or a rib, for a parting line) is not read."""
    objects = {name.object_id: name.value for name in names if name.object_id is not None}
    items = {item["name"]: item for item in tree["features"]}
    for item in tree["features"]:
        rows = (item.get("native_draft") or {}).get("named", ())
        listed = [face["name"] for row in rows for face in (row, *row["near"])]
        for row in rows:
            for face in (row, *row["near"]):
                maker = items.get(objects.get(face["name"][0]))
                face.update(_made_by(items, maker, face["name"])
                            or "across" in row and _made_by_rib(items, maker, face["name"], listed) or {})
            row["near"] = [face for face in row["near"] if "feature" in face]
            if "feature" not in row or "feature" not in row.get("across", row):
                del item["native_draft"]
                break


def annotate_open_faces(tree: dict, payload: bytes, names: list, scalars: list) -> None:
    """Give a Shell "open_faces": [{"feature": the extrusion that made the face, "name", "names": see end_face.py,
    "segments": the segments of its sketch with this number}, ...], when every picked face reads through, and "shell_id",
    the number that the walls it made carry."""
    shells = {item["name"]: item for item in tree["features"] if item.get("kind") == "shell"}
    if not shells or not payload:
        return
    objects = {name.object_id: name.value for name in names if name.object_id is not None}
    items = {item["name"]: item for item in tree["features"]}
    owners = _shared_sketch_owners(payload, _owner_intervals(payload, names, {s.name_offset for s in scalars}))
    for owner, end in owners:
        shell = shells.pop(owner.value, None)
        if shell is None:
            continue
        faces = []
        for marker in _picked(payload, owner.offset, end):
            prefix = payload[marker + 22:marker + 26]
            chain = _name_at(payload, marker + 18, prefix)
            name = _name(chain[-1]) if chain else None
            made_by = _made_by(items, items.get(objects.get(name[0])), name) if chain else None
            if made_by is None:
                break
            faces.append({**made_by, "name": name, "names": names_like(payload, prefix, name)})
        else:
            if faces:
                shell["open_faces"], shell["shell_id"] = faces, owner.object_id
