# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read a SOLIDWORKS assembly without SOLIDWORKS.

``read(path)`` returns the same result shape the SOLIDWORKS-backed "asm-tree"
job returns, so the FreeCAD side (asmrt.Opener) builds the assembly the same
way: {"top", "assemblies": {normcased path: tree}, "errors", "native": {...}}.
"""

import os

from . import bcinfo, components, container, mateslist
from . import records as R

MATES = "Contents/Config-0-MatesList"
LIMIT_CLASSES = ("moMateLimitDistanceDim_c", "moMateLimitAngleDim_c")
_DATUMS = ("Front Plane", "Top Plane", "Right Plane", "Plane1", "Plane2", "Plane3")


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def _entities(d):
    """Mate entities from the occurrence strings and cached geometry of one mate.

    Each side starts at its occurrence string ("Comp-1@Asm"); a datum string
    of the same component right after it ("Front Plane@Comp-1@Asm") belongs to
    the same side. The side's geometry is the first cached shape after its
    string and before the next side's string.
    """
    occ = d.occurrences or []
    geo = sorted(d.geometry or [])
    starts = [o["offset"] for o in occ]

    def geometry_between(a, z):
        return [g for g in geo if a < g[0] < z]

    ents = []
    i = 0
    while i < len(occ):
        o = occ[i]
        ent = {"component": o["path"], "datum": o["datum"], "offset": o["offset"], "text": o["text"]}
        nxt = occ[i + 1] if i + 1 < len(occ) else None
        if (nxt is not None and nxt["datum"] and not o["datum"] and nxt["path"] == o["path"]
                and not geometry_between(o["offset"], nxt["offset"])):
            ent["datum"] = nxt["datum"]
            ent["text"] = nxt["text"]
            i += 1
        ents.append(ent)
        i += 1
    rows = []
    for k, e in enumerate(ents):
        a = e["offset"]
        later = [x["offset"] for x in ents[k + 1:]]
        z = later[0] if later else (d.end or 1 << 62)
        mine = geometry_between(a, z)
        # a straight edge cache, then a point, only when the side has nothing else
        mine = ([g for g in mine if g[1] not in ("Point", "Edge")] or [g for g in mine if g[1] == "Edge"]
                or mine)
        e = dict(e)
        if mine:
            off, ref, point, direction, radius = mine[0]
            ref = "Line" if ref == "Edge" else ref
            e.update({"ref": ref, "point": [x * 1000.0 for x in point], "dir": list(direction),
                      "radius": (radius or 0.0) * 1000.0, "geometry_offset": off})
        else:
            e.update({"ref": None, "point": None, "dir": None, "radius": 0.0, "geometry_offset": None})
        rows.append(e)
    # geometry before the first side string (datum of the assembly itself) is not a component side
    return rows


_ALIGN = {0: None, 1: "ALIGNED", 2: "ANTI_ALIGNED"}


def _header(b, name_off, name, version):
    """Error state, error message and alignment from the fixed block after a mate's name.

    name_end+40 holds u32 0x65, then a byte that says a message string follows
    (the rebuild message SOLIDWORKS shows on the mate). The alignment u16 is
    163 bytes after the name on files written by 2024 (159 on older ones),
    pushed back by the message when there is one, and is followed by u16 1.
    """
    ne = name_off + len(R.encode_string(name))
    out = {"error": b[ne] == 2, "message": None, "align": None, "align_offset": None}
    shift = 0
    if R.u32(b, ne + 40) == 0x65 and b[ne + 44] == 1:
        got = R.string_at(b, ne + 45)
        if got is None:
            return out
        out["message"], end = got
        shift = end - (ne + 45)
    k = ne + (163 if version >= 17000 else 159) + shift
    code, one = R.u16(b, k), R.u16(b, k + 2)
    if one == 1 and code in _ALIGN:
        out["align"], out["align_offset"] = _ALIGN[code], k
    return out


def _mate_rows(arch, version=17000):
    info = arch.get(bcinfo.STREAM)
    if info is None:
        return [], ["no mate roster in the file"]
    roster = bcinfo.mates(info)
    ml = arch.get(MATES)
    defs = mateslist.read(ml, [m.name for m in roster]) if ml is not None else [None] * len(roster)
    rows, notes = [], []
    for m, d in zip(roster, defs):
        row = {"name": m.name, "type": m.type, "class": m.cls, "native_id": m.native_id,
               "components": m.components, "align": None, "flipped": False, "suppressed": False,
               "entities": [], "data": {}}
        if d is not None and d.offset is not None:
            row["entities"] = _entities(d)
            if d.value is not None:
                row["value"] = d.value
            if d.value2 is not None:
                row["value2"] = d.value2        # Gear: the ratio is D1 : D2 (two diameters, metres)
                if m.type == "GEAR" and d.value is not None:
                    row["data"]["GearRatioNumerator"], row["data"]["GearRatioDenominator"] = d.value, d.value2
            if d.tolerance is not None:
                row["MaximumVariation"], row["MinimumVariation"] = d.tolerance
            head = _header(ml, d.offset, m.name, version)
            row["align"] = head["align"]
            if head["error"] or head["message"]:
                row["error"] = head["message"] or "the mate has a rebuild error"
            if d.path_blob is not None:
                row["path_blob"] = list(d.path_blob)       # (offset, packed length) in the MatesList stream
            row["native"] = {"offset": d.offset, "value_offset": d.value_offset, "value2_offset": d.value2_offset,
                             "tolerance_offset": d.tolerance_offset, "align_offset": head["align_offset"]}
        else:
            notes.append("%s: its definition was not found in the mates list" % m.name)
        if m.cls in LIMIT_CLASSES:
            row["limit"] = True
        missing = [e for e in row["entities"] if e.get("ref") is None]
        if missing:
            notes.append("%s: %d of %d sides have no stored geometry" % (m.name, len(missing), len(row["entities"])))
        rows.append(row)
    return rows, notes


RESOLVED = "Contents/Config-0-ResolvedFeatures"
# a blind cut's depth is D1 and four copies at these offsets from D1's value (SOLIDWORKS 2024 saves)
_DEPTH_COPIES = (397, 421, 559, 583)


def feature_depths(arch):
    """{feature name: (D1 offset, value, [copy offsets])} for the assembly's extrude cuts."""
    data = arch.get(RESOLVED)
    if data is None:
        return {}
    out = {}
    strings = list(R.strings(data))
    for i, (o, text, _e) in enumerate(strings):
        if not (text.startswith("Cut-Extrude") or text.startswith("Extrude")):
            continue
        for o2, t2, _e2 in strings[i + 1:i + 40]:
            if t2 == "D1":
                got = R.scalar_after_name(data, o2)
                if got:
                    off, value = got
                    copies = [off + k for k in _DEPTH_COPIES if R.f64(data, off + k) == value]
                    out[text] = (off, value, copies)
                break
            if t2.startswith("Cut-Extrude") or t2.startswith("Extrude") or t2.startswith("Sketch"):
                break
    return out


