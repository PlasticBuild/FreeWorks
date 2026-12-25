# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' referenced configuration per component: two instances of one part can show two of
its configurations at the same time (Component Properties > Referenced configuration, the
context toolbar's configuration list, Configure Component, Insert Components' configuration).

An instance that shows the part's active configuration links the part itself. An instance that
shows another one links a copy FreeCAD keeps of the part (App::Link copy on change, Tracking: an
edit of the part reaches the copy). The part's top object gets an FwConfiguration property marked
CopyOnChange, so the link carries the configuration name; the copy's configuration table shows it.
The copy and its group stay out of the FeatureManager tree, and the part's name, BOM item,
Open Part and same-part checks use the part itself (source())."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import re

import FreeCAD as App

PROP = "FwConfiguration"
FIRST = "Default"                   # the only configuration of a part or assembly without a table
SHOWN = "FwConfigurationShown"      # the configuration an instance that links the part itself showed as the file was saved
MOST = 200                          # features copied at most when a part's window shows another configuration: about 6 seconds
_BUSY = []
_BEFORE = {}                        # document name: the configuration it showed before it was switched
_WAS = {}                           # (document name, ID): what an instance showed as it last linked the part itself


def has_copy(link):
    return getattr(link, "LinkCopyOnChange", "Disabled") not in ("Disabled", 0) \
        and getattr(link, "LinkCopyOnChangeSource", None) is not None


def _holder(comp):
    """The link that has the instance's configuration: with an assembly hole or cut in it, that is not its own one."""
    from . import asmcutcfg
    return asmcutcfg.holder(comp) or comp


def is_copy(comp):
    return has_copy(_holder(comp))


def source(comp):
    """The part object an instance stands for (the part itself, not the copy it may link)."""
    from . import asmcutcfg
    link = _holder(comp)
    if has_copy(link):
        return link.LinkCopyOnChangeSource
    return asmcutcfg.part(comp) or getattr(comp, "LinkedObject", None)


def _table(doc):
    try:
        from . import configmanager as cm
        return cm.table(doc)
    except Exception as _fw_err:
        _fw_log("asmcfginst.py:48", _fw_err)
        return None


def is_subassembly(comp):
    return getattr(comp, "TypeId", "") == "Assembly::AssemblyLink"


def configuration(comp):
    """The configuration this instance shows."""
    link = _holder(comp)
    if (has_copy(link) or is_subassembly(comp)) and getattr(link, PROP, ""):
        return getattr(link, PROP)
    src = source(comp)
    t = _table(src.Document) if src is not None else None
    return (t.active() if t is not None else None) or "Default"


def configuration_of_part(src):
    t = _table(src.Document)
    return t.active() if t is not None else None


def names(comp):
    src = source(comp)
    t = _table(src.Document) if src is not None else None
    return list(t.names()) if t is not None else ["Default"]


def _copy_sheet(comp):
    group = getattr(comp, "LinkCopyOnChangeGroup", None)
    for obj in (getattr(group, "ElementList", None) or []):
        if obj.TypeId == "Spreadsheet::Sheet" and "Configuration" in obj.PropertiesList:
            return obj
    return None


def _hide_group(comp):
    group = getattr(comp, "LinkCopyOnChangeGroup", None)
    if group is None or not App.GuiUp:
        return
    try:
        from . import asmhome
        for each in [group] + list(group.ElementList):
            if each.ViewObject.ShowInTree:      # (set again it would stand in an open step)
                each.ViewObject.ShowInTree = False
        shown = comp.getLinkedObject(False)
        inside = set() if shown is None or shown.Document is not group.Document else set(shown.OutListRecursive)
        for obj in group.ElementList:
            # what a Part container holds is seen through the component: hidden here, the component had no body left
            part = asmhome.part_of(obj) if obj in inside and shown.TypeId == "App::Part" else None
            seen = part is not None and bool(part.ViewObject.Visibility)
            # a Body draws its visible features, not itself: with all of them hidden there was nothing to see, and the one
            # that the part's window shows can lie before the features that only this configuration has
            body = obj.getParentGeoFeatureGroup() if obj.isDerivedFrom("PartDesign::Feature") else None
            if body is not None and body.TypeId == "PartDesign::Body":
                seen = body.Tip is obj
            if obj.ViewObject.Visibility != seen:
                waits = "Touched" in obj.State
                obj.ViewObject.Visibility = seen
                if not waits:
                    obj.purgeTouched()          # a Body is marked by it, and an export would ask to be started again
    except Exception as _fw_err:
        _fw_log("asmcfginst.py:87", _fw_err)


def _revert(comp):
    free(_holder(comp))


def show(link, name):
    """A link of its own (a component without a cut, or the holder of one with a cut) shows the part's configuration name."""
    src = source(link)
    if name == configuration_of_part(src):
        if has_copy(link):
            free(link)
    else:
        _make_copy(link, src, name)
        if reapply(link):
            rebuild_copy(link)


def another(asm, comp, placement=None):
    """A new component of what comp stands for, in the configuration that comp shows. (With comp.LinkedObject the two
    shared comp's own copy of the part: the new one was empty as soon as that copy was made anew.)"""
    from . import asmcore as ac
    new = ac.insert(asm, source(comp), placement)
    name = configuration(comp)
    if name != configuration(new):
        if is_subassembly(new):
            _set_sub(new, name, False)
        elif name in names(new):
            show(new, name)
    return new


