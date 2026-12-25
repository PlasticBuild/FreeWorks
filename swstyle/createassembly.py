# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Insert > Features > Create Assembly.

The solid bodies of a multibody part (the rows of its Solid Bodies folder) are each saved to a
part file of their own, and an assembly is made with every one of them inserted where it sits in
the part, the first one fixed. The PropertyManager lists the bodies with a check box and a file
name each, and the assembly's file, as SolidWorks' Save Bodies PropertyManager does in its
Create Assembly mode.
"""

from . import viewpixel
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import collections
import os
import re

import FreeCAD as App

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
except ImportError:
    Gui = None

TITLE = "Create Assembly"
COMMAND = "SWStyle_CreateAssembly"


def _safe(name):
    return "".join(ch if ch.isalnum() or ch in "-_ .[]()" else "_" for ch in name).strip() or "Body"


def solid_bodies(doc):
    """[(name, solid in global coordinates)] for the part's solid bodies."""
    out = []
    try:
        from . import multibody
        for body in multibody.bodies(doc):
            for name, solid in multibody.solids(body):
                s = solid.copy()
                s.Placement = body.Placement.multiply(s.Placement)
                out.append((name.replace("​", ""), s))
    except Exception:
        out = []
    if not out:
        for obj in doc.Objects:
            shape = getattr(obj, "Shape", None)
            if shape is None or shape.isNull() or not shape.Solids:
                continue
            if obj.TypeId == "PartDesign::Body" or obj.getParentGeoFeatureGroup() is not None:
                continue
            if not getattr(obj.ViewObject, "Visibility", True) if App.GuiUp else False:
                continue
            for i, s in enumerate(shape.Solids):
                out.append((obj.Label if len(shape.Solids) == 1 else "%s[%d]" % (obj.Label, i + 1), s.copy()))
        if not out:
            for body in [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]:
                for i, s in enumerate(body.Shape.Solids):
                    out.append(("%s[%d]" % (body.Label, i + 1) if len(body.Shape.Solids) > 1 else body.Label, s.copy()))
    return out


def body_sources(doc):
    """[(PartDesign Body, solid name, index)] in the order solid_bodies lists them, or [] when it listed other
    objects: what each saved part follows (SolidWorks' Save Bodies makes derived parts, linked to the original)."""
    out = []
    try:
        from . import multibody
        for body in multibody.bodies(doc):
            for i, (name, _solid) in enumerate(multibody.solids(body)):
                out.append((body, name, i))
    except Exception:
        out = []
    return out


def _file_path(folder, name):
    if (not name or name != name.strip() or os.path.basename(name) != name
            or any(c in name for c in "/\\:") or name.endswith(".")):
        raise ValueError("Use a file name without a drive or folder.")
    return os.path.join(folder, name if name.lower().endswith(".fcstd") else name + ".FCStd")


def _require_source(source):
    from . import scratchdoc, multibody
    body, name, index = source
    doc = body.Document
    if (not scratchdoc.is_open(doc) or doc.getObject(body.Name) is not body
            or doc.Temporary or doc.Partial or not doc.FileName or not os.path.isfile(doc.FileName)
            or scratchdoc.pending_first_save(doc) or "Invalid" in body.State):
        raise ValueError("Save the original part under a permanent name before creating linked parts.")
    _one_solid(multibody.solids(body), name, index)


def _one_solid(solids, name, index=None):
    clean = name.replace("\u200b", "")
    matches = [(i, s) for i, (label, s) in enumerate(solids)
               if not clean or label.replace("\u200b", "") == clean]
    if len(matches) != 1 or (index is not None and matches[0][0] != index):
        raise ValueError("Check the linked solid's name and position in the original part.")
    return matches[0][1]


def _prepare(chosen, folder, sources, assembly_path=None):
    from . import parttools
    used, rows = set(), []
    for k, (label, shape) in enumerate(chosen):
        path = _file_path(folder, label)
        parttools._plan_file(path, used)
        source = (sources or {}).get(k)
        if source is not None:
            _require_source(source)
        rows.append((parttools._DerivedPart(label, shape, source), path))
    if not rows:
        raise ValueError("Select at least one body.")
    plan = parttools._plan_file(assembly_path, used) if assembly_path is not None else None
    if plan and plan[1] != ".fcstd":
        raise ValueError("Use a new .FCStd assembly name.")
    return rows, plan


