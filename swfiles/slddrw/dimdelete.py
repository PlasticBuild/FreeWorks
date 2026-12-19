# SPDX-License-Identifier: LGPL-2.1-or-later
"""Dimensions deleted from a native drawing (.slddrw) without SOLIDWORKS.

Measured on drw-dimdel-02 (three drawings, ten deletes: first / last / every reference dimension, a model
dimension): a dimension shown in a view is one display object (moDisplayDistanceDim_c, moDisplayRadialDim_c,
...) in its view's Detail Folder, right after a u16 count of them. SOLIDWORKS's own delete takes that object and
everything only it reaches out of the Definition archive, takes 1 off the count, and writes objects the next
dimension shares with it (the part's edge references, class declarations) in full where they are next used:
exactly what mfc.reserialize does with the pointer dropped. Rebuilt that way, all ten deletes equal SOLIDWORKS's
files byte for byte apart from the fields every save changes (save counters, the session's last-read feature).
A model (driving) dimension is deleted from the drawing the same way; the part keeps it. KeyWords lists no
dimensions; the display caches are dropped and rebuilt by SOLIDWORKS on open (caches.py).

On since drw-dimdel-open-01: all ten written deletes and three unchanged controls open in SOLIDWORKS with 0
errors / 0 warnings, rebuild fine, and list exactly the dimensions expected in each view. ENABLED = False turns
it back into a refusal. Only drawings whose whole archive the walker reads are edited; anything else refuses in
plain words."""
import struct

from ..sldasm import container
from . import addview, caches
from .mfc import renumber, reserialize
from .mfc.walker import WalkError

ENABLED = True
# drwcensus r2b: a dimension with a tolerance (moDimTolerance_c) is readable since drwcensus r1, but deleting or hiding
# one has not been opened in SOLIDWORKS yet (witness drw-dimtol-edit-01). False = refuse; True once that kit passes.
TOLERANCED = False
DEFINITION = "Contents/Definition"
VIEWS = ("moAbsoluteView", "moDetailView", "moSectionAssemView", "moUnfoldedView")
FOLDER = "moDetailFolder_c"


class DimensionRefused(Exception):
    pass


def is_display_dim(name):
    return name.startswith("moDisplay") and name.endswith("Dim_c")


def _name(data, a, disp):
    """The dimension's name (D1, RD2, ...): the node name of the first parameter written inside it."""
    for o in sorted(a.subtree(disp), key=lambda x: a.tag_at[x]):
        if a.name[o].endswith("Parameter_c"):
            for _at, kind, x in a.children[o]:
                if kind == "new" and a.name[x] == "moNodeName_c":
                    b = a.body_at[x]
                    if data[b:b + 3] != b"\xff\xfe\xff":
                        return None
                    n = data[b + 3]
                    return data[b + 4:b + 4 + 2 * n].decode("utf-16-le", "replace")
            return None
    return None


def view_dimensions(data, r=None, a=None):
    """{view name: (count offset, [(display object, dimension name)])} for every view with dimensions."""
    r = r or renumber.walk(data)
    a = a or reserialize.Archive(data, r)
    names = {oi: name for oi, name, _cls in addview.views(r, data)}
    parent = {}
    for o, sites in a.children.items():
        for _at, kind, x in sites:
            if kind == "new":
                parent[x] = o

    def view_of(x):
        while x in parent:
            x = parent[x]
            if a.name[x] in VIEWS:
                return x
        return None

    out = {}
    for o, cls in a.name.items():
        if cls != FOLDER:
            continue
        dims = [x for _at, kind, x in a.children[o] if kind == "new" and is_display_dim(a.name[x])]
        if not dims:
            continue
        v = view_of(o)
        if v is None or v not in names:
            continue
        count_at = a.tag_at[dims[0]] - 2
        if struct.unpack_from("<H", data, count_at)[0] != len(dims):
            raise DimensionRefused("the dimensions of %s are not the measured layout" % names[v])
        out[names[v]] = (count_at, [(x, _name(data, a, x)) for x in dims])
    return out, r, a


def has_tolerance(r, a, disp):
    """True when display dimension disp carries a moDimTolerance_c object (declared or referenced in its span)."""
    s, e = a.tag_at[disp], r.ends[disp]
    if any(name == "moDimTolerance_c" and s <= at < e for name, at in r.objects.values()):
        return True
    return any(kind == "cls" and s <= at < e and r.classes.get(idx) == "moDimTolerance_c" for at, idx, kind in r.refs)


TOLERANCE_REFUSAL = "dimension %s in %s has a tolerance: deleting or hiding it is not saved yet (not checked in SOLIDWORKS)"


def definition_delete(data, deletes):
    """New Definition without the dimensions deletes = [(view name, dimension name)]."""
    try:
        found, r, a = view_dimensions(data)
    except WalkError as exc:
        raise DimensionRefused("deleting dimensions is not saved yet for this drawing (it holds items the native "
                               "save does not read yet: %s)" % str(exc).split(" at ")[0])
    kinds = renumber.unverified(r)
    if kinds:
        raise DimensionRefused("deleting dimensions is not saved yet for a drawing that also has %s (not checked "
                               "against SOLIDWORKS yet)" % ", ".join(kinds))
    drop, edits = set(), {}
    for view, name in deletes:
        if view not in found:
            raise DimensionRefused("dimension %s: %s has no dimensions of its own in the file" % (name, view))
        count_at, dims = found[view]
        hits = [x for x, n in dims if n == name]
        if len(hits) != 1:
            raise DimensionRefused("dimension %s in %s %s" % (name, view, "is not in the file" if not hits else
                                                             "is there %d times" % len(hits)))
        disp = hits[0]
        if not TOLERANCED and has_tolerance(r, a, disp):
            raise DimensionRefused(TOLERANCE_REFUSAL % (name, view))
        lo, hi = a.tag_at[disp], r.ends[disp]
        for at, idx, kind in r.refs:
            if kind in ("obj", "big") and idx == disp and not lo <= at < hi:
                raise DimensionRefused("dimension %s in %s is used by another item of the drawing" % (name, view))
        if lo in drop:
            continue
        drop.add(lo)
        edits[count_at] = edits.get(count_at, len(dims)) - 1
    new = a.write(drop=drop, u16_edits=edits)
    try:
        left, _r, _a = view_dimensions(new)
    except (WalkError, DimensionRefused):
        raise DimensionRefused("the dimension delete did not read back")
    for view, (_c, dims) in found.items():
        want = [n for _x, n in dims if (view, n) not in set(deletes)]
        if [n for _x, n in left.get(view, (0, []))[1]] != want:
            raise DimensionRefused("the dimension delete did not read back")
    return new


def delete(raw, deletes):
    """Container bytes of the .slddrw raw without the dimensions deletes = [(view name, dimension name)]."""
    arch = container.parse(raw)
    return caches.added_view_payload(raw, {DEFINITION: definition_delete(arch.get(DEFINITION), list(deletes))})
