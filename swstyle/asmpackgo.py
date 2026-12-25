# SPDX-License-Identifier: LGPL-2.1-or-later
"""Pack and Go for assemblies (interface's filecmds.PackAndGoDialog, patched here):

- Include suppressed components off: the parts only suppressed components use stay out.
- Include Toolbox components off: the Toolbox parts (toolbox.PROP on their part) stay out.
- The packed assembly points at the packed parts: a part saved under another Save To Name, or into
  another folder (Flatten to single folder, Prefix / Suffix), is what the packed assembly's
  components use, as SolidWorks updates the references it packs. The originals are not changed.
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

import os
import re
import zipfile

import FreeCAD as App

from . import asmcore as ac

_XLINK = re.compile(r'(<XLink(?:Sub)?\b[^>]*?\bfile=")([^"]*)(")')


def _comps_all(asm):
    out = []
    for c in ac.components(asm):
        out.append(c)
        if ac.is_subassembly(c):
            sub = getattr(c, "LinkedObject", None)
            if sub is not None and sub.TypeId == "Assembly::AssemblyObject":
                out += _comps_all(sub)
    return out


def _doc_of(comp):
    try:
        return comp.LinkedObject.Document
    except Exception:
        return None


def _is_toolbox_doc(doc):
    try:
        from . import toolbox
        return any(hasattr(o, toolbox.PROP) for o in doc.Objects)
    except Exception:
        return False


def left_out(docs, include_suppressed=True, include_toolbox=True):
    """The documents Pack and Go leaves out for those two check boxes."""
    from . import asmcomp
    out = set()
    if not docs:
        return out
    used, suppressed_only = {}, set()
    for d in docs:
        asm = ac.assembly_of(d)
        if asm is None:
            continue
        for c in _comps_all(asm):
            pd = _doc_of(c)
            if pd is None:
                continue
            sup = False
            try:
                sup = asmcomp.is_suppressed(c)
            except Exception as _fw_err:
                _fw_log("asmpackgo.py:78", _fw_err)
            used.setdefault(pd.Name, []).append(sup)
    for name, sups in used.items():
        if all(sups):
            suppressed_only.add(name)
    for d in docs[1:]:
        if not include_suppressed and d.Name in suppressed_only:
            out.add(d.Name)
        if not include_toolbox and _is_toolbox_doc(d):
            out.add(d.Name)
    return out


def _packed_stamp(path):
    """Do not replace a link, directory or another writer's revision."""
    import stat
    item = os.lstat(path)
    if (not stat.S_ISREG(item.st_mode) or item.st_nlink > 1 or
            getattr(item, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise OSError("Choose a regular file for the packed copy.")
    return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns


def _link_bindings(xml):
    """Index LinkedObject properties and lists of links (a drawing view's XSource) by the XLink start byte."""
    from xml.parsers import expat
    parser = expat.ParserCreate()
    stack = []
    places = []                 # how many children each open element has had
    bindings = {}

    def reject_doctype(*args):
        raise ValueError("Unexpected document type in the saved assembly.")

    def start(tag, attrs):
        if (tag in ("XLink", "XLinkSub") and attrs.get("file") and attrs.get("name")
                and [t for t, _ in stack[-4:]] == ["ObjectData", "Object", "Properties", "Property"]
                and stack[-1][1] == "LinkedObject" and stack[-3][1]):
            bindings[parser.CurrentByteIndex] = (stack[-3][1], attrs["name"])
        elif (tag in ("XLink", "XLinkSub") and attrs.get("name")
                and [t for t, _ in stack[-5:]] == ["ObjectData", "Object", "Properties", "Property", "XLinkSubList"]
                and stack[-2][1] and stack[-4][1]):
            bindings[parser.CurrentByteIndex] = (stack[-4][1], attrs["name"], stack[-2][1], places[-1])
        if places:
            places[-1] += 1
        places.append(0)
        stack.append((tag, attrs.get("name")))

    def end(tag):
        stack.pop()
        places.pop()

    parser.StartDoctypeDeclHandler = reject_doctype
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.Parse(xml, True)
    return bindings


def _link_source(owner, binding):
    """Labels and target object names alone need not be unique across part files."""
    from . import scratchdoc
    if not binding or not scratchdoc.is_open(owner):
        return None
    if len(binding) == 4:
        return _listed_source(owner, *binding)
    name, linked_name = binding
    link = owner.getObject(name)
    if (link is None or link.Document is not owner
            or link.TypeId not in ("App::Link", "Assembly::AssemblyLink")):
        return None
    target = link.LinkedObject
    if isinstance(target, tuple) and target:
        target = target[0]
    if getattr(target, "Name", None) != linked_name:
        return None
    child = target.Document
    if child is None or child is owner or not scratchdoc.is_open(child):
        return None
    return child.FileName or None


def _listed_source(owner, name, linked_name, prop, place):
    """The file of the object at this place in a list of links, else None."""
    from . import scratchdoc
    value = getattr(owner.getObject(name), prop, None)
    if not isinstance(value, (list, tuple)) or place >= len(value):
        return None
    target = value[place]
    if isinstance(target, (list, tuple)) and target:
        target = target[0]
    child = getattr(target, "Document", None)
    if getattr(target, "Name", None) != linked_name or child is owner or not scratchdoc.is_open(child):
        return None
    return child.FileName or None


def rebase_copy(doc, path):
    """A copy of doc written into another folder: its links lead to the files the open document uses.
    FreeCAD 26.3 writes every link as it stood from the document's first folder, so a copied drawing opened
    with empty views and a copied assembly without its parts. Returns the changed links."""
    import sys
    from . import saveas
    files = [r.FileName for r in saveas.referenced_documents(doc) if r.FileName]
    if not files:
        return []
    origins = [os.path.dirname(os.path.abspath(doc.FileName))] if doc.FileName else []
    saved = getattr(sys.modules.get(__package__ + ".asmpm"), "_SAVED_LINKS", {}).get(doc.Name)
    if saved and saved[0] is doc:
        origins += saved[2]                     # saved into another folder before: the links still start there
    return _live_relink(path, doc, {f: f for f in files}, origins)


def _rewrite_links(path, transform, *, owner=None):
    """Rewrite only Document.xml. Keep an untouched original until the new archive closes."""
    import copy
    import html
    import shutil
    import tempfile
    from xml.parsers import expat

    bindings = None
    last_char = last_byte = 0

    def source_at(match):
        nonlocal bindings, last_char, last_byte
        # Pay for an XML index only when two live files fit the saved path.
        if bindings is None:
            bindings = _link_bindings(xml)
        # Expat gives byte positions, while the regex traverses decoded text.
        last_byte += len(text[last_char:match.start()].encode("utf-8"))
        last_char = match.start()
        return _link_source(owner, bindings.get(last_byte))

    def replace(match):
        raw = html.unescape(match.group(2))
        if raw and owner is not None:
            value = transform(raw, lambda: source_at(match))
        else:
            value = transform(raw) if raw else raw
        if value == raw:
            return match.group(0)
        escaped = html.escape(value, quote=True)
        return match.group(1) + escaped + match.group(3)

    stamp = _packed_stamp(path)
    pending = None
    try:
        with zipfile.ZipFile(path) as source:
            if source.namelist().count("Document.xml") != 1:
                raise ValueError("Expected one Document.xml in the model.")
            xml = source.read("Document.xml")
            text = xml.decode("utf-8")
            updated = _XLINK.sub(replace, text).encode("utf-8")
            if updated == xml:
                return
            # Refuse a malformed rewrite before changing a working document.
            expat.ParserCreate().Parse(updated, True)
            with tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(path)),
                                             prefix=".fw-links-", delete=False) as stream:
                pending = stream.name
                with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as out:
                    out.comment = source.comment
                    for info in source.infolist():
                        record = copy.copy(info)
                        if info.filename == "Document.xml":
                            out.writestr(record, updated)
                        else:
                            with source.open(info) as src, out.open(record, "w") as dst:
                                shutil.copyfileobj(src, dst, 1024 * 1024)
            shutil.copymode(path, pending)
        if _packed_stamp(path) != stamp:
            raise OSError("The model changed while its references were being updated.")
        os.replace(pending, path)
        pending = None
    finally:
        if pending:
            try:
                os.unlink(pending)
            except OSError as error:
                _fw_log("asmpackgo.py:temporary links", error)


