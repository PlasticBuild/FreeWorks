# SPDX-License-Identifier: LGPL-2.1-or-later
"""What FreeCAD leaves out of a component's own colour.

A component's own look in an assembly is its OverrideMaterial and ShapeAppearance (linkmat). FreeCAD draws two things
of it differently from SolidWorks:

- Only the diffuse colour is replaced. The sides turned away from the light take their colour from the ambient colour,
  which stays the part's: a red component had grey shaded sides, a black one looked grey all over. A node in the
  component's own picture gives those sides the same share of the new colour as a coloured part has (appearance.shadow).
- A subassembly (Assembly::AssemblyLink) has both properties but draws neither: a colour or Change Transparency on it
  showed nothing. Its look is handed on to the components in it, which are links of this document and do draw it.
  One of them can have a look of its own here (Change Transparency on it in the tree). It is kept in the part's hidden
  property OwnLook while the subassembly's look lies over it, and comes back when that goes off: also after a tool has
  faded the subassembly for a moment.

Both follow every change of the two properties: the Appearance page, Undo, a tool that fades a component for a moment.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import json

import FreeCAD as App

from . import linkmat

SUB = "Assembly::AssemblyLink"
NODE = "FwComponentShade"
PROPS = ("OverrideMaterial", linkmat.NEW, linkmat.OLD)
KEPT = "OwnLook"                # on a part's view: the look it had when its subassembly's was laid over it (JSON), else ""
STAND_IN = (0.8, 0.8, 0.8)      # what the fading tools write for a component whose source has no colour: a subassembly


def _shade_node(root):
    for i in range(root.getNumChildren()):
        child = root.getChild(i)
        if child is not None and child.getName().getString() == NODE:
            return child
    return None


def shade(vp):
    """The shaded sides of a component in its own colour's tone (or the part's again)."""
    root = vp.RootNode
    if root is None:
        return
    node = _shade_node(root)
    material = linkmat.get(vp) if vp.OverrideMaterial else None
    if material is None:
        if node is not None:
            root.removeChild(node)
        return
    from . import appearance
    share = appearance.shadow()
    if node is None:
        from pivy import coin
        node = coin.SoMaterial()
        node.setName(NODE)
        node.setOverride(True)
        for field in (node.diffuseColor, node.specularColor, node.emissiveColor, node.shininess, node.transparency):
            field.setIgnored(True)
        node.ambientColor.setValue(*(c * share for c in material.DiffuseColor[:3]))
        root.insertChild(node, 0)
    else:
        node.ambientColor.setValue(*(c * share for c in material.DiffuseColor[:3]))


def _colour_below(link):
    """The colour a component of a subassembly shows by itself: its own in the subassembly's file, else its part's."""
    obj = link
    for _ in range(20):
        below = getattr(obj, "LinkedObject", None)
        if below is None:
            break
        obj = below
        vp = obj.ViewObject
        if getattr(vp, "OverrideMaterial", False):
            return tuple(linkmat.get(vp).DiffuseColor[:3])
    return tuple((getattr(obj.ViewObject, "ShapeColor", None) or STAND_IN)[:3])


def _parts_colour(comp, material):
    """The look only fades the subassembly: every part in it keeps its colour."""
    from . import asmappearance
    return asmappearance.own(comp) is None \
        and all(abs(a - b) < 0.001 for a, b in zip(material.DiffuseColor[:3], STAND_IN))


def _own_look(see):
    """What a part of a subassembly looks like by itself in this document: [red, green, blue, transparency], or None."""
    text = getattr(see, KEPT, "")
    if text:
        return json.loads(text)[0]
    if not see.OverrideMaterial:
        return None
    material = linkmat.get(see)
    return list(material.DiffuseColor[:3]) + [material.Transparency]


def _keep(see, look):
    """Remembers the part's own look before the subassembly's covers it."""
    if KEPT not in see.PropertiesList:
        see.addProperty("App::PropertyString", KEPT, "FreeCAD", "The look of its own, under the subassembly's")
        see.setEditorMode(KEPT, 2)
    setattr(see, KEPT, json.dumps([look]))


def _give_back(see):
    """The subassembly's look is off: the part's own again. One it never covered is left alone."""
    if not getattr(see, KEPT, ""):
        return
    look = _own_look(see)
    setattr(see, KEPT, "")
    if look is not None:
        material = linkmat.get(see)
        material.DiffuseColor, material.Transparency = tuple(look[:3]), look[3]
        linkmat.put(see, material)
    see.OverrideMaterial = look is not None


def hand_on(comp):
    """The subassembly's look on the components in it. A subassembly in it hands it on again by its own change."""
    from . import asmcore as ac
    vp = comp.ViewObject
    on = bool(vp.OverrideMaterial)
    material = linkmat.get(vp) if on else None
    own_colours = on and _parts_colour(comp, material)
    for part in ac.sub_components(comp):
        see = part.ViewObject
        if see is None or not hasattr(see, "OverrideMaterial"):
            continue
        if not on:
            _give_back(see)
            continue
        look, mine = linkmat.get(vp), _own_look(see)
        if not getattr(see, KEPT, ""):
            _keep(see, mine)
        if own_colours and mine is not None:
            look.DiffuseColor = tuple(mine[:3])
        elif own_colours and part.TypeId != SUB:
            look.DiffuseColor = _colour_below(part)
        linkmat.put(see, look)
        see.OverrideMaterial = True


def _changed(vp, prop):
    if prop not in PROPS or not hasattr(vp, "OverrideMaterial"):
        return
    comp = vp.Object
    if comp.TypeId != SUB:
        shade(vp)
    elif not comp.Document.Restoring and not comp.Document.Transacting:     # Undo and a file bring the parts' own back
        hand_on(comp)


class _Rebuilt:
    def slotRecomputedObject(self, obj):
        # a subassembly takes up the changes of its file: a component new in it has no look yet
        if obj.TypeId == SUB and getattr(obj.ViewObject, "OverrideMaterial", False):
            try:
                hand_on(obj)
            except Exception as _fw_err:
                _fw_log("complook.py:rebuilt", _fw_err)


def after_open(doc):
    """A file saved before this: its coloured subassemblies show their colour, without counting as changed."""
    import FreeCADGui as Gui
    subs, view = [], Gui.getDocument(doc.Name)
    for obj in doc.Objects:
        vp = obj.ViewObject
        if vp is not None and getattr(vp, "OverrideMaterial", False):
            if obj.TypeId == SUB:
                subs.append(obj)
            else:
                shade(vp)
    if subs:
        was = view.Modified
        for obj in subs:
            hand_on(obj)
        if not was:
            view.Modified = False


_observer = []


def install():
    if _observer:
        return
    from . import restorehook, viewwatch
    _observer.append(_Rebuilt())
    App.addDocumentObserver(_observer[0])
    viewwatch.listen(_changed)
    restorehook.on_restored(after_open)
