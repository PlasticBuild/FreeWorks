# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write supported edits into a copy of a SOLIDWORKS assembly.

Supported edits, on the layouts the reader understands:

* a mate's driving value (Distance / Angle D1, SI units);
* a limit mate's upper and lower deviation;
* a component's translation (its rotation must stay the same).

Everything else in the file is kept byte for byte: unchanged streams keep
their packed bytes, and inside changed streams only the fields named below
are rewritten. A move rewrites the component's transform in Config-0 and in
COMPINSTANCETREE, the cached copies of that transform in the mates list, and
the cached mate geometry on that component. Display caches (tessellation,
display lists, preview) are left as they are; SOLIDWORKS rebuilds them.

Any edit the writer cannot place exactly raises WriteError and nothing is
written.
"""

import math
import os
import re
import struct
import tempfile

from . import archive, bcinfo, cmgrstate, components, container, mateslist, reader
from . import records as R

TOL = 1e-12
IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)

# Turning a component the file stores without a rotation (flag 0) means inserting 9 f64 after the flag in
# Config-0, the roster and each MatesList copy. SOLIDWORKS opened such files with the turn and every mate
# (sw-mates-08, crank sub), so it is on: FW_SLDASM_INSERT_ROTATION=0 turns it off, =cfg writes Config-0 only.
INSERT_ROTATION = os.environ.get("FW_SLDASM_INSERT_ROTATION", "1")
if INSERT_ROTATION == "0":
    INSERT_ROTATION = ""
_ONE = struct.pack("<d", 1.0)
_ASM_BODY_LEN = 18      # Config-0: u32 length of the moAssembly_c body, right after its class name


def _flag0_blocks(buf, t, start, end, bc=False):
    """Offsets of the flag byte of each transform block "00, 3 f64 t, f64 1.0" in buf[start:end].

    MatesList copies follow "01 00 00 00" or "00 01 00" (checked against every rotated component: the same
    rule finds exactly its stored rotations); the roster's follows its part path and "00 00 00 00"."""
    tb = struct.pack("<3d", *t) + _ONE
    out = []
    p = buf.find(b"\x00" + tb, max(start, 6), end)
    while p >= 0:
        if bc:
            ok = buf[p - 4:p] == b"\x00\x00\x00\x00" and buf[p - 6:p - 4] in (b"T\x00", b"t\x00", b"M\x00", b"m\x00")
        else:
            ok = buf[p - 4:p] == b"\x01\x00\x00\x00" or buf[p - 3:p] == b"\x00\x01\x00"
        if ok:
            out.append(p)
        p = buf.find(b"\x00" + tb, p + 1, end)
    return out


def _insert_rotations(buf, flags, r):
    """buf with each flag byte set to 1 and the 72 bytes of r inserted after it (offsets from the end first)."""
    for p in sorted(flags, reverse=True):
        if buf[p] != 0:
            raise WriteError("the stored transform at %d is not laid out as expected" % p)
        buf[p] = 1
        buf[p + 1:p + 1] = _pack9(r)
    return buf


def _pack9(r):
    return b"".join(struct.pack("<d", float(v)) for v in r)


def _mul_r(v, r):
    """Row vector v times the 3x3 row-major r (SOLIDWORKS' local-to-assembly convention)."""
    return tuple(v[0] * r[j] + v[1] * r[3 + j] + v[2] * r[6 + j] for j in range(3))


def _mul_rt(v, r):
    """Row vector v times the transpose of r (assembly back to local)."""
    return tuple(v[0] * r[3 * j] + v[1] * r[3 * j + 1] + v[2] * r[3 * j + 2] for j in range(3))


def _check_rotation(name, r):
    rows = [r[0:3], r[3:6], r[6:9]]
    for i in range(3):
        for j in range(3):
            dot = sum(a * b for a, b in zip(rows[i], rows[j]))
            if abs(dot - (1.0 if i == j else 0.0)) > 1e-9:
                raise WriteError("%s: the rotation is not a pure rotation" % name)
    det = (r[0] * (r[4] * r[8] - r[5] * r[7]) - r[1] * (r[3] * r[8] - r[5] * r[6]) + r[2] * (r[3] * r[7] - r[4] * r[6]))
    if abs(det - 1.0) > 1e-9:
        raise WriteError("%s: mirrored placements are not written" % name)


def _replace_all(buf, old, new, start=0, stop=None):
    stop = len(buf) if stop is None else stop
    n = 0
    i = buf.find(old, start, stop)
    while i >= 0:
        buf[i:i + len(old)] = new
        n += 1
        i = buf.find(old, i + len(old), stop)
    return n


def _rewrite_geometry(buf, at, ref, place, turn):
    vals = list(struct.unpack_from("<6d", buf, at))
    if ref == "Line":
        a, b = place(vals[0:3]), place(vals[3:6])
        out = a + b
    else:
        out = place(vals[0:3]) + turn(vals[3:6])
    buf[at:at + 48] = b"".join(struct.pack("<d", v) for v in out)