def _open_part(output):
    from . import filecmds, filelock, parttools
    path, stamp = output
    if filecmds._pack_ticket(path, set())[1] != stamp or filelock.held_by_other(path):
        raise OSError("A part changed or is already open. Check %s" % path)
    before = dict(App.listDocuments())
    doc = App.openDocument(path, hidden=True)
    if doc.Name in before or any(doc is prior for prior in before.values()):
        raise RuntimeError("FreeCAD returned an existing part. It has been left open.")
    parttools._hidden_owner(doc, doc.Name, path)
    bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    if (len(bodies) != 1 or "Invalid" in bodies[0].State or bodies[0].Shape.isNull()
            or not bodies[0].Shape.Solids or parttools._output_stamp(path) != stamp):
        raise ValueError("The saved part did not reopen as expected. Check %s" % path)
    return doc, bodies[0]


def save_part(solid, path, label, source=None):
    """Write a new derived part and return the freshly opened part and its Body."""
    from . import parttools
    path, suffix, _ = parttools._plan_file(path, set())
    if suffix != ".fcstd":
        raise ValueError("Choose a new .FCStd file.")
    row = parttools._DerivedPart(label, solid, source)
    return _open_part(parttools._save_set([(row, path)])[0])


def save_bodies(chosen, folder, sources=None, *, review=lambda: None):
    """Save parts from the Solid Bodies folder without making an assembly."""
    from . import parttools
    rows, _ = _prepare(chosen, folder, sources)
    return [p for p, _ in parttools._save_set(rows, review=review)]


def _still_it(was, now):
    """A changed body is still the one that was saved: its faces have names in common, or its box takes the same place."""
    from . import bodyrefs
    names = [set((state.split("|") + ["", ""])[2].split(",")) - {""} for state in (was, now)]
    if names[0] & names[1]:
        return True
    (_print, a), (_other, b) = bodyrefs._read(was), bodyrefs._read(now)
    if not a or not b:
        return False
    shared = size = other = 1.0
    for k in range(3):
        shared *= max(0.0, min(a[k + 3], b[k + 3]) - max(a[k], b[k]))
        size *= a[k + 3] - a[k]
        other *= b[k + 3] - b[k]
    return shared > 0.5 * max(size + other - shared, 1e-12)


def _makers(piece):
    """The features (FreeCAD's tags, the same as long as the feature is there) that made the faces of the body, short text."""
    from . import picktrail
    try:
        names = [name if isinstance(name, str) else name[0] for face, name in piece.ElementReverseMap.items()
                 if face.startswith("Face")]
        first = [re.search(r";:H-?([0-9a-f]+)", picktrail.expand(piece.Hasher, name)) for name in names]
        found = {tag.group(1) for tag in first if tag}
    except Exception as _fw_err:
        _fw_log("createassembly.py:makers", _fw_err)
        return ""
    return ",".join(sorted(found))


def _known(pieces):
    """What the stock keeps of the bodies: bodyrefs' text, and the features that made each one."""
    from . import bodyrefs
    return ["%s|%s" % (state, _makers(piece)) for state, piece in zip(bodyrefs.states(pieces), pieces)]


def _relatives(known, index, pieces):
    """(places in known, places in pieces) of the bodies that the same features made as the one with this index: only this one
    and its piece as a rule, more for the halves of a cut, the copies of a pattern and bodies joined into one. ([index], [])
    when it is gone, None when the names do not tell (an imported body)."""
    was = [set((state.split("|") + [""] * 3)[3].split(",")) - {""} for state in known]
    now = [set(_makers(piece).split(",")) - {""} for piece in pieces]
    if not was[index] or not all(now):
        return None
    on = collections.Counter(tag for one in was + now for tag in one)       # a cut through several leaves its faces on all

    def nearest(one):
        alike = [sum(1.0 / on[tag] for tag in one & other) for other in now]
        return [i for i, much in enumerate(alike) if much > 0.0 and much > max(alike) - 1e-9]
    mine = nearest(was[index])
    return [k for k, one in enumerate(was) if k == index or set(nearest(one)) & set(mine)], mine