def free(comp, remove=True):
    """The link shows the part itself again. Without remove its copy stays in the file, linked by nothing."""
    src = comp.LinkCopyOnChangeSource if has_copy(comp) else comp.LinkedObject
    group = getattr(comp, "LinkCopyOnChangeGroup", None)
    comp.LinkCopyOnChange = "Disabled"
    if src is not None and comp.LinkedObject is not src:
        comp.LinkedObject = src
    if getattr(comp, PROP, ""):
        setattr(comp, PROP, "")
    if group is not None and remove:
        doc = group.Document
        for obj in reversed(list(group.ElementList)):
            try:
                doc.removeObject(obj.Name)
            except Exception as _fw_err:
                _fw_log("asmcfginst.py:102", _fw_err)
        try:
            doc.removeObject(group.Name)
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:106", _fw_err)


def _sub_hidden(t, sub_comp, name):
    """A subassembly's component is left out in its configuration name (suppressed or hidden there)."""
    from . import configs
    for alias in (configs.alias_of(sub_comp, configs.COMP, t=t), configs.alias_of(sub_comp, "Hide_", t=t)):
        try:
            v = configs.cell_value(t, alias, name)
        except Exception:
            v = None
        if v is not None and v.strip() in ("1", "1.0"):
            return True
    return False


def _apply_sub(comp, t, name):
    """The instance's own rows (the subassembly link's children) shown as configuration name has
    them; the subassembly document itself is not changed. A component suppressed in this assembly stays out: it came back
    into view and into the mass with every change of the configuration. True when something changed."""
    from . import asmcomp, asmsubcut
    changed = False
    for child in getattr(comp, "Group", None) or []:
        sub_comp = asmsubcut.component(child)       # (one that an assembly cut goes through links its cut body)
        if sub_comp is None:
            continue
        want = not _sub_hidden(t, sub_comp, name) and not asmcomp.is_suppressed(child)
        if bool(child.Visibility) != want:
            child.Visibility = want
            # (without the mark it stayed away when it was set to resolved in the subassembly's file later)
            asmcomp.mark_inside(child, not want and asmcomp._suppressed_inside(child, comp))
            changed = True
    return changed


def _set_sub(comp, name, recompute):
    sub_asm = getattr(comp, "LinkedObject", None)
    t = _table(sub_asm.Document) if sub_asm is not None else None
    if t is None or name not in t.names():
        return False
    if PROP not in comp.PropertiesList:
        comp.addProperty("App::PropertyString", PROP, "FreeCAD", "The configuration this subassembly instance shows")
    setattr(comp, PROP, "" if name == t.active() else name)
    _apply_sub(comp, t, name)
    if recompute:
        comp.Document.recompute()
    return True


def _make_copy(comp, src, name):
    if PROP not in src.PropertiesList:
        src.addProperty("App::PropertyString", PROP, "FreeCAD",
                        "The configuration an assembly instance of this part shows")
        src.setPropertyStatus(PROP, "CopyOnChange")
    if not has_copy(comp):
        comp.LinkCopyOnChange = "Tracking"
    if getattr(comp, PROP, None) == name and _copy_sheet(comp) is None:
        setattr(comp, PROP, "")                 # the copy is made on a change of the value
    setattr(comp, PROP, name)
    _hide_group(comp)


def set_configuration(comp, name, recompute=True):
    """This instance shows the part's configuration name (only this instance). True when it does."""
    if is_subassembly(comp):
        return _set_sub(comp, name, recompute)
    src = source(comp)
    t = _table(src.Document) if src is not None else None
    if t is None or name not in t.names():
        return False
    from . import asmcutcfg
    doc = comp.Document
    link = asmcutcfg.holder(comp, make=name != t.active()) or comp
    if name == t.active():
        for each in (comp, link, asmcutcfg.owner(comp)):
            _WAS.pop((doc.Name, each.ID), None)
        if has_copy(link):
            free(link)                          # the part itself shows it: link the part again
            _mates_look(doc)
    else:
        _make_copy(link, src, name)
        if reapply(link):
            rebuild_copy(link)
            _mates_look(doc)
    try:        # asmpkg376: patterns with Synchronize configuration: their instances follow this seed
        from . import asmcpattern
        asmcpattern.seed_configuration_changed(comp)
    except Exception as _fw_err:
        _fw_log("asmcfginst.py:pattern sync", _fw_err)
    if recompute:
        doc.recompute()
    return True


def _mended(comp):
    """FreeCAD's Redo of a switch brings the copy back and takes it for the part it was made from; the next rebuild
    then found no such configuration in it, and the component was empty. False when the part is not known."""
    if comp.LinkCopyOnChangeSource is not comp.getLinkedObject(False):
        return True
    copy = comp.LinkCopyOnChangeSource
    file, name = _FROM.get((copy.Document.Name, copy.ID), ("", ""))
    part = App.getDocument(file).getObject(name) if file in App.listDocuments() else None
    if part is None:
        from . import asmhome
        part = asmhome.part_of(copy)        # (by the file's Uid: one saved from it, Make Independent, has the same)
    if part is None:
        return False
    comp.LinkCopyOnChangeSource = part
    comp.LinkCopyOnChangeTouched = False        # it is as it was made
    return True


