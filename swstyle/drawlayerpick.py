# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: with a center mark, centerline or other cosmetic line picked on the sheet, the Layer toolbar's list
shows that line's layer and a pick there puts only that line on the chosen layer; Layer Properties > Move does
the same. Before this, picking such a line picked its view as a whole: the list showed the view's layer and the
pick moved the whole view (all its lines and annotations' look) to the layer. A model edge picked on its own
(which has no layer in SolidWorks) no longer moves its view either.

Off by default until the PC check passes: Preferences parameter "LayerPickLines" (Mod/FreeWorks/Drawings) = True.

drawpmparts keeps a cosmetic line's layer in its view's SWLayerTags ("tag|layer", layer_cosmetic); this module
only routes the Layer toolbar and the dialog's Move to it. install() (drawannot calls it when it loads) wraps
LayerBar.items(), drawpmparts.apply_layer and LayerDialog.move.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "LayerPickLines"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


class Lines:
    """The cosmetic lines picked in one view, standing in for that view in the Layer toolbar's item list."""

    def __init__(self, view, tags):
        self.view, self.tags = view, list(tags)
        self.Document = view.Document

    @property
    def SWLayer(self):
        from . import drawpmparts as PP
        for t in list(getattr(self.view, "SWLayerTags", []) or []):
            tag, _sep, name = t.partition("|")
            if tag in self.tags:
                return name
        return PP.NONE_LAYER

    def isDerivedFrom(self, kind):
        return False


def _tag(view, sub):
    try:
        ce = view.getCosmeticEdgeBySelection(sub)
        return ce.Tag if ce is not None else None
    except Exception:
        return None


def picked_items(fallback):
    """The Layer toolbar's items: a view with only lines picked in it gives its cosmetic lines (Lines), or nothing
    when none of them is one; a view picked as a whole, or an annotation, stays as it was (fallback's list)."""
    import FreeCADGui as Gui
    subs = {}
    try:
        for s in Gui.Selection.getSelectionEx():
            names = [n for n in (s.SubElementNames or ()) if n]
            if names:
                subs[s.Object.Name] = names
    except Exception as error:
        _fw_log("drawlayerpick selection", error)
    out = []
    for o in fallback:
        names = subs.get(getattr(o, "Name", ""), [])
        if not names or not o.isDerivedFrom("TechDraw::DrawViewPart"):
            out.append(o)
            continue
        tags = [t for t in (_tag(o, n) for n in names if n.startswith("Edge")) if t]
        if tags:
            out.append(Lines(o, tags))
    return out


def install(PP):
    """Routes drawpmparts' Layer toolbar and Layers dialog Move through picked_items."""
    if getattr(PP, "_fw_layer_lines", False):
        return
    bar = PP.LayerBar
    items0 = bar.items
    apply0 = PP.apply_layer
    move0 = PP.LayerDialog.move

    def items(self, _items0=items0):
        got = _items0(self)
        if not enabled():
            return got
        try:
            return picked_items(got)
        except Exception as error:
            _fw_log("drawlayerpick items", error)
            return got

    def apply_layer(obj, name=None, *rest, **named):
        if isinstance(obj, Lines):
            for t in obj.tags:
                PP.layer_cosmetic(obj.view, t, name)
            return None
        return apply0(obj, name, *rest, **named)

    def move(self, _move0=move0):
        if not enabled():
            return _move0(self)
        r = self.table.currentRow()
        if r < 0:
            return None
        self.save()
        name = self.table.item(r, 1).text()
        import FreeCADGui as Gui
        sel = [o for o in Gui.Selection.getSelection() if o.isDerivedFrom("TechDraw::DrawView")]
        for o in picked_items(sel):
            PP.apply_layer(o, name)
        self.doc.recompute()
        return None
    bar.items = items
    PP.apply_layer = apply_layer
    PP.LayerDialog.move = move
    PP._fw_layer_lines = True
