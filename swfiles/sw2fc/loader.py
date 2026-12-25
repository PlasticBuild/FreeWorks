# SPDX-License-Identifier: LGPL-2.1-or-later

# Written by Denis Joseph Barrow <barrow_dj@yahoo.com> with the help of Claude Code.
# If you find this project useful, please support it with a 10 euro tip
# via PayPal to barrow_dj@yahoo.com.

""

import os
import struct

from . import container, partition, xt


class ConversionError(RuntimeError):
    pass


class NoBodyGeometry(ConversionError):
    """The native partitions decoded successfully and contained no faces."""


def _short(exc, limit=80):
    """Error text fit for a message box: decoder errors can quote raw bytes."""
    text = "".join(c if c.isprintable() and ord(c) < 128 else "?" for c in str(exc))
    return text if len(text) <= limit else text[:limit] + "..."


def load_transmit(path):
    ""
    with open(path, "rb") as source:
        data = source.read()
    ext = os.path.splitext(path)[1].lower()
    if ext in (".x_t", ".xmt_txt"):
        return xt.parse(data, binary=False), "x_t"
    if ext in (".x_b", ".xmt_bin"):
        return xt.parse(data, binary=True), "x_b"
    try:
        kind, streams = container.read_streams(data)
    except Exception as exc:
        raise ConversionError("not a readable SOLIDWORKS file: %s" % exc)
    cands = partition.candidates(streams)
    if not cands:
        if any(k.endswith("__Zip") for k in streams):
            raise ConversionError(
                "this file uses the pre-2011 SOLIDWORKS storage format, which is not supported; "
                "open and re-save it in a newer version")
        raise ConversionError("no Parasolid geometry found in the file")
    errors = []
    for name, idx, k, payload in cands:
        try:
            t = xt.parse(payload, binary=True)
        except xt.XTError as exc:
            if name == cands[0][0] and name.rsplit("/", 1)[-1].endswith("-Partition") \
                    and "Ghost" not in name:
                # never fall back to ghost / feature bodies when the main
                # geometry is unreadable: that silently drops most of the part
                raise ConversionError("could not decode the part geometry (%s)" % _short(exc))
            errors.append("%s: %s" % (name, _short(exc)))
            continue
        if t.of_type(14):
            return t, kind
    if errors:
        raise ConversionError("could not decode geometry: " + "; ".join(errors))
    raise NoBodyGeometry("the file contains no solid or surface geometry")


def separate_bodies(path):
    """The other stored bodies of a part whose main partition is empty.

    Imported bodies nothing was changed on are stored one section each (LocalBodies, or
    ResolvedFeatures for a linked STEP) while Config-N-Partition holds no face at all.
    load_transmit returns the first of them; this returns the rest, in file order, and
    the display box to check them against. A readable main partition always wins: ([], None)."""
    try:
        with open(path, "rb") as source:
            _kind, streams = container.read_streams(source.read())
        cands = partition.candidates(streams)
    except Exception:
        return [], None
    first = None
    rest = []
    for name, _idx, k, payload in cands:
        if first is not None and name != first:
            break                                   # only sections of the same stream belong together
        try:
            t = xt.parse(payload, binary=True)
        except xt.XTError:
            if first is None:
                return [], None
            continue
        if not t.of_type(14):
            continue
        if first is None:
            if k != "part":
                return [], None
            first = name
        elif k == "part":
            rest.append(t)
    return (rest, display_box(streams)) if rest else ([], None)


_VERTICES = struct.pack("<III", 12, 100, 2)         # bytes a vertex, float, two dimensions


def _display_faces(streams):
    """The vertices (x, y, z, x, y, z, ... in mm) of each face of the mesh SOLIDWORKS last displayed.

    Contents/DisplayLists holds each face as triangle strips: 4, 8, 2, k, then k strip lengths,
    then the vertex array 12, 100, 2, n with n = the sum of those lengths."""
    data = container.find_stream(streams, "Contents/DisplayLists")
    at = data.find(_VERTICES) if data else -1
    while at >= 0:
        n = struct.unpack_from("<I", data, at + 12)[0] if at + 16 <= len(data) else 0
        if 3 <= n and at + 16 + 12 * n <= len(data):
            head = data.rfind(b"\x04\0\0\0\x08\0\0\0\x02\0\0\0", max(0, at - 4 * n - 16), at)
            if head >= 0:
                k = struct.unpack_from("<I", data, head + 12)[0]
                if head + 16 + 4 * k == at and sum(struct.unpack_from("<%dI" % k, data, head + 16)) == n:
                    yield [v * 1000.0 for v in struct.unpack_from("<%df" % (3 * n), data, at + 16)]
        at = data.find(_VERTICES, at + 4)


def _faces_box(faces):
    if not faces:
        return None
    return (tuple(min(min(f[axis::3]) for f in faces) for axis in range(3))
            + tuple(max(max(f[axis::3]) for f in faces) for axis in range(3)))


def display_box(streams):
    """(xmin, ymin, zmin, xmax, ymax, zmax) in mm of the mesh SOLIDWORKS last displayed, or None."""
    return _faces_box(list(_display_faces(streams)))


def display_mesh(path):
    """(faces, box) of the mesh SOLIDWORKS last displayed for a file; ([], None) without one."""
    try:
        with open(path, "rb") as source:
            _kind, streams = container.read_streams(source.read())
        faces = list(_display_faces(streams))
        return faces, _faces_box(faces)
    except Exception:
        return [], None


def check(path):
    """Fast pre-flight check: can this file be converted? Returns a dict."""
    try:
        t, kind = load_transmit(path)
    except ConversionError as exc:
        return {"ok": False, "message": str(exc)}
    except Exception as exc:  # malformed input must never crash the caller
        return {"ok": False, "message": "unreadable file (%s)" % exc.__class__.__name__}
    faces = t.of_type(14)
    bodies = set()
    for f in faces:
        shell = t[f["shell"]]
        if shell is not None:
            bodies.add(shell["body"])
    return {"ok": True, "container": kind, "faces": len(faces), "bodies": max(1, len(bodies)),
            "message": "ok"}