def find_solid(stock, body, solids):
    """The place in solids of the body this part was made from, or None when it is gone.

    A solid is named after the last feature that changed it, so the name alone lost it with the first fillet put on it.
    The stock keeps what all bodies were like (Known) when it last followed, and bodyrefs knows them again."""
    from . import bodyrefs
    pieces = [solid for _name, solid in solids]
    known = list(getattr(stock, "Known", None) or [])
    index = stock.Index
    if not known:                               # a file from before: the name as it was then, else the shape it has
        try:
            only = _one_solid(solids, stock.SolidName)
            return next(i for i, solid in enumerate(pieces) if solid is only)
        except ValueError:
            if stock.Shape.isNull():
                return None
            shape = stock.Shape.copy()
            shape.Placement = body.Placement.inverse().multiply(shape.Placement)
            known, index = bodyrefs.states([shape]), 0
    if not 0 <= index < len(known):
        return None
    own = _relatives(known, index, pieces)
    if own is not None:
        some, there = own
        if not there:
            return None
        if len(some) == len(there) == 1:
            return there[0]
        now = bodyrefs.match([known[i] for i in some], [pieces[i] for i in there])[0][some.index(index)]
        if now is None:
            return None
        # fewer than there were: this one can be the half or the copy that is gone
        return there[now] if len(some) <= len(there) or _still_it(known[index], bodyrefs.states([pieces[there[now]]])[0]) else None
    now = bodyrefs.match(known, pieces)[0][index]
    return now if now is not None and _still_it(known[index], bodyrefs.states([pieces[now]])[0]) else None


def out_of_date(stock):
    """The original part is not what it was when the stock last read it."""
    from . import bodyrefs, multibody
    body = source_of(stock)
    if body is None or stock.BreakLink:
        return False
    solids = list(multibody.solids(body))
    known = list(getattr(stock, "Known", None) or [])
    if known:
        return bodyrefs.short(known) != bodyrefs.texts([solid for _name, solid in solids])
    index = find_solid(stock, body, solids)
    if index is None or stock.Shape.isNull():
        return True
    shape = stock.Shape.copy()
    shape.Placement = body.Placement.inverse().multiply(shape.Placement)
    return not multibody._same_print(multibody._print(shape), multibody._print(solids[index][1]))


class LinkedStock:
    """FeaturePython proxy that keeps Stock linked to one solid in a source body."""

    def __init__(self, obj):
        self._add_properties(obj)
        obj.Proxy = self

    @staticmethod
    def _add_properties(obj):
        properties = (
            ("App::PropertyXLink", "Source", "The body this stock follows"),
            ("App::PropertyString", "SolidName", "The solid body's name in the source part"),
            ("App::PropertyInteger", "Index", "The solid's place in the source body"),
            ("App::PropertyBool", "BreakLink", "Break link: keep the shape as last read"),
            ("App::PropertyString", "SourceDocument", "The source part (while it is not saved, for Source)"),
            ("App::PropertyString", "SourceBody", "The source body's name in that part"),
            ("App::PropertyStringList", "Known", "All bodies of the source part when this one was last read"),
        )
        for type_id, name, tip in properties:
            if name not in obj.PropertiesList:
                obj.addProperty(type_id, name, "Linked Stock", tip)
        obj.setEditorMode("Known", 2)

    def execute(self, obj):
        body = source_of(obj)
        if getattr(obj, "BreakLink", False) or body is None:
            return
        from . import multibody
        try:
            solids = list(multibody.solids(body))
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: linked stock could not read %s (%s)\n" % (body.Label, error))
            return
        index = find_solid(obj, body, solids)
        if index is None:
            raise RuntimeError("The body this part was made from is gone in %s. The part keeps the shape it had. Bring the "
                               "body back there, or save it as a part again." % body.Document.Label)
        name, found = solids[index]
        known = _known([solid for _name, solid in solids])
        if obj.Index != index:
            obj.Index = index
        if obj.SolidName and obj.SolidName != name:
            obj.SolidName = name
        if list(obj.Known) != known:
            obj.Known = known
        shape = found.copy()
        shape.Placement = body.Placement.multiply(found.Placement)
        obj.Shape = shape
        obj.Placement = shape.Placement     # a Part feature puts its own Placement on the shape after execute

    def dumps(self):
        return None

    def loads(self, state):
        return None

    def onDocumentRestored(self, obj):
        self._add_properties(obj)
        watch_sources()
        try:
            from . import asmgen
            asmgen.after_load(obj.Document.Name, _opened)       # once the original is read too
        except Exception as _fw_err:
            _fw_log("createassembly.py:opened", _fw_err)


