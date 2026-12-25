# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: an edge that was hidden, or given its own color, thickness or style, keeps that when the part changes.

TechDraw knows a view's edges by number, and a changed part gives them new numbers: the look then lay on another edge, and one
that was hidden came back while another one was missing. Here each such edge is kept with its look and with what a dimension
keeps of its line (SWEdgeLinks: the number, its place on the part and FreeCAD's own names for it, drawedgefollow.line_of). The
sheet's refresh finds it again as it finds a dimension's line. An edge that is gone keeps its look for when it comes back.

A view that has one look on all its edges (the whole view was picked) gives it to new edges too."""
import json

import FreeCAD as App

from . import savenote

LINKS = "SWEdgeLinks"
MOST = 800                      # looks to follow one by one in a view: more are a picture (a DXF sheet), not a part
_KNOWN = {}                     # (document, view): (the text of LINKS, the looks) at the last look, links not yet in the file
_DRAWN = {}                     # (document, view): the edge formats that FreeCAD had when the looks were drawn last
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _format(look):
    """A look as drawlineformat.formats gives it, from the text in the file."""
    return (look[0], look[1], tuple(look[2])) if look else None


class _Links:
    """edges {number: [line_of, hidden, format]}, lost [[line_of, hidden, format]], whole: the format of all edges, or None."""

    def __init__(self, text=""):
        try:
            kept = json.loads(text or "{}")
        except ValueError:
            kept = {}
        self.edges = {int(i): [d, hidden, _format(look)] for i, d, hidden, look in kept.get("edges", ())}
        self.lost = [[d, hidden, _format(look)] for d, hidden, look in kept.get("lost", ())]
        self.whole = _format(kept.get("whole"))

    def text(self):
        if not (self.edges or self.lost or self.whole):
            return ""
        return json.dumps({"edges": [[i, *e] for i, e in self.edges.items()], "lost": self.lost, "whole": self.whole})

    def looks(self):
        """(the hidden edges, {number: format}) of the edges that are kept one by one."""
        return {i for i, e in self.edges.items() if e[1]}, {i: e[2] for i, e in self.edges.items() if e[2]}


def _looks(v):
    """(the hidden edges, {number: format}) that v has now."""
    from . import drawlineformat as LF
    return list(dict.fromkeys(getattr(v, "SWHiddenEdges", None) or ())), LF.formats(v)


def _at(v):
    return v.Document.Name, v.Name


def _links(v, given=False):
    """What is kept of v's looks, with every edge that has a look now. given: the user just gave them.
    Undo and Redo bring back the text of LINKS as it was; the lists of edges may be from another time then, so the text counts."""
    from . import drawedgefollow, drawlineformat as LF
    text = getattr(v, LINKS, "") or ""
    known = _KNOWN.get(_at(v))
    hidden, table = _looks(v)
    links = _Links(text) if text or known is None or known[0] != text or known[2] is None else known[2]
    count = LF.edge_count(v)
    one = next(iter(table.values())) if table and len(set(table.values())) == 1 else None
    whole = one if one and (len(table) >= count > 1 or one == links.whole) else None
    if links.looks() == (set(hidden), {} if whole else table) and links.whole == whole:
        return links
    if text and known and known[0] != text and not given:
        return links
    now = _Links()
    now.lost, now.whole = links.lost, whole
    here = dict.fromkeys(hidden if whole else hidden + list(table))
    if len(here) <= MOST:
        for i in here:
            d = links.edges[i][0] if i in links.edges else drawedgefollow.line_of(v, "Edge%d" % i)
            if d:
                now.edges[i] = [d, i in hidden, None if whole else table.get(i)]
    return now


def _write(v, links, note=False):
    text = links.text()
    if (getattr(v, LINKS, "") or "") != text:
        if LINKS not in v.PropertiesList:
            v.addProperty("App::PropertyString", LINKS, "FreeCAD", "the edges with a look of their own")
            v.setPropertyStatus(LINKS, "Hidden")
        if note:
            savenote.note(v, LINKS, text)
        else:
            setattr(v, LINKS, text)
    _KNOWN[_at(v)] = text, _looks(v), None


def note(v):
    """The user gave edges of v a look, or took it away: what is kept of them goes into the same undo step."""
    try:
        _write(v, _links(v, given=True))
    except Exception as error:
        _fw_log("drawedgelooks note", error)


def _formats_of(v):
    return [f.Tag for f in v.GeomFormats]


def drawn(v):
    """The edges of v were just drawn with their looks."""
    _DRAWN[_at(v)] = _formats_of(v)


def _follow(v, links):
    """links with the numbers that the edges have now."""
    from . import drawedgefollow, drawmaint, drawnames
    now = _Links()
    now.whole = links.whole
    todo = [(i, *e) for i, e in links.edges.items()] + [(None, *e) for e in links.lost]
    for i, d, hidden, look in todo:
        sub = drawedgefollow.sub_now(v, d, i is None)[0]
        at = int(sub[4:]) if sub else None
        if at is None or at in now.edges:
            now.lost.append([d, hidden, look])
            continue
        if at != i or drawmaint._print(v, sub) != d["pr"]:
            new = drawedgefollow.line_of(v, sub)
            if not drawnames.keys_at(v, new["pr"]):         # (no names while a part is rebuilt)
                new["keys"] = d["keys"]
            d = new
        now.edges[at] = [d, hidden, look]
    return now


def follow(v):
    """The looks of v back on their edges, and drawn. True when something was not right."""
    from . import drawlineformat as LF
    at = _at(v)
    before = _links(v)
    links = _follow(v, before)
    hidden, table = _looks(v)
    if links.whole:
        want = dict.fromkeys(range(LF.edge_count(v)), links.whole)
    else:
        want = links.looks()[1]
    if len(hidden) + len(table) > MOST and not links.whole:
        return False                            # not followed
    gone = [i for i, e in links.edges.items() if e[1]]
    moved = set(gone) != set(hidden) or want != table
    if moved:
        if set(gone) != set(hidden):
            v.SWHiddenEdges = gone
        if want != table:
            LF._store(v, want)
    text = getattr(v, LINKS, "") or ""
    if moved or text and links.text() != text:
        _write(v, links)
    else:                                       # (only looking at an older drawing doesn't change it)
        _KNOWN[at] = text, _looks(v), None if text else links
    if moved or _DRAWN.setdefault(at, _formats_of(v)) != _formats_of(v):
        LF.draw_looks(v)
        v.requestPaint()
        return True
    return False


def follow_all(doc):
    """The sheet's refresh, after drawmaint has looked at the views' lines."""
    from . import drawlineformat as LF
    for v in doc.Objects:
        if not v.isDerivedFrom("TechDraw::DrawViewPart") or not (
                getattr(v, "SWHiddenEdges", None) or getattr(v, "SWEdgeFormats", None) or getattr(v, LINKS, "") or _at(v) in _DRAWN):
            continue
        try:
            if not LF._busy(v) and (v.getVisibleEdges() or v.getHiddenEdges()):
                follow(v)
        except Exception as error:
            _fw_log("drawedgelooks follow", error)


def store_at_save(doc):
    for (name, vname), (_text, looks, links) in list(_KNOWN.items()):
        v = doc.getObject(vname) if name == doc.Name else None
        if v is not None and links is not None and looks == _looks(v):
            _write(v, links, note=True)


def forget(name):
    for kept in (_KNOWN, _DRAWN):
        for at in [at for at in kept if at[0] == name]:
            del kept[at]
