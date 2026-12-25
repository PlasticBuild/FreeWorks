# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read a SOLIDWORKS assembly without SOLIDWORKS.

``read(path)`` returns the same result shape the SOLIDWORKS-backed "asm-tree"
job returns, so the FreeCAD side (asmrt.Opener) builds the assembly the same
way: {"top", "assemblies": {normcased path: tree}, "errors", "native": {...}}.
"""

import os

from . import bcinfo, components, container, matesides, mateslist
from . import records as R
from .. import review053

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
            if len([e for e in row["entities"] if e.get("ref") or e.get("datum")]) < 2:
                for e in _assembly_datum_sides(ml, d.offset, d.end, arch, m.type):
                    if e.get("ref") and not any(x.get("datum") == e["datum"] and x.get("component") is None for x in row["entities"]):
                        row["entities"].append(e)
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
            row["solved"] = matesides.read(ml, d.offset, d.end)     # for making the joints: matesides.used()
            row["native"] = {"offset": d.offset, "value_offset": d.value_offset, "value2_offset": d.value2_offset,
                             "tolerance_offset": d.tolerance_offset, "align_offset": head["align_offset"]}
        else:
            notes.append("%s: its definition was not found in the mates list" % m.name)
        if m.cls in LIMIT_CLASSES:
            row["limit"] = True
        missing = [e for e in row["entities"] if e.get("ref") is None]
        if missing and not matesides.complete(row):
            notes.append("%s: %d of %d sides have no stored geometry" % (m.name, len(missing), len(row["entities"])))
        rows.append(row)
    return rows, notes


RESOLVED = "Contents/Config-0-ResolvedFeatures"
LWDATA = "Contents/Config-0-LWDATA"
# a mate side on the assembly's own datum: the side's record holds no component (41 zero bytes, then -1 where a
# component's id stands) and, after the float 20.0, the id of the assembly feature (hydraulic assembly: Position
# Base 1 -> Top Plane 4, Position Base 2 -> Origin 6, Position base 3 -> Axis1 21; motion_path_tutorial Parallel2/3
# -> PLANE1 80). The ids are the assembly's ResolvedFeatures ids.
_NO_COMP = b"\x00" * 41 + b"\xff\xff\xff\xff"
_ASM_DATUM_ROLE = {"Front Plane": ("XY_Plane", [0.0, 0.0, 1.0]), "Top Plane": ("XZ_Plane", [0.0, 1.0, 0.0]),
                   "Right Plane": ("YZ_Plane", [1.0, 0.0, 0.0])}
_ORIENT_ONLY = ("PARALLEL", "PERPENDICULAR", "ANGLE")


def _assembly_datums(arch):
    """{feature id: name} of the assembly's own features, and {name: unit normal} of its planes (LWDATA)."""
    import struct
    ids, normals = {}, {}
    rf = arch.get(RESOLVED)
    if rf:
        for o, s, e in R.strings(rf):
            if e + 12 <= len(rf) and rf[e + 7] == 0xC0:
                ids[struct.unpack_from("<I", rf, e + 8)[0]] = s
    lw = arch.get(LWDATA)
    if lw:
        for o, s, e in R.strings(lw):
            if s in ids.values() and e + 60 <= len(lw):
                n = [struct.unpack_from("<d", lw, e + k)[0] for k in (36, 44, 52)]
                if all(v == v for v in n) and abs(sum(v * v for v in n) - 1.0) < 1e-9:
                    normals.setdefault(s, n)
    return ids, normals


def _assembly_datum_sides(ml, lo, hi, arch, kind):
    """Entities for the sides of one mate that are on the assembly's own datums (see _NO_COMP)."""
    import struct
    out = []
    i = ml.find(_NO_COMP, lo, hi)
    if i < 0:
        return out
    cache = getattr(arch, "_fw_asm_datums", None)
    if cache is None:
        cache = _assembly_datums(arch)
        try:
            arch._fw_asm_datums = cache
        except Exception:
            pass
    ids, normals = cache
    while 0 <= i < hi:
        if ml[i - 3] == 0x80 and ml[i - 2:i] == b"\x02\x00":
            j = ml.find(b"\x00\x00\xa0\x41\x00\x00", i + 41, min(hi, i + 170))
            if j >= 0 and j + 10 <= hi:
                name = ids.get(struct.unpack_from("<I", ml, j + 6)[0])
                e = _datum_entity(name, normals.get(name), kind) if name else None
                if e is not None:
                    e["offset"] = i
                    out.append(e)
        i = ml.find(_NO_COMP, i + 1, hi)
    return out