class WriteError(ValueError):
    pass


def _pack(v):
    return struct.pack("<d", float(v))


def _f64(buf, off):
    return struct.unpack_from("<d", buf, off)[0] if 0 <= off and off + 8 <= len(buf) else float("nan")


def _set_f64(buf, off, v):
    buf[off:off + 8] = _pack(v)


def _close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _fmt(v):
    # SOLIDWORKS writes shortest round-trip decimals in the XML ("0.115", "1", "0")
    if v == 0:
        return "0"
    text = repr(float(v))
    if text.endswith(".0"):
        text = text[:-2]
    return text


def _xml_transform(xml, sw_id, old16, new16):
    """Rewrite one swTransform attribute in the top model (matched by swID and the old values)."""
    text = xml.decode("utf-8")
    pat = re.compile(r'(<swReference\b[^>]*?\bswID="%s"[^>]*?\bswTransform=")([^"]*)(")' % re.escape(str(sw_id)))
    hits = []
    for m in pat.finditer(text):
        vals = components.parse_transform(m.group(2))
        if vals is not None and _close(vals, old16, 1e-9):
            hits.append(m)
    if not hits:
        raise WriteError("component transform with id %s was not found in the component tree" % sw_id)
    # the top model's references come last in the tree (subassembly models are listed first)
    m = hits[-1]
    new_text = " ".join(_fmt(v) for v in new16)
    text = text[:m.start(2)] + new_text + text[m.end(2):]
    return text.encode("utf-8")


def _replace_triples(buf, start, stop, old, new, done):
    """Rewrite each cached copy of a translation (3 f64 followed by scale 1.0) in buf[start:stop]."""
    needle = b"".join(_pack(v) for v in old) + _pack(1.0)
    n = 0
    i = buf.find(needle, start, stop)
    while i >= 0:
        if i not in done:
            buf[i:i + 24] = b"".join(_pack(v) for v in new)
            done.add(i)
            n += 1
        i = buf.find(needle, i + 32, stop)
    return n


_ALIGN_CODES = {"ALIGNED": 1, "ANTI_ALIGNED": 2}


GEAR_COPIES = (377, 401)    # a Gear's D1 and D2 are each held again 377 and 401 bytes on (MECH, rt08, rt16)


# Structural edits this writer can make: "remove_mates", "remove_components". A record removed from an object
# stream renumbers every later reference; archive.py does that for mates (SOLIDWORKS 2024 opened, rebuilt
# and reopened walker-deleted first, middle and last mates with 0 errors: sw-mates-04).
# OFF for 0.5.0 RC1: SOLIDWORKS listed no mates at all after FreeCAD deleted one from plunger, plunger_hook
# and crank sub (sw-mates-32/33), files the walker still accepted; only MECH was ever checked. A deleted mate
# is refused in plain words until the cause is fixed. FW_SLDASM_MATE_DELETE=1 turns it on.
STRUCTURE = frozenset({"remove_mates"}) if os.environ.get("FW_SLDASM_MATE_DELETE") == "1" else frozenset()
# A new mate is appended to MatesList as SOLIDWORKS does (sw-mates-03 re-add), built from the file's own records
# (addmate.py). sw-mates-19b: SOLIDWORKS 2024 opened and rebuilt the v4 new Coincident3 with 5 mates and no
# errors (with and without the ModelHeader counter moved). New features ship off: FW_SLDASM_MATE_ADD=1 turns
# it on for the checked mate kinds (fcbridge.ADD_CHECKED), FW_SLDASM_MATE_ADD=all for every kind addmate knows.
if os.environ.get("FW_SLDASM_MATE_ADD") in ("1", "all"):
    STRUCTURE = STRUCTURE | {"add_mates"}
# A part component hidden, shown, suppressed or resolved: written to Contents/CMgr (where SOLIDWORKS reads it,
# sw-mates-17/19b) and the XML tree (cmgrstate.py). New features ship off: FW_SLDASM_STATE_CMGR=1 turns it on.
if os.environ.get("FW_SLDASM_STATE_CMGR") == "1":
    STRUCTURE = STRUCTURE | {"states"}
# A subassembly component's state too: its record in the parent has the part's layout, and suppressing it takes
# its own resolved count off the parent's (cmgrstate.py). Not yet checked by SOLIDWORKS (sw-mates-22), so a
# switch of its own on top of the one above: FW_SLDASM_STATE_SUB=1.
if os.environ.get("FW_SLDASM_STATE_CMGR") == "1" and os.environ.get("FW_SLDASM_STATE_SUB") == "1":
    STRUCTURE = STRUCTURE | {"states_sub"}
# A top-level component renamed: its instance name in every stream SOLIDWORKS 2024 changed for its own rename
# (sw-mates-20, rename.py). New features ship off: FW_SLDASM_RENAME=1 turns it on.
if os.environ.get("FW_SLDASM_RENAME") == "1":
    STRUCTURE = STRUCTURE | {"rename_components"}
