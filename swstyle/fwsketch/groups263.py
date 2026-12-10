# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD 26.3 sketch Group and Text relations (the native Text tool's letters, a sketch group).

They tie any number of entities (more than First/Second/Third show), and a Text one also carries its text and font.
Python shows the full list only in the relation's saved form (Content: ElementIds / ElementPositions, MetaData), so
it is read from there. Move/Copy Entities carries a group with the copy when every entity of it is copied (the
copy's letters stay one text, as the original's). Switch: Mod/FreeWorks SketchGroupCarry (default off until the PC
check on 26.3). Before 26.3 there are no such relations and nothing here acts."""
import re

import FreeCAD as App

TYPES = ("Group", "Text")
FW = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
SWITCH = "SketchGroupCarry"


def carry_on():
    try:
        return App.ParamGet(FW).GetBool(SWITCH, False)
    except Exception:
        return False


def is_group(c):
    return getattr(c, "Type", "") in TYPES


def _content(c):
    try:
        return c.Content
    except Exception:
        return ""


def _attr(xml, name):
    m = re.search(r'\b%s="([^"]*)"' % name, xml)
    return m.group(1) if m else None


def elements(c):
    """[(geo, pos)] of every entity the relation ties (a group's whole list; First..Third for others)."""
    xml = _content(c) if is_group(c) else ""
    ids, pos = _attr(xml, "ElementIds"), _attr(xml, "ElementPositions")
    if ids:
        g = [int(x) for x in ids.split()]
        p = [int(x) for x in (pos or "").split()] or [0] * len(g)
        return [(a, b) for a, b in zip(g, p + [0] * (len(g) - len(p))) if a != -2000]
    out = []
    for geo, at in ((c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos)):
        if geo is None or geo <= -2000:
            break
        out.append((geo, at))
    return out


def refs(c):
    """The entity ids the relation ties (all of a group's)."""
    return [g for g, _p in elements(c) if g is not None and g > -2000]


def _remap_xml(xml, mapping):
    def one(m):
        return '%s="%d"' % (m.group(1), mapping.get(int(m.group(2)), int(m.group(2))))
    xml = re.sub(r'\b(First|Second|Third)="(-?\d+)"', one, xml)

    def many(m):
        return 'ElementIds="%s"' % " ".join(str(mapping.get(int(x), int(x))) for x in m.group(1).split())
    return re.sub(r'\bElementIds="([^"]*)"', many, xml)


def restored(c, mapping):
    """c rebuilt from its saved form with the entity ids mapped (keeps text, font, side, visibility); None if not."""
    import io
    import zipfile
    import Sketcher
    try:
        src = zipfile.ZipFile(io.BytesIO(bytes(c.dumpContent())))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename.endswith(".xml"):
                    data = _remap_xml(data.decode("utf-8"), mapping).encode("utf-8")
                out.writestr(info.filename, data)
        new = Sketcher.Constraint()
        new.restoreContent(bytearray(buf.getvalue()))
        new.Name = ""
        return new
    except Exception:
        return None


def carry(c, mapping):
    """A copy of the Group/Text relation c on the copied entities (mapping: original id -> copy id), or None when
    not all of its entities were copied (a group is never split) or it cannot be made."""
    if not is_group(c):
        return None
    els = elements(c)
    if not els or any(g not in mapping for g, _p in els if g > -2000) or any(g <= -2000 for g, _p in els):
        return None
    import Sketcher
    xml = _content(c)
    new = restored(c, mapping)
    if new is not None and new.Type == c.Type and refs(new) == [mapping[g] for g, _p in els]:
        return new
    flat = []
    for g, p in els:
        flat += [mapping[g], p]
    try:
        if c.Type == "Group":
            return Sketcher.Constraint("Group", flat)
        import json
        meta = {}
        try:
            meta = json.loads(_attr(xml, "MetaData").replace("&quot;", '"').replace("&amp;", "&") or "{}")
        except Exception:
            meta = {}
        return Sketcher.Constraint("Text", flat, str(meta.get("text", "")), str(meta.get("font", "")),
                                   bool(meta.get("isTextHeight", True)))
    except Exception:
        return None