def rebuild_copy(comp):
    """Rebuild the copy alone. FreeCAD makes it with the part's active configuration, and its features know their edges
    and faces by number only until they are rebuilt: with another configuration set before that, a fillet went to the
    edge that has the number there."""
    group = getattr(comp, "LinkCopyOnChangeGroup", None)
    objs = list(getattr(group, "ElementList", None) or [])
    if any("Touched" in o.State for o in objs):
        comp.Document.recompute(objs)
        comp.touch()        # a body in a Part container changes without a word to the assembly, which was not solved


def _mates_look(doc):
    """The mates on an instance find their picks on what it shows now before the assembly is solved with it: FreeCAD
    would go by the numbers, and a part whose mate is lost would go to another face first. The same in the open
    assemblies that have this one as a subassembly."""
    from . import asmcore, asmfeature, asmpersist
    for d in [doc] + _above(doc):
        try:
            asm = asmcore.assembly_of(d)
            if asm is not None:
                asmfeature.follow(asm)      # a cut is made again first, in what its part is now: its mates go along
                asmpersist.keep(asm)
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:mates", _fw_err)


def _above(doc):
    """The open documents whose assembly has this one's in it, at any depth."""
    from . import asmcore
    asm, found = asmcore.assembly_of(doc), []
    for obj in asm.InListRecursive if asm is not None else ():
        if obj.Document is not doc and obj.Document not in found and not getattr(obj.Document, "Restoring", False):
            found.append(obj.Document)
    return found


def reapply(comp):
    """The copy's table shows the instance's configuration again (FreeCAD remakes the copy when the
    part changes, with the part's active configuration). True when it changed something."""
    if is_subassembly(comp):
        sub_asm = getattr(comp, "LinkedObject", None)
        t = _table(sub_asm.Document) if sub_asm is not None else None
        if t is None:
            return False
        return _apply_sub(comp, t, getattr(comp, PROP, "") or t.active())
    if not has_copy(comp):
        return False
    want = getattr(comp, PROP, "")
    sheet = _copy_sheet(comp)
    if not want or sheet is None or not _mended(comp):
        return False
    from . import asmhome
    asmhome.of(comp.getLinkedObject(False))     # which part it is a copy of, as long as that can be told
    if want not in names(comp):
        # cfg130: the part's configuration was deleted: the instance kept its name and its old size. As
        # SolidWorks, it shows the part's active configuration and says so
        src = source(comp)
        App.Console.PrintWarning("FreeCAD: %s: configuration \"%s\" of %s no longer exists; it shows \"%s\".\n"
                                 % (comp.Label, want, src.Document.Label if src is not None else "the part",
                                    names(comp)[0] if src is None else (configuration_of_part(src) or "Default")))
        setattr(comp, PROP, "")
        _revert(comp)
        return True
    if sheet.Configuration == want:
        return False
    rebuild_copy(comp)
    try:
        sheet.Configuration = want
    except Exception:
        return False
    _hide_group(comp)
    return True


# ---------------------------------------------------------------- the part's own window shows another configuration
def _plain(comp):
    """The object of another file that an instance of its own links itself, None for anything else: a row inside a
    subassembly belongs to the subassembly, and an instance with a configuration of its own knows it."""
    if getattr(comp, PROP, "") or not (is_subassembly(comp) or comp.TypeId == "App::Link" and not is_copy(comp)) or \
            _holder(comp) is not comp:          # (a component with a cut: its holder is one of these links itself)
        return None
    top = source(comp)
    if top is None or top.Document is comp.Document or top.TypeId == "App::Link" \
            or any(is_subassembly(holder) for holder in comp.InList):
        return None
    return top


def _live(part):
    """The instances in other open documents that link part (a document) itself and have no configuration of their own. (The
    part's InList has not got them all: after Undo a link is missing there.)"""
    from . import asmcore
    return [comp for doc in App.listDocuments().values() if doc is not part and asmcore.assembly_of(doc) is not None
            for comp in doc.Objects if (comp.TypeId == "App::Link" or is_subassembly(comp))
            and getattr(_plain(comp), "Document", None) is part]


def _named(part):
    """The instances in other open documents that have a configuration of part (a document) of their own."""
    return [comp for doc in App.listDocuments().values() if doc is not part for comp in instances(doc)
            if getattr(source(comp), "Document", None) is part]


def _switched(name):
    """An instance refers to a configuration by its name: when the part's window shows another one, it keeps its own."""
    before, doc = _BEFORE.pop(name, None), App.listDocuments().get(name)
    t = _table(doc) if doc is not None else None
    if t is None or not before or t.active() == before or before not in t.names():
        return
    from . import asmcutcfg
    live = _live(doc)
    docs = []                               # their copies are made anew when the part changes
    for comp in _named(doc):
        if getattr(comp, PROP) == t.active():       # the part itself shows it now: no copy to rebuild at every change
            set_configuration(comp, t.active(), recompute=False)
            continue
        for each in {comp, asmcutcfg.owner(comp)}:
            _WAS.setdefault((comp.Document.Name, each.ID), before)  # Undo can make it link the part itself again
        if comp.Document not in docs:
            docs.append(comp.Document)
    _keep(live, before, docs)