# A new instance of a part already in the assembly: Config-0, CMgr, the XML tree, ModelHeader, ResolvedFeatures
# and MatesList as SOLIDWORKS 2024 wrote its own add (sw-mates-01 addinst, addcomp.py); placed with moves.
# New features ship off: FW_SLDASM_ADD_COMPONENT=1 turns it on.
if os.environ.get("FW_SLDASM_ADD_COMPONENT") == "1":
    STRUCTURE = STRUCTURE | {"add_components"}


def edit(src, dst, **kw):
    """Write src with the edits to dst. Returns a report dict. The bytes are written to a temp file beside dst
    and read back there; dst is only replaced once they pass, so a failed check never leaves a file at dst."""
    tmp, report = stage(src, dst, **kw)
    publish(tmp, dst)
    return report


def publish(tmp, dst):
    """Move a file stage() wrote into place (atomic on one volume)."""
    try:
        os.replace(tmp, dst)
    except Exception:
        discard(tmp)
        raise


def discard(tmp):
    try:
        os.unlink(tmp)
    except OSError:
        pass


def stage(src, dst, mate_values=None, limits=None, moves=None, aligns=None, depths=None, gears=None,
          remove_mates=None, remove_components=None, add_mates=None, states=None, renames=None,
          add_components=None):
    """Build src with the edits into a temp file in dst's folder and verify it there; dst is not touched.
    Returns (temp path, report). The caller publish()es or discard()s the temp file.

    remove_mates / remove_components: names to take out of the file; refused while not in STRUCTURE.

    gears: {mate: (d1, d2)}, a Gear mate's two diameters in metres (its ratio is d1 : d2).
    aligns: {mate: "ALIGNED" | "ANTI_ALIGNED"}, a flipped mate (move the component it turned too).
    states: {component: {"hidden": bool, "suppressed": bool}} (either key), a part component hidden, shown,
    suppressed or resolved; refused while "states" is not in STRUCTURE.
    renames: {old component name: new} ("MkPin-2": "PinRenamed-2"), top-level components; every other edit
    names components by their old names (the rename is made last); refused while "rename_components" is not in
    STRUCTURE.
    add_components: {new instance name: existing instance of the same part} ("MkPin-3": "MkPin-2"), top-level;
    the new instance is written first, where its source is, so moves, mates and states can name it; refused while
    "add_components" is not in STRUCTURE.
    """
    add_components = dict(add_components or {})
    if components.CONFIG not in container.read(src).streams and any(
            (mate_values, limits, moves, aligns, depths, gears, remove_mates, remove_components, add_mates, states,
             renames, add_components)):
        raise WriteError("this assembly has no configuration number 0 in its file, and changes to such a file are not "
                         "written yet. Save it as a FreeCAD file instead")
    if add_components:
        if "add_components" not in STRUCTURE:
            raise WriteError("adding components (%s) is not written to SOLIDWORKS files yet"
                             % ", ".join(sorted(add_components)))
        from . import addcomp
        mid = _write_temp(dst, b"")
        try:
            try:
                done = addcomp.insert(src, mid, [(s, n) for n, s in add_components.items()])
            except (addcomp.AddError, archive.ArchiveError) as exc:
                raise WriteError("add component: %s" % exc)
            got = [c["name"] for c in reader.read_one(mid)[0]["components"]]
            lost = [n for n in add_components if n not in got]
            if lost:
                raise WriteError("verify: %s did not read back as components" % ", ".join(lost))
            tmp, report = stage(mid, dst, mate_values, limits, moves, aligns, depths, gears, remove_mates,
                                remove_components, add_mates, states, renames)
        finally:
            discard(mid)
        report["added_components"] = done
        return tmp, report
    renames = dict(renames or {})
    if renames and "rename_components" not in STRUCTURE:
        raise WriteError("renaming components (%s) is not written to SOLIDWORKS files yet" % ", ".join(sorted(renames)))
    if states and "states" not in STRUCTURE:
        raise WriteError("hiding or suppressing components (%s) is not written to SOLIDWORKS files yet"
                         % ", ".join(sorted(states)))
    if add_mates and "add_mates" not in STRUCTURE:
        raise WriteError("adding mates (%s) is not written to SOLIDWORKS files yet"
                         % ", ".join(sorted(a["name"] for a in add_mates)))
    for op, names in (("remove_mates", remove_mates), ("remove_components", remove_components)):
        if names and op not in STRUCTURE:
            raise WriteError("deleting %s (%s) is not written to SOLIDWORKS files yet"
                             % ("mates" if op == "remove_mates" else "components", ", ".join(sorted(names))))
    aligns = dict(aligns or {})
    depths = dict(depths or {})
    gears = dict(gears or {})
    mate_values = dict(mate_values or {})
    limits = dict(limits or {})
    moves = dict(moves or {})
    arch = container.read(src)
    tree, comps = reader.read_one(src)
    mates = {m["name"]: m for m in tree["mates"]}
    rows = {c["name"]: c for c in tree["components"]}
    report = {"mates": [], "limits": [], "moves": [], "aligns": [], "depths": [], "gears": [], "caches": 0}
    rf_name = reader.RESOLVED
    rf = bytearray(arch.get(rf_name) or b"")
    table = reader.feature_depths(arch) if depths else {}
    for name, v in depths.items():
        got = table.get(name)
        if got is None:
            raise WriteError("assembly feature %s has no depth that can be changed" % name)
        off, old, copies = got
        if len(copies) != len(reader._DEPTH_COPIES):
            raise WriteError("assembly feature %s: its depth copies are not where they were measured" % name)
        if not math.isfinite(v) or v <= 0:
            raise WriteError("assembly feature %s: %r is not a valid depth" % (name, v))
        for o in [off] + copies:
            _set_f64(rf, o, v)
        report["depths"].append((name, old, v))
    ml_name, cfg_name = reader.MATES, components.CONFIG
    ml = bytearray(arch.get(ml_name) or b"")
    cfg = bytearray(arch.get(cfg_name) or b"")
    xml = arch.get(components.TREE)

    for name, v in mate_values.items():
        m = mates.get(name)
        off = (m or {}).get("native", {}).get("value_offset")
        if m is None:
            raise WriteError("mate %s is not in the assembly" % name)
        if off is None:
            raise WriteError("mate %s has no driving value to change" % name)
        if not math.isfinite(v) or (m["type"] == "DISTANCE" and v < 0):
            raise WriteError("mate %s: %r is not a valid value" % (name, v))
        _set_f64(ml, off, v)
        report["mates"].append((name, m.get("value"), v))

    for name, pair in gears.items():
        m = mates.get(name)
        if m is None or m["type"] != "GEAR":
            raise WriteError("mate %s is not a Gear mate in the assembly" % name)
        nat = m.get("native") or {}
        offs = (nat.get("value_offset"), nat.get("value2_offset"))
        olds = (m.get("value"), m.get("value2"))
        if None in offs or None in olds:
            raise WriteError("Gear mate %s: its two diameters were not both found" % name)
        if len(pair) != 2 or not all(math.isfinite(v) and v > 0 for v in pair):
            raise WriteError("Gear mate %s: %r is not a valid ratio" % (name, pair))
        for off, old, v in zip(offs, olds, pair):
            copies = [off + k for k in GEAR_COPIES]
            if any(abs(_f64(ml, c) - old) > TOL for c in copies):
                raise WriteError("Gear mate %s: the copies of its diameter are not where they were measured" % name)
            for o in [off] + copies:
                _set_f64(ml, o, v)
        report["gears"].append((name, olds, tuple(pair)))

    for name, (hi, lo) in limits.items():
        m = mates.get(name)
        off = (m or {}).get("native", {}).get("tolerance_offset")
        if off is None:
            raise WriteError("mate %s has no limits to change" % name)
        _set_f64(ml, off, hi)
        _set_f64(ml, off + 8, lo)
        report["limits"].append((name, (m.get("MaximumVariation"), m.get("MinimumVariation")), (hi, lo)))

    for name, want in aligns.items():
        m = mates.get(name)
        off = (m or {}).get("native", {}).get("align_offset")
        if m is None or off is None or m.get("align") is None:
            raise WriteError("mate %s has no alignment that can be flipped" % name)
        if want not in _ALIGN_CODES:
            raise WriteError("mate %s: %r is not an alignment" % (name, want))
        if want != m["align"]:
            struct.pack_into("<H", ml, off, _ALIGN_CODES[want])
            report["aligns"].append((name, m["align"], want))

    occ = components.occurrences(bytes(cfg)) if cfg else {}
    bc = bytearray(arch.get(bcinfo.STREAM) or b"")
    pending = []        # (stream, flag offsets, rotation): rotations inserted after every move is written
    for name, target in moves.items():
        ml_flags = set()
        c = rows.get(name)
        o = occ.get(name)
        if c is None or o is None:
            raise WriteError("component %s is not a top-level component of this assembly" % name)
        if isinstance(target, dict):
            new_t = tuple(float(x) for x in target["t"])
            new_r = tuple(float(x) for x in target["r"]) if target.get("r") is not None else None
        else:
            new_t, new_r = tuple(float(x) for x in target), None
        old_t = tuple(o.translation)
        old_r = tuple(o.rotation) if o.rotation else IDENTITY
        if new_r is None:
            new_r = old_r
        _check_rotation(name, new_r)
        rotated = not _close(old_r, new_r, 1e-12)
        if _close(old_t, new_t, TOL) and not rotated:
            continue
        inserting = False
        if rotated and o.flag != 1:
            if _close(IDENTITY, new_r, 1e-7):        # numerical noise on an unrotated component
                new_r, rotated = old_r, False
                if _close(old_t, new_t, TOL):
                    continue
            elif INSERT_ROTATION in ("1", "cfg"):
                inserting = True
            else:
                raise WriteError("%s has no stored rotation in the file (it was never turned); turning it is not "
                                 "written yet" % name)
        twins = [n for n, other in occ.items() if n != name and n in rows and other.translation
                 and _close(tuple(other.translation), old_t, TOL)
                 and (not rotated or _close(tuple(other.rotation or IDENTITY), old_r, 1e-12))]
        # Config-0 record
        p = o.xf_offset + len(components.XF_MARK) + 1
        if inserting:
            body = struct.unpack_from("<I", cfg, _ASM_BODY_LEN)[0]
            if not (_ASM_BODY_LEN + 4 <= p < _ASM_BODY_LEN + 4 + body):
                raise WriteError("%s: its record is not inside the assembly record; turning it is not written" % name)
            pending.append(("cfg", [p - 1], new_r))
        elif rotated:
            cfg[p:p + 72] = _pack9(new_r)
            p += 72
        elif o.flag == 1:
            p += 72
        for k in range(3):
            _set_f64(cfg, p + 8 * k, new_t[k])
        # component tree
        old16 = o.transform16()
        new16 = list(old16)
        new16[0:3], new16[4:7], new16[8:11] = new_r[0:3], new_r[3:6], new_r[6:9]
        new16[12:15] = new_t
        xml = _xml_transform(xml, c["sw_id"], c["transform_si"] or old16, new16)
        # mate roster (SwDocContentMgrInfo) keeps a copy of the rotation of each mated component
        n = 0
        if rotated:
            if twins:
                raise WriteError("%s shares its orientation with %s; turning it is not written yet" % (name, twins[0]))
            if inserting:
                if INSERT_ROTATION == "1":
                    at = _flag0_blocks(bc, old_t, 0, len(bc), bc=True)
                    if len(at) != 1:
                        raise WriteError("%s: its roster transform was found %d times; turning it is not written"
                                         % (name, len(at)))
                    pending.append(("bc", at, new_r))
            else:
                n += _replace_all(bc, _pack9(old_r), _pack9(new_r))

        def place(point):
            local = _mul_rt(tuple(x - y for x, y in zip(point, old_t)), old_r)
            return tuple(v + w for v, w in zip(_mul_r(local, new_r), new_t))

        def turn(d):
            return _mul_r(_mul_rt(d, old_r), new_r)

        done = set()
        for m in tree["mates"]:
            mine = [e for e in m["entities"] if e.get("component") and e["component"].split("/")[0] == name]
            if not mine:
                continue
            if twins:
                raise WriteError("%s shares its position with %s; moving it is not written yet" % (name, twins[0]))
            nat = m.get("native") or {}
            span = (nat.get("offset"), _span_end(tree["mates"], m, len(ml)))
            for e in mine:
                if e.get("geometry_offset") is None:
                    continue
                for copy in _geometry_copies(ml, e["geometry_offset"], e["ref"]):
                    if copy in done:
                        continue
                    done.add(copy)
                    _rewrite_geometry(ml, copy, e["ref"], place, turn)
                    n += 1
            # each of this component's sides runs from its occurrence string to the next side's
            starts = sorted(e["offset"] for e in m["entities"] if e.get("offset") is not None)
            for e in mine:
                a0 = e.get("offset")
                if a0 is None or span[0] is None:
                    continue
                z = next((q for q in starts if q > a0), span[1])
                if inserting:
                    if INSERT_ROTATION == "1":
                        ml_flags.update(_flag0_blocks(ml, old_t, a0, z))
                elif rotated:
                    n += _replace_all(ml, _pack9(old_r), _pack9(new_r), a0, z)
                n += _replace_triples(ml, a0, z, old_t, new_t, done)
        if inserting and ml_flags:
            pending.append(("ml", sorted(ml_flags), new_r))
        report["caches"] += n
        report["moves"].append((name, old_t, new_t) if not rotated else (name, old_t, new_t, old_r, new_r))

    if pending:
        # translations above were written in place; the inserts shift what follows, so they come last
        bufs = {"cfg": cfg, "bc": bc, "ml": ml}
        by = {}
        for stream, flags, r in pending:
            by.setdefault(stream, []).extend((p, r) for p in flags)
        for stream, items in by.items():
            buf = bufs[stream]
            for p, r in sorted(items, reverse=True):
                _insert_rotations(buf, [p], r)
            if stream == "cfg":
                body = struct.unpack_from("<I", cfg, _ASM_BODY_LEN)[0]
                struct.pack_into("<I", cfg, _ASM_BODY_LEN, body + 72 * len(items))
        report["inserted_rotations"] = {s_: len(v) for s_, v in by.items()}

    added = []
    mh_new = None
    if add_mates:
        try:
            mh_name = ml_name.replace("MatesList", "ModelHeader")
            mh0 = arch.get(mh_name)
            ml, bc, mh = _add_mates(bytes(ml), bytes(bc), add_mates, mh0)
            if mh0 and mh != mh0:
                mh_new = (mh_name, mh)
        except archive.ArchiveError as exc:
            raise WriteError("adding mate: %s" % exc)
        ml, bc = bytearray(ml), bytearray(bc)
        added = [(a["name"], a["class"], a["align"]) for a in add_mates]
        report["added_mates"] = [a[0] for a in added]

    removed = sorted(remove_mates or ())
    if removed:
        unknown = [n for n in removed if n not in mates]
        if unknown:
            raise WriteError("mate %s is not in the assembly" % unknown[0])
        try:
            for name in removed:
                roster = bcinfo.mates(bytes(bc))
                defs = mateslist.read(bytes(ml), [r.name for r in roster])
                rows_now = [(r.name, r.cls, d.offset) for r, d in zip(roster, defs)]
                ml = bytearray(archive.delete_mate(bytes(ml), rows_now, name))
                bc = bytearray(archive.delete_roster(bytes(bc), name))
        except archive.ArchiveError as exc:
            raise WriteError("deleting mate %s: %s" % (name, exc))
        report["removed_mates"] = removed

    cm_new = None
    changed_states = {}
    if states:
        subs = {}
        for name in states:
            if name not in rows:
                raise WriteError("component %s is not in the assembly" % name)
            if rows[name].get("kind") == "asm":
                if "states_sub" not in STRUCTURE:
                    raise WriteError("%s is a subassembly; hiding or suppressing a subassembly is not written to "
                                     "SOLIDWORKS files yet" % name)
                if "suppressed" in states[name]:
                    kid = next((k for k in components.tree(xml, os.path.basename(src))[2] if k.name == name), None)
                    if kid is None:
                        raise WriteError("%s is not in the component tree" % name)
                    subs[name] = cmgrstate.resolved(kid.children or [])
        cm0 = arch.get(cmgrstate.CMGR)
        if not cm0:
            raise WriteError("the assembly has no configuration stream (CMgr) to hold hidden or suppressed")
        names = [c["name"] for c in tree["components"]]
        try:
            cm_new, done = cmgrstate.write(cm0, names, states, subs)
            if done:
                final = cmgrstate.read(cm_new, names)
                changed_states = {n: final[n] for n, _k, _a, _b in done}
                xml = cmgrstate.write_xml(xml, [c["sw_id"] for c in tree["components"]],
                                          {str(rows[n]["sw_id"]): st for n, st in changed_states.items()})
        except cmgrstate.StateError as exc:
            raise WriteError("hidden / suppressed: %s" % exc)
        report["states"] = done

    replacements = {}
    if cm_new is not None and cm_new != arch.get(cmgrstate.CMGR):
        replacements[cmgrstate.CMGR] = cm_new
    if bc and bytes(bc) != arch.get(bcinfo.STREAM):
        replacements[bcinfo.STREAM] = bytes(bc)
    if rf and bytes(rf) != arch.get(rf_name):
        replacements[rf_name] = bytes(rf)
    if ml and bytes(ml) != arch.get(ml_name):
        replacements[ml_name] = bytes(ml)
    if cfg and bytes(cfg) != arch.get(cfg_name):
        replacements[cfg_name] = bytes(cfg)
    if xml != arch.get(components.TREE):
        replacements[components.TREE] = xml
    if added and mh_new:
        replacements[mh_new[0]] = mh_new[1]
    out = container.repack(arch, replacements) if replacements else arch.raw
    tmp = _write_temp(dst, out)
    try:
        if replacements:        # else the source itself, byte for byte
            _verify(tmp, mate_values, limits, moves, aligns, depths, gears, removed, added, changed_states,
                    [n for n in tree["notes"] if n.split(":")[0] not in moves])
        if renames:
            report["renames"] = _rename(tmp, renames)
    except BaseException:
        discard(tmp)
        raise
    report["streams"] = sorted(replacements)
    return tmp, report