# a side on the assembly's Origin is read too, but not made yet: with it, FreeCAD's solver moved parts in 8 of the 24
# hydraulic test files (only the Origin side of Position Base 2 is decoded; Position base 3's Axis1 is not)
ORIGIN_SIDES = False


def _datum_entity(name, normal, kind):
    base = {"component": None, "datum": name, "text": name, "radius": 0.0, "geometry_offset": None,
            "assembly_datum": True}
    if name == "Origin":
        if not ORIGIN_SIDES:
            return dict(base, ref=None, point=None, dir=None)
        return dict(base, assembly_plane="Origin", ref="Point", point=[0.0, 0.0, 0.0], dir=None)
    if name in _ASM_DATUM_ROLE:
        role, n = _ASM_DATUM_ROLE[name]
        return dict(base, assembly_plane=role, ref="Plane", point=[0.0, 0.0, 0.0], dir=n)
    # a plane of the assembly's own (PLANE1): FreeCAD's assembly has no such plane; for a mate that only turns
    # the part (Parallel, Perpendicular, Angle) the origin plane facing the same way stands in for it
    if normal is not None and kind in _ORIENT_ONLY:
        for datum, (role, n) in _ASM_DATUM_ROLE.items():
            if abs(abs(sum(a * b for a, b in zip(n, normal))) - 1.0) < 1e-9:
                return dict(base, assembly_plane=role, ref="Plane", point=[0.0, 0.0, 0.0], dir=list(normal),
                            stand_in=datum)
    return dict(base, ref=None, point=None, dir=None)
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


def _inside(comp):
    """Where the components of a flexible subassembly stand in it. Only the assembly that uses it knows: the subassembly's own file
    keeps the places it had when it was last open by itself."""
    return {c.name: {"matrix": components.to_matrix_mm(c.transform), "hidden": c.hidden or c.suppressed, "inside": _inside(c)}
            for c in comp.children if c.transform is not None}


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
        if c.flexible:
            row["inside"] = _inside(c)
        if review053.on("assemblies"):
            # Keep the stored path for diagnostics only when resolution failed.
            # The binary occurrence and XML reference must describe the same item.
            if local is None:
                row["_load_issue"] = "component file was not resolved"
            elif o is not None and not c.suppressed:
                if c.sw_id and str(o.obj_id) != c.sw_id:
                    row["_load_issue"] = "component ID disagrees with Config-0"
                elif c.config and o.config and c.config != o.config:
                    row["_load_issue"] = "configuration %r disagrees with Config-0 %r" % (c.config, o.config)
            if row["kind"] == "part" and c.config_id is not None:
                row["_config_id"] = c.config_id
            if row["kind"] == "asm":
                row["reference_stamp"] = components.reference_stamp(arch.get("Header2"), c.file)
        if local is None:
            notes.append("%s: its file %s was not found next to the assembly" % (c.name, components._basename(c.file)))
        out.append(row)
    return out, notes


def _patterns(arch, rows, occ):
    from . import patterns
    try:
        return patterns.read(arch, rows, occ)
    except Exception as exc:
        return [], ["Component patterns not read (%s); their copies are components of their own" % exc]


def read_one(path):
    arch = container.read(path)
    components.as_zero(arch)
    xml = arch.get(components.TREE)
    if xml is None:
        raise ValueError("no component tree found in the assembly")
    version, _top, comps = components.tree(xml, os.path.basename(path))
    cfg = arch.get(components.CONFIG)
    occ = components.occurrences(cfg) if cfg is not None else {}
    rows, notes = _components(arch, path, version, comps, occ)
    mates, mnotes = _mate_rows(arch, version)
    feats, fnotes = _features(path, arch)
    pats, pnotes = _patterns(arch, rows, occ)
    return {"file": os.path.abspath(path), "version": version, "components": rows, "mates": mates,
            "mate_folders": [], "comp_folders": [], "patterns": pats, "features": feats,
            "notes": notes + mnotes + fnotes + pnotes,
            **({"model_stamp": components.model_stamp(arch.get("ModelStamps"))} if review053.on("assemblies") else {})}, comps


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
            if (c["kind"] == "asm" and not c.get("_load_issue")
                    and c["file"] and os.path.isfile(c["file"])):
                todo.append(c["file"])
    return res