def _bind_stock(stock, body, required=False):
    """An unsaved link may follow only the exact pair that created it in this session."""
    from . import scratchdoc
    src, dst = body.Document, stock.Document
    if (src is dst or not scratchdoc.is_open(src) or not scratchdoc.is_open(dst)
            or src.getObject(body.Name) is not body or dst.getObject(stock.Name) is not stock):
        raise ValueError("Review the documents used by the linked stock.")
    stock.SourceDocument = src.Name
    stock.SourceBody = body.Name
    stock.Proxy._pending = None if required else (dst, stock.Name, src, body.Name, body)
    if (src.FileName and dst.FileName and not scratchdoc.pending_first_save(src)
            and not scratchdoc.pending_first_save(dst)):
        stock.Source = body
        if stock.Source is body:
            stock.Proxy._pending = None
            return
    if required:
        raise ValueError("FreeCAD could not attach the original part to the new file.")


def source_of(stock):
    """A persisted external reference or an exact live pair. Never resolve stored names alone."""
    body = getattr(stock, "Source", None)
    if body is not None:
        return body
    pending = getattr(stock.Proxy, "_pending", None)
    if pending is None:
        return None
    dst, key, src, name, body = pending
    live = App.listDocuments()
    if (not any(d is dst for d in live.values()) or not any(d is src for d in live.values())
            or dst.getObject(key) is not stock or src.getObject(name) is not body
            or stock.SourceDocument != src.Name or stock.SourceBody != name):
        stock.Proxy._pending = None
        return None
    return body


def _connect_after_save(stock, pending, source_path, owner_path):
    """Leave an attached link for review and explicit Save. Never save from a save callback."""
    try:
        from . import filecmds, filelock, scratchdoc
        dst, key, src, _, body = pending
        if (not scratchdoc.is_open(src) or not scratchdoc.is_open(dst)
                or dst.getObject(key) is not stock or stock.Proxy._pending is not pending
                or stock.Source is not None or stock.BreakLink or source_of(stock) is not body
                or src.FileName != source_path or dst.FileName != owner_path
                or not os.path.isfile(source_path) or not os.path.isfile(owner_path)
                or os.path.samefile(source_path, owner_path)
                or scratchdoc.pending_first_save(src) or scratchdoc.pending_first_save(dst)
                or App.getActiveTransaction() is not None or filecmds.is_read_only(dst)
                or filelock.held_by_other(owner_path)):
            return
        for doc in (src, dst):
            if (doc.Partial or doc.Temporary or getattr(doc, "Restoring", False)
                    or getattr(doc, "Recomputing", False) or doc.HasPendingTransaction
                    or (hasattr(doc, "getBookedTransactionID") and doc.getBookedTransactionID())):
                return
        gui = Gui.getDocument(dst)
        if gui is None or gui.getInEdit() or gui.activeView() is None:
            return
        stock.Source = body
        if (scratchdoc.is_open(dst) and dst.getObject(key) is stock and stock.Source is body):
            stock.Proxy._pending = None
            gui.Modified = True
            App.Console.PrintWarning("FreeCAD: linked stock attached. Review and save %s to keep the link.\n"
                                     % dst.Label)
    except Exception as error:
        _fw_log("createassembly.py:attach stock", error)


def linked_stocks():
    for d in App.listDocuments().values():
        for o in d.Objects:
            if isinstance(getattr(o, "Proxy", None), LinkedStock):
                yield o