def _rename(tmp, renames):
    """Renames the components in the verified temp file and reads it back: the new names in place of the old,
    the same mates naming the same components (under their new names)."""
    from . import rename
    before, _c = reader.read_one(tmp)
    try:
        rename.rename(tmp, tmp, renames)
    except rename.RenameError as exc:
        raise WriteError("rename: %s" % exc)
    after, _c = reader.read_one(tmp)
    names = [c["name"] for c in after["components"]]
    want = [renames.get(c["name"], c["name"]) for c in before["components"]]
    if names != want:
        raise WriteError("verify: the components read back as %s, not %s" % (", ".join(names), ", ".join(want)))

    def ents(tree, mp):
        return sorted((m["name"], tuple(mp.get(x, x) for x in (m.get("components") or ()))) for m in tree["mates"])
    if ents(after, {}) != ents(before, renames):
        raise WriteError("verify: the mates do not read back on the renamed components")
    return sorted(renames.items())


def _span_end(mates, m, default):
    offs = sorted(x["native"]["offset"] for x in mates if (x.get("native") or {}).get("offset") is not None)
    me = (m.get("native") or {}).get("offset")
    later = [o for o in offs if me is not None and o > me]
    return later[0] if later else default


def _geometry_copies(buf, g, ref):
    """Offsets of the cached geometry at g and its stored duplicate (planes +241, cylinders +148)."""
    size = {"Plane": 48, "Cylinder": 56, "Line": 48}.get(ref)
    if size is None:
        return [g]
    out = [g]
    for step in (241, 148, 192):
        h = g + step
        if buf[h:h + size] == buf[g:g + size]:
            out.append(h)
            break
    return out