def _undone(name):
    """Undo took an instance's own configuration away: it shows what it showed then, not what the part shows now."""
    doc = App.listDocuments().get(name)
    for comp in doc.Objects if doc is not None else ():
        was = _WAS.get((name, comp.ID))
        if was and not getattr(comp, PROP, "") and not is_copy(comp):
            if was in names(comp) and configuration(comp) != was:
                _keep([comp], was)
            _WAS.pop((name, comp.ID), None)


def _keep(comps, name, docs=()):
    docs, by_doc = list(docs), {}
    for comp in comps:
        by_doc.setdefault(comp.Document.Name, []).append(comp)
    _BUSY.append(1)
    try:
        for own in by_doc.values():
            doc, links = own[0].Document, [c for c in own if not is_subassembly(c)]
            if sum(_size(c) for c in links) > MOST:
                _tell_many(doc, links, name)
                own = [c for c in own if is_subassembly(c)]
            else:
                _copies(doc, links, name)
            for comp in own:
                if is_subassembly(comp):
                    set_configuration(comp, name, recompute=False)
            if own and doc not in docs:
                docs.append(doc)
        for doc in docs:
            doc.recompute()
            reapply_all(doc)
    finally:
        _BUSY.pop()
    for doc in docs:
        _mates_look(doc)
        doc.recompute()
        _tell_above(doc)


def _size(comp):
    """How many features a copy of its part has."""
    top = source(comp)
    return 1 + len(top.OutListRecursive)


def _copies(doc, comps, name):
    """set_configuration for several instances with two rebuilds in all, not two for each."""
    from . import asmcutcfg
    for comp in comps:
        if asmcutcfg.holder(comp) is not comp:
            _WAS.setdefault((doc.Name, comp.ID), name)      # Undo of the hole makes it link the part itself again
    comps = [asmcutcfg.holder(comp, make=True) for comp in comps]
    for comp in comps:
        _make_copy(comp, source(comp), name)
    for step in range(2):                       # as rebuild_copy: once as FreeCAD made them, once with the configuration
        objs = [o for comp in comps for o in getattr(getattr(comp, "LinkCopyOnChangeGroup", None), "ElementList", None) or []]
        if any("Touched" in o.State for o in objs):
            doc.recompute(objs)
        for comp in comps if step == 0 else ():
            sheet = _copy_sheet(comp)
            if sheet is not None and sheet.Configuration != name:
                sheet.Configuration = name
            comp.LinkCopyOnChangeTouched = False        # made just now
    for comp in comps:
        _hide_group(comp)
        comp.touch()
    if comps:
        _mates_look(doc)


def _tell_many(doc, comps, name):
    """Copies of a large part, or for very many instances, would take minutes: they go along, and the user hears of it."""
    part = source(comps[0]).Document
    text = "%s shows \"%s\" now, and %d component(s) in %s change with it. Show \"%s\" there again to keep them as they were." \
        % (part.Label, configuration(comps[0]), len(comps), doc.Label, name)
    App.Console.PrintWarning("FreeCAD: %s\n" % text)
    try:
        import FreeCADGui as Gui
        Gui.getMainWindow().statusBar().showMessage(text, 15000)
    except Exception as err:
        _fw_log("asmcfginst.py:many", err)


def _remember(doc):
    """Before the file is saved: the part may show another configuration when the assembly opens the next time."""
    for comp in doc.Objects:
        if not (comp.TypeId == "App::Link" or is_subassembly(comp)):
            continue
        top = _plain(comp)
        t = _table(top.Document) if top is not None else None
        name = "" if top is None else (t.active() if t is not None else FIRST)
        if SHOWN not in comp.PropertiesList:
            if not name:
                continue
            comp.addProperty("App::PropertyString", SHOWN, "FreeCAD", "The configuration it showed as the file was saved")
            comp.setPropertyStatus(SHOWN, ["Hidden", "Output", "NoRecompute"])
        if getattr(comp, SHOWN) != name:
            setattr(comp, SHOWN, name)


def _as_saved(doc):
    """The assembly was closed while the part got another configuration to show: the instances keep the one they had."""
    todo = {}
    for comp in doc.Objects:
        name = getattr(comp, SHOWN, "") if SHOWN in comp.PropertiesList else ""
        if name and _plain(comp) is not None and name not in names(comp):
            from . import drawpartcfg
            name = drawpartcfg.now(source(comp).Document, name)     # it has another name now
        if name and _plain(comp) is not None and name in names(comp) and configuration(comp) != name:
            todo.setdefault(name, []).append(comp)
    for name, comps in todo.items():
        _keep(comps, name)


def instances(doc):
    return [o for o in doc.Objects if PROP in o.PropertiesList and getattr(o, PROP, "")
            and ((o.TypeId == "App::Link" and has_copy(o)) or is_subassembly(o))]


def _new_copy(comp):
    """FreeCAD made the copy anew in a rebuild, and that rebuild didn't come to its features any more."""
    if is_subassembly(comp):
        return False
    group = getattr(comp, "LinkCopyOnChangeGroup", None)
    return any("Touched" in o.State and "Invalid" not in o.State and o.isDerivedFrom("PartDesign::Feature")
               for o in getattr(group, "ElementList", None) or ())