def _opened(doc):
    """The original was changed while this part was closed: the part is marked for a rebuild, as when both are open."""
    for stock in doc.Objects:
        try:
            if isinstance(getattr(stock, "Proxy", None), LinkedStock) and out_of_date(stock):
                stock.touch()
        except Exception as _fw_err:
            _fw_log("createassembly.py:out of date", _fw_err)


class _SourceWatch:
    """A rebuild of the source part marks the linked new parts for rebuild (SolidWorks' "needs
    rebuild" on an out-of-date external reference); a save of the source part makes the link a real
    external link."""

    def slotRecomputedDocument(self, doc):
        for st in linked_stocks():
            try:
                body = source_of(st)
                if body is not None and body.Document is doc and not st.BreakLink and st.Document is not doc:
                    st.touch()
            except Exception as _fw_err:
                _fw_log("createassembly.py:191", _fw_err)

    def slotFinishSaveDocument(self, doc, filename):
        # The host also emits this signal for saveCopy, including recovery snapshots.
        if Gui is None or not App.GuiUp:
            return
        try:
            if (not doc.FileName or not filename or os.path.normcase(os.path.abspath(filename))
                    != os.path.normcase(os.path.abspath(doc.FileName))):
                return
            for stock in linked_stocks():
                pending = getattr(stock.Proxy, "_pending", None)
                if pending is None or stock.Source is not None or stock.BreakLink:
                    continue
                dst, _, src, _, body = pending
                if (doc is not src and doc is not dst) or source_of(stock) is not body:
                    continue
                if src.FileName and dst.FileName:
                    QtCore.QTimer.singleShot(0, lambda s=stock, p=pending, sp=src.FileName, dp=dst.FileName:
                                             _connect_after_save(s, p, sp, dp))
        except Exception as error:
            _fw_log("createassembly.py:source save", error)


_watch = []


def watch_sources():
    if not _watch:
        _watch.append(_SourceWatch())
        App.addDocumentObserver(_watch[0])


def insert_into_new_part(solid, label, source=None):
    """Insert into New Part: a new, unsaved part whose first feature is the body (its Stock)."""
    from . import newdoc
    doc = None
    try:
        doc = newdoc.make("Part")
    except Exception:
        doc = None
    if doc is None:
        doc = App.newDocument("Part")
    if source is None:
        stock = doc.addObject("Part::Feature", "Stock")
        stock.Shape = solid
    else:
        # Part::FeaturePython: a Shape of its own and Part's own view (the body's BaseFeature shows it)
        stock = doc.addObject("Part::FeaturePython", "Stock")
        LinkedStock(stock)
        source_body, solid_name, index = source
        _bind_stock(stock, source_body)
        watch_sources()
        stock.SolidName = solid_name or ""
        stock.Index = int(index or 0)
        stock.BreakLink = False
        stock.Shape = solid
        if App.GuiUp:
            stock.ViewObject.Proxy = 0
    stock.Label = "Stock-" + label
    body = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    body = body[0] if body else doc.addObject("PartDesign::Body", "Body")
    body.BaseFeature = stock
    doc.recompute()
    if App.GuiUp:
        try:
            stock.ViewObject.Visibility = False
            Gui.getDocument(doc.Name).ActiveView.viewIsometric()
            viewpixel.fit_active()
        except Exception as _fw_err:
            _fw_log("createassembly.py:278", _fw_err)
    return doc