def _write_temp(dst, data):
    folder = os.path.dirname(os.path.abspath(dst)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".fw-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except BaseException:
        discard(tmp)
        raise
    return tmp


PLACE2 = b"\x02\x00\x00\x00"


def _add_mates(ml, bc, specs, mh=None):
    """MatesList, roster and ModelHeader with each new mate appended (addmate.py). The new mate takes the
    model's next feature id from ModelHeader, which is then moved on, so SOLIDWORKS won't hand that id to a
    feature it makes later; without a readable one, one above the highest mate id (sw-mates-11)."""
    from . import addmate
    ids = [r.native_id for r in bcinfo.mates(bc) if r.native_id is not None]
    next_id = max(ids + [0]) + 1
    at_next = addmate.header_next(mh) if mh else None
    if at_next is not None and at_next[1] >= next_id and at_next[1] < next_id + 10000:
        next_id = at_next[1]
    else:
        at_next = None
    for spec in specs:
        roster = bcinfo.mates(bc)
        defs = mateslist.read(ml, [r.name for r in roster])
        rows = [(r.name, r.cls, d.offset) for r, d in zip(roster, defs)]
        if spec["name"] in [r[0] for r in rows]:
            raise archive.ArchiveError("a mate named %s is already in the file" % spec["name"])
        tpl = addmate.sections(ml, rows, spec["template"])
        donors = [addmate.sections(ml, rows, m) for m, _i in spec["sides"]]
        if tpl is None or None in donors:
            raise archive.ArchiveError("the mates it is built from hold more than their faces")
        if len(tpl[1]) != 2:
            raise archive.ArchiveError("mate %s does not have two sides to copy the layout from" % spec["template"])
        caches = [d[1][i] for d, (_m, i) in zip(donors, spec["sides"])]
        topos = [d[2][i] for d, (_m, i) in zip(donors, spec["sides"])]
        # each side's tail is its donor face's own data, with the mate id, entity number and side index set,
        # and the record's closing bytes only after the last side (sw-mates-14: SOLIDWORKS's own Coincident3)
        by_name = {r.name: r.native_id for r in roster}
        ent = addmate.next_entity(ml, rows, by_name)
        tails = []
        last = len(spec["sides"]) - 1
        tsp = addmate.tail(ml, rows, spec["template"], len(tpl[1]) - 1)
        tbuf = ml[tsp[0]:tsp[1]] if tsp is not None else b""
        tcut = addmate.closing_at(tbuf)
        if tcut is None:
            raise archive.ArchiveError("mate %s does not end as expected" % spec["template"])
        closing = tbuf[tcut:]       # the template's own record close (a Concentric's runs 8 bytes past the trailer)
        # A record's LAST side ends its face data with u32 2 (its place) before the close, in the 2024 layout
        # (plunger: every mate); a first side has none. sw-mates-23 w-conc: a donor's last side used as the
        # first side kept it, and SOLIDWORKS listed no mates. Each side takes the ending of its place.
        first_sp = addmate.tail(ml, rows, spec["template"], 0)
        tfirst = bytes(ml[first_sp[0]:first_sp[1]]) if first_sp is not None else b""
        last_mark = tbuf[:tcut].endswith(PLACE2) and not tfirst.endswith(PLACE2)
        for k, (m, i) in enumerate(spec["sides"]):
            sp = addmate.tail(ml, rows, m, i)
            if sp is None or by_name.get(m) is None:
                raise archive.ArchiveError("the sides' closing data could not be placed")
            buf = bytearray(ml[sp[0]:sp[1]])
            donor_last = i == len(addmate.sections(ml, rows, m)[2]) - 1
            if donor_last:
                cut = addmate.closing_at(bytes(buf))
                if cut is None:
                    raise archive.ArchiveError("mate %s does not end as expected" % m)
                del buf[cut:]
                if last_mark and buf.endswith(PLACE2):
                    del buf[-4:]
            o = addmate.entity_fields(bytes(buf), by_name[m], i)
            if o is None:
                raise archive.ArchiveError("the face data of %s has no entity fields where expected" % m)
            struct.pack_into("<III", buf, o, next_id, ent + k, k)
            if k == last:
                if last_mark:
                    buf += PLACE2
                buf += closing
            tails.append(bytes(buf))
        # each cache closes with its place in the record, as the template's cache in that place does
        # (sw-mates-16: a first cache that closed as a last one made SOLIDWORKS list no mates)
        ends = []
        for k, span in enumerate(tpl[1]):
            cut = addmate.cache_end(ml, span)
            if cut is None:
                raise archive.ArchiveError("mate %s's face data does not close as expected" % spec["template"])
            ends.append(ml[cut:span[1]])
        ml, at = addmate.compose(ml, rows, tpl[0], caches, topos, tails, ends)
        ml = addmate.set_header(ml, at, spec["name"], next_id)
        ml = addmate.set_align(ml, at, spec["name"], spec["align"])
        bc = addmate.insert_roster(bc, addmate.roster_entry(bc, spec["template"]), spec["name"], next_id,
                                   spec.get("label"))
        next_id += 1
    if at_next is not None:
        mh = bytearray(mh)
        struct.pack_into("<I", mh, at_next[0], next_id)
        mh = bytes(mh)
    return ml, bc, mh


def _verify(dst, mate_values, limits, moves, aligns=None, depths=None, gears=None, removed=(), added=(),
            states=None, known=()):
    """known: what the reader already said about the source."""
    tree, _ = reader.read_one(dst)
    if states:
        rows = {c["name"]: c for c in tree["components"]}
        try:
            cm = cmgrstate.read(container.read(dst).get(cmgrstate.CMGR) or b"", list(rows))
        except cmgrstate.StateError as exc:
            raise WriteError("verify: hidden / suppressed: %s" % exc)
        arch = container.read(dst)
        try:
            have = cmgrstate.count(arch.get(cmgrstate.CMGR) or b"")
        except cmgrstate.StateError as exc:
            raise WriteError("verify: %s" % exc)
        want = cmgrstate.resolved(components.tree(arch.get(components.TREE), os.path.basename(dst))[2])
        if have != want:
            raise WriteError("verify: CMgr counts %d resolved components, the component tree %d" % (have, want))
        for name, st in states.items():
            if cm.get(name) != st:
                raise WriteError("verify: %s reads back %r from CMgr" % (name, cm.get(name)))
            if rows[name]["suppressed"] != st["suppressed"] or rows[name]["hidden"] != (st["hidden"] or st["suppressed"]):
                raise WriteError("verify: %s reads back hidden=%r suppressed=%r from the component tree"
                                 % (name, rows[name]["hidden"], rows[name]["suppressed"]))
    gm = {m["name"]: m for m in tree["mates"]}
    _ALIGNS = {1: "ALIGNED", 2: "ANTI_ALIGNED"}
    for name, cls, align in added or ():
        m = gm.get(name)
        if m is None or m.get("class") != cls or len(m.get("entities") or ()) != 2:
            raise WriteError("verify: added mate %s does not read back" % name)
        if m.get("align") != _ALIGNS[align]:
            raise WriteError("verify: added mate %s reads back %r" % (name, m.get("align")))
    for name in removed or ():
        if name in gm:
            raise WriteError("verify: mate %s is still in the file" % name)
    for name, (d1, d2) in (gears or {}).items():
        got = (gm[name].get("value"), gm[name].get("value2"))
        if None in got or abs(got[0] - d1) > TOL or abs(got[1] - d2) > TOL:
            raise WriteError("verify: Gear mate %s reads back %r" % (name, got))
    if depths:
        got = reader.feature_depths(container.read(dst))
        for name, v in depths.items():
            if name not in got or abs(got[name][1] - v) > TOL or len(got[name][2]) != len(reader._DEPTH_COPIES):
                raise WriteError("verify: the depth of %s reads back %r" % (name, got.get(name)))
    mates = {m["name"]: m for m in tree["mates"]}
    rows = {c["name"]: c for c in tree["components"]}
    for name, want in (aligns or {}).items():
        if mates[name].get("align") != want:
            raise WriteError("verify: mate %s reads back %r, not %r" % (name, mates[name].get("align"), want))
    for name, v in mate_values.items():
        got = mates[name].get("value")
        if got is None or abs(got - v) > TOL:
            raise WriteError("verify: mate %s reads back %r, not %r" % (name, got, v))
    for name, (hi, lo) in limits.items():
        got = (mates[name].get("MaximumVariation"), mates[name].get("MinimumVariation"))
        if None in got or abs(got[0] - hi) > TOL or abs(got[1] - lo) > TOL:
            raise WriteError("verify: limits of %s read back %r" % (name, got))
    for name, target in moves.items():
        t = target["t"] if isinstance(target, dict) else target
        m = rows[name]["matrix"]
        got = (m[0][3] / 1000.0, m[1][3] / 1000.0, m[2][3] / 1000.0)
        if not _close(got, t, 1e-9):
            raise WriteError("verify: %s reads back at %r" % (name, got))
        if isinstance(target, dict) and target.get("r") is not None:
            r = rows[name]["transform_si"]
            if not _close((r[0], r[1], r[2], r[4], r[5], r[6], r[8], r[9], r[10]), target["r"], 1e-7):
                raise WriteError("verify: %s reads back with another rotation" % name)
    if any("differ" in n and n not in known for n in tree["notes"]):
        raise WriteError("verify: component tree and configuration placements disagree after the edit")
