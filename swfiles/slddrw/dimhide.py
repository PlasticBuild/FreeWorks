# SPDX-License-Identifier: LGPL-2.1-or-later
"""Dimensions hidden in a native drawing (.slddrw) without SOLIDWORKS.

Measured on drw-dimdel-02 (X05 model dimension hidden, X06 first reference dimension hidden; three drawings): a
hidden dimension keeps its display object (dimdelete.py) and changes two things. One flag byte of the display
object goes 0x04 (shown) -> 0x10 (hidden): after the dimension handle, 102 bytes, four strings and 251 bytes,
which is 59 bytes before the favourite handle pointer on every measured dimension. And the display text cached in
its backup definition (moDimBackupDef_c) is emptied. Written that way, three of the four hides equal SOLIDWORKS's
files byte for byte apart from the fields every save changes; the fourth (MkPin) also differs in one cached
double of another view, left to the open check.

On since drw-dimhide-open-01: eleven written hides on three drawings (model, reference, angular, two at once,
hide after a delete) open in SOLIDWORKS with 0 errors / 0 warnings, rebuild fine, and list exactly the shown
dimensions, the hidden ones not listed. ENABLED = False turns a hide back into a refusal. Showing a hidden dimension again (drw-dimshow-01, drw-dimshow-open-01): the flag goes back to 0x04 and a
reference dimension whose state SOLIDWORKS dropped to 1 while it was hidden (a resave) gets 2 back. Its cached
display text is left empty: SOLIDWORKS draws it on open (all five drawings opened 0/0, rebuilt, shown).
Only drawings whose whole archive the walker reads
are edited; anything else refuses in plain words."""
from ..sldasm import container
from . import caches, dimdelete
from .mfc import renumber
from .mfc.walker import WalkError

ENABLED = True
DEFINITION = dimdelete.DEFINITION
SHOWN, HIDDEN = 0x04, 0x10
HANDLES = ("moRefDimHandle_c", "moSkDimHandleRadial_c", "moRefDimHandleAngular_c", "moSkDimHandle_c",
           "moSkDimHandleAngular_c", "moFeatureDimHandle_c")
EMPTY = b"\xff\xfe\xff\x00"


class DimensionHideRefused(Exception):
    pass


def _cstr(data, p):
    if data[p:p + 3] != b"\xff\xfe\xff" or data[p + 3] == 0xFF:
        raise DimensionHideRefused("not the measured layout")
    return p + 4 + 2 * data[p + 3]


def _site_end(r, a, site):
    at, kind, x = site
    if kind == "new":
        return r.ends[x]
    return at + (6 if kind == "big" else 2)


def _flag_at(data, r, a, disp):
    """Offset of the shown / hidden byte of display dimension disp."""
    sites = a.children[disp]
    handles = [s for s in sites if a.name.get(s[2]) in HANDLES]
    favs = [s for s in sites if a.name.get(s[2]) == "moFavoriteHandle_c"]
    if len(handles) != 1 or len(favs) != 1:
        raise DimensionHideRefused("not the measured layout")
    p = _site_end(r, a, handles[0]) + 102
    for _ in range(4):
        p = _cstr(data, p)
    flag = p + 251
    if favs[0][0] - flag != 59 or data[flag] not in (SHOWN, HIDDEN):
        raise DimensionHideRefused("not the measured layout")
    return flag


def _text_at(data, r, a, disp):
    """(offset, length) of the display text cached in the dimension's backup definition."""
    backups = [o for o in a.subtree(disp) if a.name[o] == "moDimBackupDef_c"]
    if len(backups) != 1:
        raise DimensionHideRefused("not the measured layout")
    b = backups[0]
    p = a.body_at[b] + 12                        # u32 1, f64 value, then the tolerance pointer
    site = [s for s in a.children[b] if s[0] == p]
    if not site:
        if data[p:p + 2] != b"\x00\x00":
            raise DimensionHideRefused("not the measured layout")
        p += 2                                   # no tolerance (NULL)
    elif site[0][1] == "new":                    # a moDimTolerance_c object written in place (drwcensus r1)
        if a.name.get(site[0][2]) != "moDimTolerance_c":
            raise DimensionHideRefused("not the measured layout")
        p = r.ends[site[0][2]]
    else:                                        # a reference to a tolerance object written earlier
        p += 6 if site[0][1] == "big" else 2
    for _ in range(4):
        p = _cstr(data, p)
    p += 4
    return p, _cstr(data, p) - p