def create_assembly(doc, chosen, folder, assembly_path, sources=None, *, review=lambda: None):
    """Create a native assembly after all component files have been safely published."""
    from . import asmcore, filecmds, filelock, parttools
    owner, bound = doc.Name, doc.FileName

    def current(full=True):
        if (App.listDocuments().get(owner) is not doc or doc.FileName != bound or doc.Partial
                or doc.HasPendingTransaction or parttools._booking(doc)
                or App.getActiveTransaction() is not None):
            raise ValueError("The source document or its edit changed.")
        if full:
            review()

    current()
    rows, plan = _prepare(chosen, folder, sources, assembly_path)
    path, _, ticket = plan
    outputs = parttools._save_set(rows, review=current)
    current()
    parts = [_open_part(output) for output in outputs]
    if any(App.ActiveDocument is part for part, _ in parts):
        App.setActiveDocument(doc.Name)         # opening a part hidden makes it the active document
    parttools._verify_outputs(outputs)
    current()
    if App.ActiveDocument is not None and App.ActiveDocument is not doc:
        raise ValueError("Review the active document before making an assembly.")
    pending = filecmds._pack_pending(path)
    if filecmds._pack_key(pending) == ticket[0] or os.path.lexists(pending):
        raise ValueError("Could not reserve a separate assembly name.")
    title = os.path.splitext(os.path.basename(path))[0]
    before = dict(App.listDocuments())
    result = App.newDocument(_safe(title).replace(" ", "_").replace(".", "_"))
    name = result.Name
    if name in before or any(result is prior for prior in before.values()) or result.Objects:
        raise RuntimeError("Could not acquire an empty assembly document.")

    def live(expected):
        current(full=False)
        if (App.listDocuments().get(name) is not result or App.ActiveDocument is not result
                or result.Partial or result.Temporary or result.HasPendingTransaction
                or parttools._booking(result) or result.InList
                or filecmds._pack_key(result.FileName) != filecmds._pack_key(expected)):
            raise RuntimeError("The new assembly changed. Check its document and destination.")

    live("")
    from . import scratchdoc
    scratchdoc.match_units(result, doc)
    live("")
    asm = asmcore.make_assembly(result)
    live("")
    if os.path.lexists(pending) or not parttools._save_private(result, pending):
        raise OSError("Could not initialize the working assembly file.")
    live(pending)
    initial = parttools._output_stamp(pending)
    links = []
    for (part, body), (part_path, stamp) in zip(parts, outputs):
        live(pending)
        parttools._hidden_owner(part, part.Name, part_path)
        if part.getObject(body.Name) is not body or parttools._output_stamp(part_path) != stamp:
            raise RuntimeError("A part changed before insertion.")
        link = asmcore.insert(asm, body, App.Placement())
        links.append((link, body))
    result.Label = title
    asm.Label = title
    result.recompute()

    def check():
        current()
        live(pending)
        parttools._verify_outputs(outputs)
        for (part, body), (part_path, _) in zip(parts, outputs):
            parttools._hidden_owner(part, part.Name, part_path)
            if part.getObject(body.Name) is not body or "Invalid" in body.State:
                raise RuntimeError("A component changed. Check %s" % part_path)
        if (result.getObject(asm.Name) is not asm or len(asmcore.components(asm)) != len(links)
                or links[0][0] not in asmcore.grounded(asm)
                or any("Invalid" in o.State for o in result.Objects)
                or any(result.getObject(link.Name) is not link or link.LinkedObject is not body
                       for link, body in links)):
            raise ValueError("The assembly is missing a component or has an invalid feature.")

    check()
    if parttools._output_stamp(pending) != initial or not parttools._save_private(result):
        raise OSError("Could not complete the assembly file.")
    check()
    stamp = parttools._output_stamp(pending)
    if result.isTouched() or (App.GuiUp and Gui.getDocument(result).Modified):
        raise RuntimeError("The assembly has newer edits. Review it before saving.")
    parttools._publish_body(plan, pending, stamp)
    live(pending)
    if parttools._output_stamp(path) != stamp:
        raise OSError("Check the newly published assembly file.")
    result.FileName = path
    live(path)
    filelock.take(result)
    parttools._verify_outputs(outputs + [(path, stamp)])
    return result


def _body_list(doc):
    """Remember actual source objects as well as displayed row numbers."""
    from . import multibody
    owners = {}
    for body in multibody.bodies(doc):
        if not body.Shape.isNull():
            owners[body.Name] = (body, body.Label, body.Shape, tuple(multibody.solids(body)))
    if not owners or not any(pieces for _, _, _, pieces in owners.values()):
        for obj in doc.Objects:
            shape = getattr(obj, "Shape", None)
            if shape is not None and not shape.isNull() and shape.Solids:
                owners[obj.Name] = (obj, obj.Label, shape, ())
    return owners