def _live_relink(path, owner, mapping, origins, here=None):
    """Resolve saved links against both the new folder and all known origins.
    here: the folder the links start from, when it is not the file's own; "" writes full paths."""
    def key(filename):
        return os.path.normcase(os.path.normpath(filename))

    if here is None:
        here = os.path.dirname(os.path.abspath(path))
    folders = tuple(dict.fromkeys((here, *origins)))
    routes = {key(src): os.path.abspath(dst) for src, dst in mapping.items()
              if src != "__src_dir__"}
    destinations = {key(dst): dst for dst in routes.values()}
    changed = []

    def fix(rel, lookup):
        current = key(os.path.join(here, rel))
        hits = {current} if current in destinations else set()
        for base in folders:
            target = routes.get(key(os.path.join(base, rel)))
            if target:
                hits.add(key(target))
        if not hits:
            return rel
        if len(hits) == 1:
            chosen = next(iter(hits))
        else:
            # A stale relative path can still point to another real component.
            # Bind this exact XML property to the live owner before committing.
            source = lookup()
            bound = key(source) if source else None
            choices = {bound} if bound in hits else set()
            if bound in routes and key(routes[bound]) in hits:
                choices.add(key(routes[bound]))
            if len(choices) != 1:
                raise OSError("Ambiguous assembly link. Check the component location for %s." % rel)
            chosen = next(iter(choices))
        try:
            value = os.path.relpath(destinations[chosen], here) if here else destinations[chosen]
        except ValueError:
            value = destinations[chosen]    # separate Windows drives
        value = value.replace("\\", "/")
        if value == rel:
            return rel
        changed.append((rel, value))
        return value

    _rewrite_links(path, fix, owner=owner)
    return changed