def _features(path, arch):
    """Assembly features for asmrt (extrude cuts with their sketch), via the part reader's
    sldtree when it is installed; the depth table works without it."""
    depths = feature_depths(arch)
    try:
        from ..sldtree import read_tree
    except Exception:
        return [], (["%s: assembly feature sketches need the part reader; not made" % n for n in depths]
                    if depths else [])
    try:
        t = read_tree(path) or {}
    except Exception as exc:
        return [], ["assembly features not read (%s)" % exc]
    feats = {f.get("name"): f for f in t.get("features", [])}
    out, notes = [], []
    for name in depths:
        f = feats.get(name)
        if f is None or f.get("kind") != "extrude":
            notes.append("%s: not read" % name)
            continue
        sk = next((feats.get(p) for p in f.get("parents", []) if feats.get(p, {}).get("sketch")), None)
        if sk is None:
            notes.append("%s: its sketch was not read" % name)
            continue
        out.append({"name": name, "type": f.get("type", "Cut"), "kind": "extrude",
                    "sketches": [dict(sk["sketch"], name=sk["name"])], "end": f.get("end"),
                    "depth": depths[name][1] * 1000.0, "reverse": bool(f.get("reverse")),
                    "scope": [], "auto_select": True, "suppressed": bool(f.get("suppressed"))})
    return out, notes


def _components(arch, path, version, comps, occ):
    out, notes = [], []
    for c in comps:
        o = occ.get(c.name)
        fixed = None
        # the fixed u16 (1 = fixed; SOLIDWORKS then also sets the u16 before it to 4) reads the same
        # on 2024 files (17000) and the older 15000 layout (the floating state there is 1, not 3)
        if o is not None and o.fixed in (0, 1) and version >= 15000:
            fixed = bool(o.fixed)
        if o is not None and c.transform is not None:
            t16 = o.transform16()
            if max(abs(a - b) for a, b in zip(t16, c.transform)) > 1e-9:
                notes.append("%s: the component tree and configuration placements differ; using the configuration's" % c.name)
                c.transform = t16
        local = components.resolve_file(c.file, path)
        row = {"name": c.name, "file": local or c.file, "stored_file": c.file,
               "kind": "asm" if c.doc_type == "ASSEMBLY" else "part",
               "matrix": components.to_matrix_mm(c.transform), "transform_si": c.transform,
               "fixed": fixed, "hidden": c.hidden, "suppressed": c.suppressed, "flexible": c.flexible,
               "instance": c.instance, "config": c.config, "sw_id": c.sw_id}
        if local is None:
            notes.append("%s: its file %s was not found next to the assembly" % (c.name, components._basename(c.file)))
        out.append(row)
    return out, notes


def read_one(path):
    arch = container.read(path)
    xml = arch.get(components.TREE)
    if xml is None:
        raise ValueError("no component tree found in the assembly")
    version, _top, comps = components.tree(xml, os.path.basename(path))
    cfg = arch.get(components.CONFIG)
    occ = components.occurrences(cfg) if cfg is not None else {}
    rows, notes = _components(arch, path, version, comps, occ)
    mates, mnotes = _mate_rows(arch, version)
    feats, fnotes = _features(path, arch)
    return {"file": os.path.abspath(path), "version": version, "components": rows, "mates": mates,
            "mate_folders": [], "comp_folders": [], "patterns": [], "features": feats,
            "notes": notes + mnotes + fnotes}, comps


def read(path):
    """The asm-tree result for path and every subassembly below it."""
    res = {"top": os.path.abspath(path), "assemblies": {}, "errors": []}
    todo = [os.path.abspath(path)]
    while todo:
        p = todo.pop()
        if _key(p) in res["assemblies"]:
            continue
        try:
            tree, _ = read_one(p)
        except Exception as exc:
            res["errors"].append("%s: %s" % (os.path.basename(p), exc))
            continue
        res["assemblies"][_key(p)] = tree
        res["errors"].extend("%s: %s" % (os.path.basename(p), n) for n in tree["notes"])
        for c in tree["components"]:
            if c["kind"] == "asm" and c["file"] and os.path.isfile(c["file"]):
                todo.append(c["file"])
    return res