def reapply_all(doc):
    changed, first = False, not _BUSY
    _BUSY.append(1)
    try:
        for _turn in range(3):
            again = False
            for comp in instances(doc):
                if reapply(comp) or _new_copy(comp):
                    rebuild_copy(comp)
                    again = True
            if not again:
                break
            changed = True
            if not first:
                break
            _mates_look(doc)
            doc.recompute()     # (makes a copy anew, in the part's own configuration, when Undo brought its part back)
        for comp in instances(doc):
            if is_copy(comp):
                _hide_group(comp)       # made anew, it shows the feature that the part's window shows
    finally:
        _BUSY.pop()
    return changed


def _in_step(doc):
    return doc.HasPendingTransaction or bool(doc.getBookedTransactionID())


def _behind(doc):
    return any(is_copy(comp) and comp.LinkCopyOnChangeTouched for comp in instances(doc))


def _unlisted(comp):
    """No step in the Undo list has to do with the copy: it can be made anew without a step, and Redo stays."""
    return _UNLISTED.get((comp.Document.Name, comp.ID)) == comp.getLinkedObject(False).ID


def _set_unlisted(comp):
    key = (comp.Document.Name, comp.ID)
    _UNLISTED[key] = comp.getLinkedObject(False).ID
    for obj in comp.LinkCopyOnChangeGroup.ElementList if comp.LinkCopyOnChangeGroup else ():
        _PARTS[(key[0], obj.ID)] = key


def _listed(obj, prop):
    """Something of a copy, or the component's link to it, goes into an open step: the copy is no longer unlisted."""
    key = (obj.Document.Name, obj.ID)
    key = _PARTS.get(key, key if prop == "LinkedObject" else None)
    if key in _UNLISTED and obj.Document.HasPendingTransaction and not obj.Document.Transacting:
        del _UNLISTED[key]


def _to_renew(comp):
    """Will the next rebuild make the copy anew? Also when the part itself is only rebuilt with it (Undo in a part that is
    edited inside the assembly)."""
    if comp.LinkCopyOnChangeTouched:
        return True
    part = comp.LinkCopyOnChangeSource
    if part.Document is comp.Document:      # a virtual part: the assembly's own file has other things to rebuild as well
        return any("Touched" in o.State for o in [part] + part.OutListRecursive)
    return part.Document.isTouched()


def _in_two_files(doc):
    """Has a change of a part or subassembly been made from this assembly? Undo knows such a step by its place in the list
    (asmsteps, pairedsteps): no step of our own may stand on it."""
    from . import asmcore, asmsteps
    return bool(asmsteps._mark(asmcore.assembly_of(doc)))


def _open_step(doc):
    """FreeCAD writes only the end of a copy's renewal into the Undo list, a step "Delete" with the old copy: Undo
    brought that back beside the new one, and it could not be rebuilt. True when a step of our own was opened."""
    if _in_step(doc) or doc.Transacting or not (doc.UndoCount or doc.RedoCount) or _in_two_files(doc) or not any(
            _to_renew(comp) and not _unlisted(comp) for comp in instances(doc) if is_copy(comp)):
        return False
    doc.openTransaction(STEP)
    return True


def _run(doc, step):
    from . import asmundo
    asmundo.run(doc, step)          # (doc.undo() itself can close FreeCAD in an assembly)


def _close_step(name, number):
    doc = App.listDocuments().get(name)
    if doc is not None and number and doc.getBookedTransactionID() == number:
        doc.commitTransaction()


def catch_up(doc):
    """A component shows its part's changes at once, but its copy for another configuration only after a rebuild of the
    assembly, with nothing said: size and mass were one edit behind. True when there was something to rebuild."""
    if _BUSY or doc is None or doc.RecomputesFrozen or not (_follow_tables(doc) or _behind(doc)):
        return False
    if doc.UndoNames[:1] == [STEP] and not _in_step(doc):
        _BUSY.append(1)         # one such step after a step of the user's is enough
        try:
            _run(doc, doc.undo)
            _BACK.pop(doc.Name, None)
            _out_of_date(doc)
        finally:
            _BUSY.pop()
    step = _open_step(doc)
    try:
        doc.recompute()
        reapply_all(doc)
    finally:
        if step:
            doc.commitTransaction()
    return True


def _catch_up(name):
    doc = App.listDocuments().get(name)
    if doc is not None and App.ActiveDocument is doc:
        import FreeCADGui as Gui
        if _in_step(doc):
            # a copy made anew within an open step would go away with it at Cancel, and the old one come back
            if _behind(doc):
                from PySide import QtCore
                QtCore.QTimer.singleShot(400, lambda: _catch_up(name))
            return
        edited = Gui.getDocument(name).getInEdit()
        if edited is None or type(edited).__name__ == "ViewProviderAssembly":     # (an active assembly is in edit all the time)
            catch_up(doc)


_TABLES = [0]       # how often a part's configuration table was rebuilt or came back by Undo in this session
_LOOKED = {}        # document name -> that count as the copies in it were last compared with their parts' tables


def _table_cells(sheet, names):
    """{(configuration, column's name): cell} of a configuration table."""
    cells = {}
    for cell in sheet.getUsedCells():
        col, row = cell.rstrip("0123456789"), cell[len(cell.rstrip("0123456789")):]
        alias = sheet.getAlias(col + "1")
        if row != "1" and alias:
            name = sheet.getContents("A" + row).lstrip("'")
            if name in names:
                cells[name, alias] = cell
    return cells