def relink(path, mapping, *, owner=None):
    """The packed file at path: each XLink to an old file (absolute, from the source folder) points
    at its packed copy (relative to path's folder). mapping: {old absolute path: new absolute path};
    src_dir: the source document's folder (old relative links are read from there)."""
    old_dir = mapping.get("__src_dir__", os.path.dirname(path))
    if owner is not None:
        return _live_relink(path, owner, mapping, (old_dir,))
    new_dir = os.path.dirname(path)
    changed = []

    def fix(rel):
        if os.path.isabs(rel):
            tries = [os.path.normpath(rel)]
        else:   # saveCopy already rewrote it from the new file's folder; older ones are from the source folder
            tries = [os.path.normpath(os.path.join(d, rel)) for d in (new_dir, old_dir)]
        if any(os.path.normpath(str(v)) == tries[0] for k, v in mapping.items() if k != "__src_dir__"):
            return rel   # already on a packed copy (relative to this file)
        new = next((mapping[t] for t in tries if t in mapping), None)
        if new is None:
            return rel   # not packed: left as it is (Pack and Go's dialog decides how it is written)
        value = os.path.relpath(new, new_dir).replace("\\", "/")
        if value != rel:
            changed.append((rel, value))
        return value

    _rewrite_links(path, fix)
    return changed


def fix_saved_links(doc, path):
    """FreeCAD 1.1 writes a subassembly's link (Assembly::AssemblyLink.LinkedObject) with the relative
    path it had when it was set: saved into another folder (Save As, a new assembly's first Save from
    its holding file) the file points at "../../Sub.FCStd", which is not there, and opening it from
    elsewhere asks for the missing file. The saved file's links that do not resolve are pointed at the
    open document of that name. Returns the [(old, new)] paths changed."""
    if not path or not path.lower().endswith(".fcstd"):
        return []
    if not any(o.TypeId == "Assembly::AssemblyLink" for o in doc.Objects):
        return []
    here = os.path.dirname(os.path.abspath(path))
    by_name = {}
    for obj in doc.Objects:
        if obj.TypeId not in ("Assembly::AssemblyLink", "App::Link"):
            continue
        d = _doc_of(obj)
        if d is not None and d is not doc and d.FileName:
            by_name.setdefault(os.path.basename(d.FileName).lower(), set()).add(os.path.abspath(d.FileName))
    mapping = {"__src_dir__": here}
    try:
        import html
        with zipfile.ZipFile(path) as z:
            xml = z.read("Document.xml").decode("utf-8")
    except Exception:
        return []
    for m in _XLINK.finditer(xml):
        rel = html.unescape(m.group(2))
        if not rel or os.path.isabs(rel):
            continue
        old = os.path.normpath(os.path.join(here, rel))
        if os.path.exists(old):
            continue
        hits = by_name.get(os.path.basename(rel).lower(), [])
        if len(hits) == 1:
            mapping[old] = os.path.normpath(next(iter(hits)))
    if len(mapping) == 1:
        return []
    return relink(path, mapping)


class _SaveWatch:
    def slotFinishSaveDocument(self, doc, path):
        try:
            changed = fix_saved_links(doc, path)
            if changed:
                App.Console.PrintLog("FreeCAD: %s: links set to their files: %s\n" % (doc.Label, changed))
        except Exception as error:
            _fw_log("asmpackgo.py:save links", error)


_SAVE_WATCH = []


def install():
    if not _SAVE_WATCH:
        _SAVE_WATCH.append(_SaveWatch())
        App.addDocumentObserver(_SAVE_WATCH[0])
    try:
        from . import filecmds
    except Exception:
        return
    cls = getattr(filecmds, "PackAndGoDialog", None)
    if cls is None or getattr(cls, "_fw_asm", False):
        return
    cls._fw_asm = True
    plan0, write0 = cls.plan, cls._write

    def plan(self):
        rows = plan0(self)
        inc = getattr(self, "include", {})
        sup = inc.get("suppressed").isChecked() if inc.get("suppressed") is not None else True
        tb = inc.get("toolbox").isChecked() if inc.get("toolbox") is not None else True
        drop = left_out(list(self.docs), sup, tb)
        return [r for r in rows if r[0] is None or r[0].Name not in drop]

    def _write(self, plan_rows, work):
        written = write0(self, plan_rows, work)
        mapping = {}
        for (d, src, _name, _folder), target in zip(plan_rows, written):
            if d is not None and src:
                mapping[os.path.normpath(src)] = os.path.normpath(target)
        for (d, src, _name, _folder), target in zip(plan_rows, written):
            if not target.lower().endswith(".fcstd"):
                continue                     # a drawing file packed unopened is relinked too
            m = dict(mapping)
            m["__src_dir__"] = os.path.dirname(src) if src else os.path.dirname(target)
            try:
                relink(target, m)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: Pack and Go references: %s\n" % error)
        return written

    cls.plan, cls._write = plan, _write
