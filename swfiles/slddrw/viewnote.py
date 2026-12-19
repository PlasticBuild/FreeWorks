# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As of notes that belong to a view (a note SOLIDWORKS lists under a drawing view, not the sheet).

OFF until a SOLIDWORKS open check of our own saves passes (ENABLED = False): while off, editing such a note is
refused as in 0.5.0 ("editing notes inside views is not saved yet").

Measured on drw-e2e-10 (SOLIDWORKS's own one-edit saves on three drawings: N01 a view note added to Drawing View1,
then N02 moved, N03 same-length text, N04 longer text, N05 deleted). A view note is stored like a sheet note (one
moDisplayNote_c item; the text with its position, the attach-to-note unit vector and length); only its list
differs: the view's own Detail Folder lists its notes first, after a u16 count. So the sheet-note writers apply:
- move and same-length text: writer.plan_note_move / textedit (unchanged): equal to N02 / N03 but for last-bit
  rounding and save noise;
- longer or shorter text: noteresize (unchanged): equal to N04 but for save noise;
- delete: delnote with in_views=True (the view's list and count): equal to N05 but for save noise.
Save noise here: the save counter, moEdgeRef_c ids, KeyWords view order, and a view double (0.016) SOLIDWORKS
sets on some saves.
Not covered: SOLIDWORKS moves a view's notes with the view (N06: their attach point follows), which the view
move writer does not do; so a view note is not edited in the same save as a view move or scale (refused)."""

ENABLED = True         # drw-e2e-17 PASS 15/15 (SOLIDWORKS opens our view-note move / text / delete)


# ---------------------------------------------------------------- a view's notes follow its move (CARRY)
# drw-e2e-10 N06 (Drawing View1 moved by (+12, -7) mm): every copy of each view note's attach point moves with the
# view (moAbsolutePoint_c, moGenericText_c, moAttachPointData_c); the note text keeps its offset from the attach
# point. FreeWorks saves what FreeCAD shows: the attach point follows the view, and the note text is written where
# it is on the FreeCAD page (moved with the view only if it was moved there too, as SOLIDWORKS does).
CARRY = True           # drw-e2e-18 PASS (SOLIDWORKS opens our view moves with view notes carried)
_TOL = 1e-9


def _note_place(definition, text, a, b):
    """(first-record offset, (x, y), vector offset, (u0, u1, u2, length)) of the note `text` stored in [a, b)."""
    import struct
    from . import reader
    token = reader._cstring_bytes(text)
    hits = []
    at = definition.find(token, a, b)
    while 0 <= at < b:
        hits.append(at)
        at = definition.find(token, at + 1, b)
    if len(hits) != 2:
        raise ValueError("note %r: expected its two stored text records, found %d" % (text, len(hits)))
    first = hits[0] + len(token)
    vec_at = hits[1] - 42
    return first, struct.unpack_from("<2d", definition, first), vec_at, struct.unpack_from("<4d", definition, vec_at)


def carry(definition, layout, view_moves):
    """New Definition with the notes of each moved view carried along: their attach point moves by the view's
    move and the note text stays where it is now in ``definition`` (call after the note moves are written)."""
    import math
    import struct
    from . import delnote
    from .mfc import renumber
    if not view_moves:
        return definition
    r = renumber.walk(definition)
    from . import symedit
    # with symbols carried (symedit.carry_on) a view's note list may also hold its symbols, which symedit.carry moves
    lists = delnote._view_note_items(r, definition, tuple(symedit.KINDS) if symedit.carry_on() else ())
    if not lists:
        return definition
    # r9b: kinds the walk reads but no SOLIDWORKS witness has checked under an edit (renumber.UNVERIFIED)
    kinds = renumber.unverified(r)
    out = bytearray(definition)
    spans = [(o, r.ends[oi]) for oi, (c, o) in r.objects.items() if c.endswith("View") and c != "moDrSheet"]
    for count_at, items in lists:
        vs = [s for s in spans if s[0] <= count_at < s[1]]
        view = next((v for v in layout["views"] if vs and v.get("record") is not None
                     and min(vs, key=lambda s: s[1] - s[0])[0] <= v["record"] < min(vs, key=lambda s: s[1] - s[0])[1]),
                    None)
        if view is None or view["name"] not in view_moves:
            continue
        if kinds:
            raise ValueError("moving a view with notes of its own is not saved yet for a drawing that also has %s "
                             "(not checked against SOLIDWORKS yet)" % ", ".join(kinds))
        dx = view_moves[view["name"]][0] - view["position"][0]
        dy = view_moves[view["name"]][1] - view["position"][1]
        for a, b in items:
            note = [n for n in layout["notes"] if n.get("record") is not None and a <= n["record"] < b]
            if len(note) != 1:
                raise ValueError("a note of view %s could not be matched to its text" % view["name"])
            first, (px, py), vec_at, (u0, u1, u2, length) = _note_place(bytes(out), note[0]["text"], a, b)
            ax, ay = px - u0 * length, py - u1 * length
            moved = 0
            for i in range(a, b - 15):
                x, y = struct.unpack_from("<2d", out, i)
                if abs(x - ax) < _TOL and abs(y - ay) < _TOL and i != first:
                    struct.pack_into("<2d", out, i, x + dx, y + dy)
                    moved += 1
            if moved == 0 and not (symedit.carry_on() and any(
                    abs(x - ax - dx) < _TOL and abs(y - ay - dy) < _TOL
                    for x, y in (struct.unpack_from("<2d", out, i) for i in range(a, b - 15)))):
                # (with symbols carried: the view writer may have moved the attach point already, ann-witness-09)
                raise ValueError("note %r: its attach point was not found" % note[0]["text"])
            nax, nay = ax + dx, ay + dy
            vx, vy, vz = px - nax, py - nay, -u2 * length
            n = math.hypot(vx, vy, vz)
            if n < 1e-10:
                raise ValueError("note %r would sit on its attach point" % note[0]["text"])
            struct.pack_into("<4d", out, vec_at, vx / n, vy / n, vz / n, n)
    return bytes(out)