def _follow_tables(doc):
    """A size changed for a configuration that the part itself doesn't show: only a cell of the part's table is another
    one, and FreeCAD does not make the copies anew for that. Their tables get it. True when one changed: the copy is
    rebuilt with the next rebuild of doc."""
    if _LOOKED.get(doc.Name) == _TABLES[0] or getattr(doc, "Restoring", False):
        return False
    _LOOKED[doc.Name] = _TABLES[0]
    changed = False
    for comp in instances(doc):
        if not is_copy(comp) or comp.LinkCopyOnChangeTouched:       # (made anew at the next rebuild)
            continue
        mine, t = _copy_sheet(comp), _table(comp.LinkCopyOnChangeSource.Document)
        theirs = t.sheet if t is not None else None
        if mine is None or theirs is None or mine is theirs:
            continue
        there, here = [_table_cells(sheet, t.names()) for sheet in (theirs, mine)]
        for key in set(there) & set(here):
            text = theirs.getContents(there[key])
            if text == mine.getContents(here[key]):
                continue
            if not text.startswith("=") or not re.search(r"[A-Za-z_]\w*\.|<<", text):
                mine.set(here[key], text)
                changed = True
            elif theirs.get(there[key]) != mine.get(here[key]):     # it names objects of the part: made anew
                comp.LinkCopyOnChangeTouched = changed = True
                comp.touch()
                break
    return changed


STEP = "Update Component"
_EDITS = {}     # {document, or (document, object's ID): how often a feature of it, or it, was rebuilt in this session}
_RETURNED = {}  # {document: the IDs of the objects that the Undo or Redo under way has brought back}
_MADE = {}      # {(document, component's ID): {ID of a copy made since its part last changed: _stand then}}
_UNLISTED = {}  # {(document, component's ID): the ID of its copy}, copies that no step in the Undo list knows
_FROM = {}      # {(document, ID of such a copy): (the file, the name of the part it was made from)}
_PARTS = {}     # {(document, ID of an object in such a copy): (document, component's ID)}
_AGAIN = set()  # those whose copy is to be made anew after an Undo, a Redo or a Cancel
_BACK = {}      # {document: "undo", "redo" or "" (Cancel, or several steps at once)}, until _taken_back has looked at it


def _edits(comp):
    part = comp.LinkCopyOnChangeSource
    if part.Document is not comp.Document:
        return _EDITS.get(part.Document.Name, 0)
    # a virtual part: what else is rebuilt in the assembly, its copies too, is no change of it
    return sum(_EDITS.get((part.Document.Name, obj.ID), 0) for obj in [part] + part.OutListRecursive)


def _stand(comp):
    """The part a copy is made from, and how often it was rebuilt. (Make Virtual gives the component another part, and Undo
    of it the old one with the old copy, which is not out of date.)"""
    part = comp.LinkCopyOnChangeSource
    return part.Document.Name, part.ID, _edits(comp)


def _as_deleted(doc):
    """Undo brings a deleted object back marked as changed, though it is as it was. For a virtual part that is not so:
    its copies in other configurations were made anew then, and the ones that Redo knows were gone (FreeCAD closed)."""
    back = _RETURNED.pop(doc.Name, None)
    if not back:
        return
    # (also one with no such copy yet: rebuilt now it would count as changed, and a copy that the next Redo brings back
    # would be made anew, which emptied Redo)
    shown = [getattr(link, "LinkCopyOnChangeSource", None) or link.LinkedObject for link in doc.findObjects("App::Link")]
    parts = {p.ID: p for p in shown if p is not None and p.Document is doc and p.TypeId in ("PartDesign::Body", "App::Part")}
    for part in parts.values():
        for obj in [part] + part.OutListRecursive:
            if obj.ID in back:
                obj.purgeTouched()


def _note(doc):
    """After a rebuild: the copies that show their parts as they are now."""
    if doc.Name in _BACK:
        return          # not sure of any copy before _taken_back
    for comp in instances(doc):
        if is_copy(comp) and not comp.LinkCopyOnChangeTouched:
            key = (doc.Name, comp.ID)
            if not _in_step(doc):
                if not (doc.UndoCount or doc.RedoCount) or key in _UNLISTED and not _unlisted(comp):
                    _set_unlisted(comp)
            elif not _unlisted(comp):
                _UNLISTED.pop(key, None)
            # (Rebuild builds the part again too, as it is: the copy is still right)
            _MADE.setdefault(key, {})[comp.getLinkedObject(False).ID] = _stand(comp)
            if key in _AGAIN:
                # Undo brought back what was remembered of the picks in a copy that had the same names
                from . import persistrefs
                _AGAIN.discard(key)
                for obj in comp.LinkCopyOnChangeGroup.ElementList if comp.LinkCopyOnChangeGroup else ():
                    persistrefs.forget(obj)


def _out_of_date(doc):
    """Marks the copies that were made before their part's last change."""
    for comp in instances(doc):
        made = _MADE.get((doc.Name, comp.ID))
        if made is not None and is_copy(comp) and _mended(comp) and made.get(comp.getLinkedObject(False).ID) != _stand(comp):
            comp.LinkCopyOnChangeTouched = True
            comp.touch()
            _AGAIN.add((doc.Name, comp.ID))


