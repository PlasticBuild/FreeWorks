# SPDX-License-Identifier: LGPL-2.1-or-later
"""dressheld (0.5.5 follow-up, sweep group A): a Chamfer / Fillet / Draft / Thickness whose edge or face is on a
pattern copy that is gone builds on the rest, like SOLIDWORKS.

Stock FreeCAD fails the whole dress-up when one of its picks is "?" (missing), so everything built on it fails too,
even picks on copies that are still there. SOLIDWORKS builds a fillet on the edges it still finds and shows the
missing ones as a warning. Here the pick guard (persistrefs) still decides which picks are gone (the copy count went
below their copy); this module only keeps those "?" picks OUT of the feature's Base, saved with the feature in
FwHeldRefs ("<position>\\t?Edge18"), so the feature builds on the others. The feature shows the red mark, a tooltip
and a What's Wrong row ("built without ... : the pattern copy is gone").

(0.5.5 reliable edits) The same for an edge or face an earlier edit took away, on no pattern copy: a pocket opened
through the part's side has two uprights left of four, the fillet stays on those two ("built without 2 edges that are
no longer in the model"), and the other two come back with the wall. SOLIDWORKS was measured doing this.

persistrefs reads the feature's Base with the held picks back in their old positions (its memory is kept by position
in that list), so a held pick comes back when its copy does (count back up, Undo) and the others keep their memory.
A change of Base outside the guard that adds or removes picks (a new selection in the dialog) is the user's: the held
picks are dropped then. Switch: Mod/FreeWorks DressUpPartialBuild (default on); env FW_DRESSUP_PARTIAL=0/1.
"""

import FreeCAD as App

PROP = "FwHeldRefs"
_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
_KINDS = ("PartDesign::Chamfer", "PartDesign::Fillet", "PartDesign::Draft", "PartDesign::Thickness")


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD dressheld %s: %s\n" % (site, err))
    except Exception:
        pass


def on():
    import os
    env = os.environ.get("FW_DRESSUP_PARTIAL")
    if env in ("0", "1"):
        return env == "1"
    try:
        return App.ParamGet(_PARAMS).GetBool("DressUpPartialBuild", True)
    except Exception:
        return True


def is_dressup(obj, prop="Base"):
    try:
        if prop != "Base":
            return False
        if obj.TypeId == "PartDesign::FeaturePython":
            # FreeWorks' own Shell: also built on the open faces that are left. By its properties: while a file is
            # being saved it has no Proxy
            return {"MultiFaces", "MultiValues", "Reversed"} <= set(obj.PropertiesList)
        return obj.TypeId in _KINDS
    except Exception:
        return False


def _marks(obj):
    try:
        return list(getattr(obj, PROP, []) or [])
    except Exception:
        return []


def _parse(obj):
    """(target name, kept count, [(position, "?sub")]) or None."""
    tname, kept, held = None, None, []
    for m in _marks(obj):
        a, _t, b = m.partition("\t")
        if a == "#target":
            tname = b
        elif a == "#kept":
            try:
                kept = int(b)
            except ValueError:
                return None
        elif a.isdigit() and b.startswith("?"):
            held.append((int(a), b.split("\t", 1)[0]))
    if tname is None or kept is None or not held:
        return None
    return tname, kept, sorted(held)


def _set(obj, marks):
    try:
        if PROP not in obj.PropertiesList:
            if not marks:
                return
            obj.addProperty("App::PropertyStringList", PROP, "Base",
                            "Edges or faces that are gone from the model: the feature is built without them (FreeWorks)")
            try:
                obj.setEditorMode(PROP, 2)
            except Exception:
                pass
        if list(getattr(obj, PROP)) != list(marks):
            setattr(obj, PROP, list(marks))
    except Exception as err:
        _fw_log("set", err)


def off_held(obj):
    """(review F1) Picks are held but the switch is now off: they must be written back as "?"."""
    return is_dressup(obj) and not on() and _parse(obj) is not None


def held(obj):
    """[(position, "?sub")] held out of obj's Base, or []."""
    p = _parse(obj) if is_dressup(obj) else None
    return p[2] if p else []


def full(obj, target, subs):
    """obj's Base subs with the held picks back in their positions (what persistrefs reads), or subs as they are.
    A Base the user changed (other target, other number of picks) drops the held picks."""
    if not is_dressup(obj):
        return subs
    p = _parse(obj)
    if p is None:
        return subs
    tname, kept, hs = p
    if target is None or target.Name != tname or len(subs) != kept:
        _set(obj, [])           # the user's new selection: nothing held any more
        return subs
    if not on():
        # (review F1) switch off: the held picks go back in as "?" (the guard writes them back and the feature fails
        # visibly, as in stock FreeCAD); never dropped silently
        out = list(subs)
        for pos, s in hs:
            out.insert(min(pos, len(out)), s)
        return out
    out = list(subs)
    for pos, s in hs:
        out.insert(min(pos, len(out)), s)
    return out