def _found(data):
    try:
        return dimdelete.view_dimensions(data)
    except WalkError as exc:
        raise DimensionHideRefused("hiding dimensions is not saved yet for this drawing (it holds items the native "
                                   "save does not read yet: %s)" % str(exc).split(" at ")[0])
    except dimdelete.DimensionRefused as exc:
        raise DimensionHideRefused(str(exc))


def hidden(data):
    """{(view name, dimension name)} of the dimensions the Definition keeps hidden."""
    found, r, a = _found(data)
    return {(view, name) for view, (_c, dims) in found.items() for disp, name in dims
            if data[_flag_at(data, r, a, disp)] == HIDDEN}


def definition_hide(data, hides):
    """New Definition with the dimensions hides = [(view name, dimension name)] hidden."""
    found, r, a = _found(data)
    kinds = renumber.unverified(r)
    if kinds:
        raise DimensionHideRefused("hiding dimensions is not saved yet for a drawing that also has %s (not checked "
                                   "against SOLIDWORKS yet)" % ", ".join(kinds))
    patches, done = [], set()
    for view, name in hides:
        hits = [x for x, n in found.get(view, (0, []))[1] if n == name]
        if len(hits) != 1:
            raise DimensionHideRefused("dimension %s in %s %s" % (name, view, "is not in the file" if not hits else
                                                                  "is there %d times" % len(hits)))
        if not dimdelete.TOLERANCED and dimdelete.has_tolerance(r, a, hits[0]):
            raise DimensionHideRefused(dimdelete.TOLERANCE_REFUSAL % (name, view))
        if (view, name) in done:
            continue
        done.add((view, name))
        flag = _flag_at(data, r, a, hits[0])
        if data[flag] == HIDDEN:
            continue
        at, n = _text_at(data, r, a, hits[0])
        patches += [(flag, 1, bytes([HIDDEN])), (at, n, EMPTY)]
    if not patches:
        return data
    new = a.write(patches=patches)
    try:
        now = hidden(new)
    except (WalkError, DimensionHideRefused):
        raise DimensionHideRefused("the dimension hide did not read back")
    if now != hidden(data) | done:
        raise DimensionHideRefused("the dimension hide did not read back")
    return new


def definition_show(data, shows):
    """New Definition with the hidden dimensions shows = [(view name, dimension name)] shown again."""
    found, r, a = _found(data)
    kinds = renumber.unverified(r)
    if kinds:
        raise DimensionHideRefused("showing dimensions is not saved yet for a drawing that also has %s (not checked "
                                   "against SOLIDWORKS yet)" % ", ".join(kinds))
    patches, done = [], set()
    for view, name in shows:
        hits = [x for x, n in found.get(view, (0, []))[1] if n == name]
        if len(hits) != 1:
            raise DimensionHideRefused("dimension %s in %s %s" % (name, view, "is not in the file" if not hits else
                                                                  "is there %d times" % len(hits)))
        if not dimdelete.TOLERANCED and dimdelete.has_tolerance(r, a, hits[0]):
            raise DimensionHideRefused(dimdelete.TOLERANCE_REFUSAL % (name, view))
        if (view, name) in done:
            continue
        done.add((view, name))
        flag = _flag_at(data, r, a, hits[0])
        if data[flag] == SHOWN:
            continue
        patches.append((flag, 1, bytes([SHOWN])))
        for o in a.subtree(hits[0]):
            if a.name[o] == "moRefDim1E_c" and data[a.body_at[o]] == 1:   # state dropped while hidden
                patches.append((a.body_at[o], 1, b"\x02"))
    if not patches:
        return data
    new = a.write(patches=sorted(patches))
    try:
        now = hidden(new)
    except (WalkError, DimensionHideRefused):
        raise DimensionHideRefused("showing the dimension did not read back")
    if now != hidden(data) - done:
        raise DimensionHideRefused("showing the dimension did not read back")
    return new


def show(raw, shows):
    """Container bytes of the .slddrw raw with the hidden dimensions shows = [(view name, dimension name)] shown."""
    arch = container.parse(raw)
    old = arch.get(DEFINITION)
    new = definition_show(old, list(shows))
    if new == old:
        return raw
    return caches.added_view_payload(raw, {DEFINITION: new})


def hide(raw, hides):
    """Container bytes of the .slddrw raw with the dimensions hides = [(view name, dimension name)] hidden."""
    arch = container.parse(raw)
    old = arch.get(DEFINITION)
    new = definition_hide(old, list(hides))
    if new == old:
        return raw
    return caches.added_view_payload(raw, {DEFINITION: new})
