# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDDRW: a caption typed under a view in FreeCAD, saved as a SOLIDWORKS note (OFF: ENABLED = False).

SOLIDWORKS has no free caption property on a drawing view: text under a view is a note. So a FreeCAD Caption
(TechDraw's text under the view frame) that the user typed on a view that had none when the drawing was opened is
written as a one-line sheet note, centred under the view's stored outline, through the added-note writer
(addnote.add_note, checked in SOLIDWORKS for one-line notes). The note is a sheet note: it does not move with the
view in SOLIDWORKS. Reopened, it shows as a note, not as the caption.
Refused: a caption changed or removed on a view that had one (none of the opened drawings has one: open never
sets Caption), captions of several lines unless addnote.MULTILINE, views whose outline cannot be read."""
from ..sldasm import container
from . import writer

ENABLED = False
GAP = 0.005           # paper metres between the outline's bottom edge and the note's place (its anchor point)


class CaptionRefused(Exception):
    pass


def outline(raw, layout, name):
    """(minx, miny, maxx, maxy) sheet metres of view ``name``'s stored outline, found as the view writer finds it
    (writer._outline over its point search), or None. On some projected views only the geometry box inside the
    outline is among the stored points (drw-witness-07 MkPin View2: 5.94 mm in); the caption then sits that much
    higher, still under the view."""
    arch = container.parse(raw)
    streams = {n: arch.get(n) for n in writer.STREAMS if arch.get(n) is not None}
    v = next((v for v in layout["views"] if v["name"] == name), None)
    if v is None or not v.get("position"):
        return None
    reserved = {}
    for stream in writer.STREAMS:
        if streams.get(stream):
            reserved[stream] = [(i, i + 80) for i, _ in writer._aggregates(streams[stream])]
    first = writer._owned_all(streams, layout, {w["name"]: writer.OUTLINE_SEARCH for w in layout["views"]}, reserved,
                              view_boxes=False)
    halves = {}
    for w in layout["views"]:          # as writer.plan_layout: the search box from the first outline, then again
        if w.get("position"):
            box = writer._outline(w, first.get(w["name"], []))
            if box:
                x, y = w["position"]
                halves[w["name"]] = (max(writer.DEFAULT_HALF[0], x - box[0] + writer.SEARCH_ROOM, box[2] - x + writer.SEARCH_ROOM),
                                     max(writer.DEFAULT_HALF[1], y - box[1] + writer.SEARCH_ROOM, box[3] - y + writer.SEARCH_ROOM))
    owned = writer._owned_all(streams, layout, halves, reserved)
    return writer._outline(v, owned.get(name, []))


def notes_for(raw, layout, captions):
    """[(text, (x, y), sheet)] for addnote.add_note: one per {view name: caption text}."""
    if not captions:
        return []
    if not ENABLED:
        raise CaptionRefused("captions are not saved yet")
    out = []
    for name, text in sorted(captions.items()):
        v = next((v for v in layout["views"] if v["name"] == name), None)
        if v is None:
            raise CaptionRefused("view %s is not in the drawing" % name)
        box = outline(raw, layout, name)
        if box is None:
            raise CaptionRefused("the outline of view %s was not found, so its caption cannot be placed" % name)
        out.append((text, ((box[0] + box[2]) / 2, box[1] - GAP), v.get("sheet")))
    return out