def held_recs(obj):
    """{position: the pick guard's copy record (JSON text)} saved with the held picks: after a reopen the guard
    knows the copy again, so the pick comes back when its copy does."""
    out = {}
    for m in _marks(obj):
        a, _t, b = m.partition("\t")
        if a.isdigit() and "\t" in b:
            out[int(a)] = b.split("\t", 1)[1]
    return out


def split(obj, target, subs, recs=None):
    """The subs to write into obj's Base: without the "?" ones when some remain (held, saved); all of them
    otherwise (nothing to build on: it fails as stock FreeCAD does). recs: {position: copy record JSON}."""
    if not is_dressup(obj) or target is None:
        return subs
    if not on():
        _set(obj, [])           # (review F1) switch off: everything written back, "?" included; nothing held
        return subs
    gone = [(i, s) for i, s in enumerate(subs) if s.startswith("?")]
    keep = [s for s in subs if not s.startswith("?")]
    if not gone or not keep:
        _set(obj, [])
        return subs
    recs = recs or {}
    _set(obj, ["#target\t%s" % target.Name, "#kept\t%d" % len(keep)] +
         [("%d\t%s\t%s" % (i, s, recs[i])) if recs.get(i) else ("%d\t%s" % (i, s)) for i, s in gone])
    return keep


def renamed(obj, names):
    """obj's Base went from one step to another as it is ({old name: new name}): the held picks stay held."""
    p = _parse(obj)
    if p is not None and p[0] in names:
        _set(obj, ["#target\t%s" % names[p[0]] if m.startswith("#target\t") else m for m in _marks(obj)])


def text(obj):
    hs = held(obj)
    if not hs:
        return ""
    from . import persistrefs
    recs = {i: r for i, r in held_recs(obj).items() if not persistrefs.copy_is_there(obj.Document, r)}
    copy = [s.lstrip("?") for i, s in hs if i in recs]
    gone = [s.lstrip("?") for i, s in hs if i not in recs]
    out = []
    if copy:
        out.append("built without %s: the pattern copy %s on is gone" % (
            ", ".join(copy), "they were" if len(copy) > 1 else "it was"))
    if gone:
        # (0.5.5 reliable edits) SOLIDWORKS builds the rest and warns when an earlier edit takes an edge or face away
        kind = "face" if gone[0].startswith("Face") else "edge"
        out.append("built without %s that %s no longer in the model. Edit the feature to pick again" % (
            "%d %ss" % (len(gone), kind) if len(gone) > 1 else "1 %s" % kind, "are" if len(gone) > 1 else "is"))
    return "; ".join(out)


def _patch():
    """The red mark, the tooltip and What's Wrong know a feature built without held picks."""
    try:
        from . import fmtree, whatswrong, rebuilderrors
    except Exception as err:
        _fw_log("patch import", err)
        return
    if not getattr(fmtree._failed, "_fw_dressheld", False):
        def failed(obj, _old=fmtree._failed):
            return _old(obj) or bool(held(obj))
        failed._fw_dressheld = True
        fmtree._failed = failed
    if not getattr(fmtree._any_failed_now, "_fw_dressheld", False):
        def any_failed_now(doc, _old=fmtree._any_failed_now):
            return _old(doc) or any(held(o) for o in doc.Objects if is_dressup(o))
        any_failed_now._fw_dressheld = True
        fmtree._any_failed_now = any_failed_now
    if not getattr(whatswrong.errors, "_fw_dressheld", False):
        def errors(doc, _old=whatswrong.errors):
            found = list(_old(doc))
            have = {o.Name for o, _t in found}
            for obj in doc.Objects:
                if obj.Name not in have and is_dressup(obj) and held(obj):
                    found.append((obj, text(obj)))
            order = {o.Name: i for i, o in enumerate(doc.Objects)}
            found.sort(key=lambda r: order.get(r[0].Name, 0))
            return found
        errors._fw_dressheld = True
        whatswrong.errors = errors
    if not getattr(rebuilderrors.tooltip, "_fw_dressheld", False):
        def tooltip(obj, _old=rebuilderrors.tooltip):
            t = text(obj) if is_dressup(obj) else ""
            return ("Rebuild warning: " + t) if t else _old(obj)
        tooltip._fw_dressheld = True
        rebuilderrors.tooltip = tooltip


def install(gui=True):
    if gui:
        _patch()