def _taken_back(name):
    """Undo or Cancel took back a step in which a copy had been made anew because its part had changed: the copy from
    before the part's change is there again, and FreeCAD does not know that it is out of date."""
    if name not in _BACK:
        return
    how = _BACK.pop(name, "")
    doc = App.listDocuments().get(name)
    if doc is None:
        return
    if not _in_step(doc):       # our own step goes together with the user's step before it
        if how == "undo" and doc.RedoNames[:1] == [STEP] and doc.UndoCount:
            _run(doc, doc.undo)
        elif how == "redo" and doc.RedoNames[:1] == [STEP]:
            _run(doc, doc.redo)
        _BACK.pop(name, None)
    _out_of_date(doc)
    if doc.RedoNames == [STEP] and not doc.UndoCount and not _in_step(doc):
        doc.clearUndos()        # nothing of the user's is left in the list
    _catch_up(name)


def _table_back(name):
    """Undo or Redo changed a part's table, or brought a copy back with the table it had."""
    doc = App.listDocuments().get(name)
    if doc is not None and not _BUSY and not _in_step(doc) and _follow_tables(doc):
        doc.recompute()
        reapply_all(doc)


class _Observer:
    step = None
    alone = ()          # the copies that a rebuild makes anew without a step

    def slotActivateDocument(self, doc):
        try:
            if not _BUSY and not getattr(doc, "Restoring", False) and instances(doc):
                from PySide import QtCore
                QtCore.QTimer.singleShot(0, lambda n=doc.Name: _catch_up(n))
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:activate", _fw_err)

    def slotRecomputedObject(self, obj):
        if obj.isDerivedFrom("Part::Feature"):
            for key in (obj.Document.Name, (obj.Document.Name, obj.ID)):
                _EDITS[key] = _EDITS.get(key, 0) + 1
        elif obj.TypeId == "Spreadsheet::Sheet" and "Configuration" in obj.PropertiesList:
            _TABLES[0] += 1

    def slotBeforeRecomputeDocument(self, doc):
        _RETURNED.pop(doc.Name, None)
        try:
            if _LOOKED.get(doc.Name) != _TABLES[0]:
                from . import asmcore, asmrebuild
                asm = asmcore.assembly_of(doc)
                for sub in asmrebuild.nested(asm) if asm is not None else ():
                    _follow_tables(sub.Document)        # FreeCAD rebuilds what is touched in there with it
                _follow_tables(doc)
            if not _BUSY and _open_step(doc):
                self.step = doc.Name
            self.alone = [] if _in_step(doc) else [comp.Name for comp in instances(doc) if is_copy(comp)
                                                   and _to_renew(comp) and _unlisted(comp)]
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:before", _fw_err)

    def slotRecomputedDocument(self, doc):
        try:
            comps = instances(doc)
            for comp in comps:
                part, copy = getattr(comp, "LinkCopyOnChangeSource", None), comp.getLinkedObject(False)
                if part is not None and is_copy(comp) and copy is not part:
                    _FROM[(doc.Name, copy.ID)] = (part.Document.Name, part.Name)
            found = not _BUSY and bool(comps)
            alone, self.alone = self.alone, ()
            for comp in instances(doc) if alone and not _in_step(doc) else ():
                if comp.Name in alone and is_copy(comp) and not comp.LinkCopyOnChangeTouched:
                    _set_unlisted(comp)
            if found:
                _note(doc)
        except Exception:
            return
        finally:
            if self.step == doc.Name:
                self.step = None
                from PySide import QtCore       # not yet: FreeCAD deletes the old copy only after this signal
                QtCore.QTimer.singleShot(0, lambda n=doc.Name, k=doc.getBookedTransactionID(): _close_step(n, k))
        if not found:
            return
        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda n=doc.Name: _later(n))
        except Exception:
            reapply_all(doc)

    def slotBeforeChangeObject(self, obj, prop):
        if _UNLISTED:
            _listed(obj, prop)
        if prop != "Configuration" or _BUSY or obj.TypeId != "Spreadsheet::Sheet":
            return
        try:
            doc = obj.Document
            if getattr(doc, "Restoring", False) or doc.Name in _BEFORE or len(App.listDocuments()) < 2:
                return
            _BEFORE[doc.Name] = str(obj.Configuration or "") or FIRST       # (its first table is just being made)
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda n=doc.Name: _switched(n))
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:before", _fw_err)

    def slotStartSaveDocument(self, doc, _path):
        try:
            _remember(doc)
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:save", _fw_err)

    def slotRedoDocument(self, doc, how="redo"):
        _TABLES[0] += 1
        try:
            for comp in instances(doc):
                if is_copy(comp):
                    _mended(comp)
            _as_deleted(doc)
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:redo", _fw_err)
        self._back(doc, how)
        if any(True for _ in instances(doc)):
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda n=doc.Name: _table_back(n))
        if any(key[0] == doc.Name for key in _WAS):
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda n=doc.Name: _undone(n))

    def slotCreatedObject(self, obj):
        if obj.Document.Transacting:
            _RETURNED.setdefault(obj.Document.Name, set()).add(obj.ID)

    def slotUndoDocument(self, doc):
        self.slotRedoDocument(doc, "undo")

    def slotChangedObject(self, obj, prop):
        if prop == "LinkCopyOnChangeTouched" and obj.LinkCopyOnChangeTouched and not obj.Document.Transacting:
            key, part = (obj.Document.Name, obj.ID), obj.LinkCopyOnChangeSource
            _MADE[key] = {copy: stand for copy, stand in _MADE.get(key, {}).items()     # its part has changed
                          if part is not None and stand[:2] != (part.Document.Name, part.ID)}

    def slotAbortTransaction(self, doc):
        try:
            _as_deleted(doc)            # (Cancel brings back what the step deleted)
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:cancel", _fw_err)
        self._back(doc, "")

    def _back(self, doc, how):
        if any(key[0] == doc.Name for key in _MADE):
            if doc.Name not in _BACK:
                from PySide import QtCore
                QtCore.QTimer.singleShot(0, lambda n=doc.Name: _taken_back(n))
            _BACK[doc.Name] = "" if doc.Name in _BACK else how

    def slotDeletedDocument(self, doc):
        for kept in (_MADE, _UNLISTED, _PARTS, _FROM):
            for key in [key for key in kept if key[0] == doc.Name]:
                del kept[key]
        for key in [key for key, (file, _name) in _FROM.items() if file == doc.Name]:
            del _FROM[key]          # (another file opened later can get the same name)

    def slotFinishRestoreDocument(self, doc):
        self.slotRecomputedDocument(doc)

    def slotCreatedDocument(self, doc):
        # FreeCAD 1.1 never calls slotFinishRestoreDocument on Python observers
        try:
            from . import asmgen
            asmgen.after_load(doc.Name, _opened)
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:247", _fw_err)