if Gui is not None:
    class CreateAssemblyPanel:
        def __init__(self, doc, save_only=False, only=None):
            """save_only: SolidWorks' Save Bodies (from the Solid Bodies folder): the assembly is a
            choice (Create Assembly off at first). only: the body names checked at first."""
            self.doc = doc
            self.save_only = save_only
            self.bodies = solid_bodies(doc)
            self._document = doc.Name, doc.FileName
            self._owners = _body_list(doc)
            self._sources = body_sources(doc)
            self._saving = False
            page = QtWidgets.QWidget()
            page.setWindowTitle("Bodies to Save" if not save_only else "Resulting Bodies")
            page.setProperty("swstyle_pm_title", TITLE if not save_only else "Save Bodies")
            page.setProperty("swstyle_pm_icon", "FEATURES_CREATE_ASSEMBLY")
            lay = QtWidgets.QVBoxLayout(page)
            self.table = QtWidgets.QTableWidget(len(self.bodies), 2, page)
            self.table.setObjectName("SWStyle_CreateAssemblyBodies")
            self.table.setHorizontalHeaderLabels(["Body", "File name"])
            self.table.verticalHeader().setVisible(False)
            self.table.horizontalHeader().setStretchLastSection(True)
            part = os.path.splitext(os.path.basename(doc.FileName))[0] if doc.FileName else doc.Label
            for i, (name, _) in enumerate(self.bodies):
                item = QtWidgets.QTableWidgetItem(name)
                item.setFlags((item.flags() | QtCore.Qt.ItemIsUserCheckable) & ~QtCore.Qt.ItemIsEditable)
                item.setCheckState(QtCore.Qt.Checked if only is None or name in only else QtCore.Qt.Unchecked)
                self.table.setItem(i, 0, item)
                self.table.setItem(i, 1, QtWidgets.QTableWidgetItem(_safe("%s-%s" % (part, name))))
            lay.addWidget(self.table)
            select = QtWidgets.QPushButton("Select all", page)
            select.clicked.connect(lambda: self._check_all(True))
            lay.addWidget(select)
            asm_box = QtWidgets.QWidget()
            asm_box.setWindowTitle("Create Assembly")
            form = QtWidgets.QFormLayout(asm_box)
            start = os.path.dirname(doc.FileName) if doc.FileName else App.getUserAppDataDir()
            self.folder = QtWidgets.QLineEdit(start, asm_box)
            self.folder.setObjectName("SWStyle_CreateAssemblyFolder")
            browse = QtWidgets.QPushButton("Browse...", asm_box)
            browse.clicked.connect(self._browse)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(self.folder, 1)
            row.addWidget(browse)
            form.addRow("Folder", row)
            self.assembly = QtWidgets.QLineEdit(_safe(part + "_Assem"), asm_box)
            self.assembly.setObjectName("SWStyle_CreateAssemblyName")
            self.make_asm = QtWidgets.QCheckBox("Create Assembly", asm_box)
            self.make_asm.setObjectName("SWStyle_SaveBodiesCreateAssembly")
            self.make_asm.setChecked(not save_only)
            self.make_asm.toggled.connect(self.assembly.setEnabled)
            self.assembly.setEnabled(not save_only)
            if save_only:
                asm_box.setWindowTitle("Save Bodies")
                form.addRow(self.make_asm)
            else:
                # Create Assembly always makes the assembly: the box was left out of the layout and drew
                # cut off over the Folder row (look audit AO6, features-420)
                self.make_asm.setVisible(False)
            form.addRow("Assembly", self.assembly)
            self.message = QtWidgets.QLabel("", asm_box)
            self.message.setTextFormat(QtCore.Qt.PlainText)
            self.message.setWordWrap(True)
            self.message.setStyleSheet("color: #c00000;")
            form.addRow(self.message)
            self.form = [page, asm_box]
            if not self.bodies:
                self.message.setText("This part has no solid bodies.")

        def _check_all(self, on):
            for i in range(self.table.rowCount()):
                self.table.item(i, 0).setCheckState(QtCore.Qt.Checked if on else QtCore.Qt.Unchecked)

        def _browse(self):
            path = QtWidgets.QFileDialog.getExistingDirectory(Gui.getMainWindow(), "Folder", self.folder.text())
            if path:
                self.folder.setText(path)

        def chosen(self):
            out = []
            for i, (_, solid) in enumerate(self.bodies):
                if self.table.item(i, 0).checkState() == QtCore.Qt.Checked:
                    out.append((self.table.item(i, 1).text().strip() or self.bodies[i][0], solid))
            return out

        def _choices(self):
            return (self.folder.text(), self.assembly.text(), self.make_asm.isChecked(),
                    tuple((self.table.item(i, 0).checkState(), self.table.item(i, 1).text())
                          for i in range(len(self.bodies))))

        def _check(self, choices):
            name, path = self._document
            doc = self.doc
            if (App.listDocuments().get(name) is not doc or doc.FileName != path
                    or doc.Partial or doc.HasPendingTransaction or self._choices() != choices
                    or not any(page.isVisible() for page in self.form)):
                raise ValueError("Review the original part, choices and active edit.")
            current = _body_list(doc)
            if set(current) != set(self._owners):
                raise ValueError("The body list changed. Reopen the panel.")
            for key, (body, label, shape, pieces) in self._owners.items():
                now, title, actual, solids = current[key]
                if (now is not body or title != label or not shape.isEqual(actual)
                        or len(pieces) != len(solids)
                        or any(a != b or not old.isEqual(new)
                               for (a, old), (b, new) in zip(pieces, solids))):
                    raise ValueError("The original bodies changed. Reopen the panel.")
            sources = body_sources(doc)
            if (len(sources) != len(self._sources)
                    or any(a[0] is not b[0] or a[1:] != b[1:] for a, b in zip(sources, self._sources))):
                raise ValueError("The source list changed. Review the selected solids.")

        def chosen_sources(self):
            if not self._sources:
                return {}
            if len(self._sources) != len(self.bodies):
                raise ValueError("Cannot match the bodies to their sources.")
            picked = [i for i in range(len(self.bodies)) if self.table.item(i, 0).checkState() == QtCore.Qt.Checked]
            return {k: self._sources[i] for k, i in enumerate(picked)}

        def getStandardButtons(self):
            return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

        def accept(self):
            if self._saving:
                return False
            self._saving = True
            try:
                if App.ActiveDocument is not self.doc:
                    raise ValueError("Return to the original part before saving.")
                choices = self._choices()
                self._check(choices)
                chosen = self.chosen()
                folder = self.folder.text().strip()
                sources = self.chosen_sources()
                with_asm = self.make_asm.isChecked()
                if with_asm:
                    path = _file_path(folder, self.assembly.text().strip() or "Assem1")
                    self.result = create_assembly(self.doc, chosen, folder, path, sources,
                                                  review=lambda: self._check(choices))
                else:
                    self.result = save_bodies(chosen, folder, sources, review=lambda: self._check(choices))
            except Exception as error:
                self.message.setText("Check the selected names and any files already written. %s" % error)
                return False
            finally:
                self._saving = False
            if any(page.isVisible() for page in self.form):
                Gui.Control.closeDialog()
            if with_asm and App.ActiveDocument is self.result:
                try:
                    Gui.getDocument(self.result).ActiveView.viewIsometric()
                    viewpixel.fit_active()
                except Exception as error:
                    _fw_log("createassembly.py:fit", error)
            return True

        def reject(self):
            if self._saving:
                return False
            Gui.Control.closeDialog()
            return True

    class Command:
        def GetResources(self):
            return {"MenuText": TITLE, "Pixmap": "Geoassembly",     # asmpkg349: FreeCAD 1.1's own name for it
                    "ToolTip": "Saves the part's bodies as parts and makes an assembly of them."}

        def IsActive(self):
            return App.ActiveDocument is not None and not Gui.Control.activeDialog()

        def Activated(self):
            Gui.Control.showDialog(CreateAssemblyPanel(App.ActiveDocument))


def register():
    if Gui is None:
        return
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, Command())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added (%s)\n" % (TITLE, error))