def _part_again(doc):
    """Files of an older FreeWorks: a copy of a component in another configuration, one of a pattern too, linked that
    one's copy of the part (another()), and nothing once that was made anew. It gets the part and a copy of its own."""
    from . import asmcore, asmcpattern, cleanopen
    asm = asmcore.assembly_of(doc)
    whose = {o.Name: comp for comp in instances(doc) if is_copy(comp)
             for o in getattr(_holder(comp).LinkCopyOnChangeGroup, "ElementList", ())}
    for comp in asmcore.components(asm) if asm is not None and whose else ():
        if comp.TypeId != "App::Link" or has_copy(comp):
            continue
        shown = comp.LinkedObject
        first = getattr(comp, asmcpattern.SEED_PROP, None) if shown is None else \
            whose.get(shown.Name) if shown.Document is doc else None
        if first is None or first is comp or first.TypeId != "App::Link" or source(first) is None:
            continue
        with cleanopen.unchanged(doc):
            comp.LinkedObject = source(first)
            show(comp, configuration(first))


def _opened(doc):
    """A part that was edited while the assembly was closed: the copies for other configurations are made anew."""
    from . import asmhome
    _LOOKED.pop(doc.Name, None)
    try:
        _part_again(doc)
    except Exception as _fw_err:
        _fw_log("asmcfginst.py:part again", _fw_err)
    try:
        _as_saved(doc)
    except Exception as _fw_err:
        _fw_log("asmcfginst.py:as saved", _fw_err)
    try:
        from . import asminsert
        asminsert.shown_again(doc)
    except Exception as _fw_err:
        _fw_log("asmcfginst.py:shown again", _fw_err)
    try:        # files of an older FreeWorks hold copies with everything in them hidden; opening is no edit
        gui = App.GuiUp and __import__("FreeCADGui").getDocument(doc.Name)
        clean = gui and not gui.Modified
        for comp in instances(doc):
            if is_copy(comp):
                _hide_group(comp)
        if clean and gui.Modified:
            gui.Modified = False
    except Exception as _fw_err:
        _fw_log("asmcfginst.py:shown again", _fw_err)
    old = [comp for comp in instances(doc) if is_copy(comp) and asmhome.outdated(comp)]
    if not old:
        _observer.slotRecomputedDocument(doc)
        return
    _BUSY.append(1)
    try:
        for comp in old:
            comp.LinkCopyOnChangeTouched = True
            comp.touch()
        doc.recompute(old)          # the copies alone: they come with the part's active configuration first
        for comp in old:
            reapply(comp)
            rebuild_copy(comp)
        _mates_look(doc)
        doc.recompute()
    finally:
        _BUSY.pop()
    _note(doc)
    _tell_above(doc)


def _tell_above(doc):
    """The assemblies that hold this one as a subassembly, open already with the old copies, follow it."""
    from . import asmcore
    for top in _above(doc):
        try:
            top.recompute()
            holder = asmcore.assembly_of(top)
            if holder is not None:
                asmcore._refresh_mates(holder)
        except Exception as _fw_err:
            _fw_log("asmcfginst.py:above", _fw_err)


def _later(name):
    doc = App.listDocuments().get(name)
    if doc is not None:
        if _follow_tables(doc):
            doc.recompute()
        reapply_all(doc)


def _look_changed(vobj, _prop):
    """How a copy looks is in the open step too (a component's transparency goes through to it)."""
    obj = getattr(vobj, "Object", None) if _UNLISTED else None
    if obj is not None:
        _listed(obj, "")


_observer = None


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
        if App.GuiUp:
            from . import viewwatch
            viewwatch.listen(_look_changed)
