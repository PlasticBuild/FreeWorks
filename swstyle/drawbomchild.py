# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: Child component display when used as subassembly (Show / Hide / Promote).

In SolidWorks an assembly configuration's Configuration Properties have, under Bill of Materials Options, "Child
component display when used as subassembly": Show (the default: a BOM lists the subassembly and its parts as its
BOM type says), Hide (the subassembly is listed as one item, like a part, in every BOM type: its parts are not
listed) or Promote (the subassembly is not listed: its parts are listed in its place, a level up, as if they were
in the parent assembly). Here there was no such option: every subassembly was always listed as Show.

On:
- an assembly's Configuration Properties / Add Configuration PM has the three choices under Bill of Materials
  Options (SWConfigChildShow / SWConfigChildHide / SWConfigChildPromote), kept per configuration in the
  assembly's document (Meta "FreeWorks:CfgChildDisplay:<configuration>", carried with a rename or delete as the
  configuration's other extras are);
- drawing and assembly BOMs (drawtables.bom_items) follow the choice of each subassembly in the configuration it
  is used in: Hide lists it as one item in every BOM type (Top-level only, Parts only, Indented, Flattened);
  Promote lists its components in its place (Top-level only: as top-level items; Indented: at its level), a
  promoted subassembly's own subassemblies following their own choice.
A BOM with no Hide / Promote subassembly is made exactly as before.

Off by default until the PC check passes: Preferences parameter "BomChildDisplay" (Mod/FreeWorks/Drawings) = True,
read live (off: no controls, BOMs as before; choices already made are kept, not used). install() (drawannot calls
it when it loads) wraps drawtables.bom_items and configmanager.AddPanel's __init__ and accept.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "BomChildDisplay"
KEY = "FreeWorks:CfgChildDisplay:"
MODES = ("Show", "Hide", "Promote")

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


def child_display(doc, config):
    """Show, Hide or Promote for the assembly document doc in configuration config."""
    try:
        meta = dict(doc.Meta or {})
    except Exception:
        return "Show"
    v = meta.get(KEY + (config or "Default"), "")
    return v if v in MODES else "Show"


def set_child_display(doc, config, mode):
    meta = dict(doc.Meta or {})
    k = KEY + (config or "Default")
    if mode == "Show" or mode not in MODES:
        if k not in meta:
            return
        meta.pop(k)
    else:
        if meta.get(k) == mode:
            return
        meta[k] = mode
    doc.Meta = meta


def _is_sub(c):
    return c.TypeId == "Assembly::AssemblyObject" or \
        getattr(getattr(c, "LinkedObject", None), "TypeId", "") == "Assembly::AssemblyObject"


def mode_of(DT, c):
    base = getattr(c, "LinkedObject", None) or c
    try:
        config = DT.configuration(c)
    except Exception:
        config = None
    return child_display(base.Document, config)


def any_special(DT, srcs):
    """True when some subassembly in the models (any depth) is Hide or Promote."""
    seen = set()

    def walk(o):
        if o.TypeId != "Assembly::AssemblyObject" or id(o) in seen:
            return False
        seen.add(id(o))
        for c in o.OutList:
            if _is_sub(c):
                if mode_of(DT, c) != "Show":
                    return True
                if walk(getattr(c, "LinkedObject", None) or c):
                    return True
        return False
    return any(walk(o) for o in srcs)


def bom_items(DT, view, bom_type="Top-level only", grouping=None, filters=None):
    """drawtables.bom_items with each subassembly's Child component display followed."""
    grouping = grouping if grouping is not None else DT.CONFIG_GROUPING[0]
    items, index = [], {}
    view_doc = [None, False]

    def add(obj, depth, assembly=None):
        base = getattr(obj, "LinkedObject", None) or obj
        if getattr(obj, "LinkCopyOnChange", "Disabled") != "Disabled" and \
                getattr(obj, "LinkCopyOnChangeSource", None) is not None:
            base = obj.LinkCopyOnChangeSource
        config = DT.configuration(obj)
        source = base.Document
        key_doc = source.FileName or source.Name
        home = getattr(view_doc[0], "Document", None)
        # Local components in a linked subassembly have one document
        # but distinct identities. Keep repeated instances grouped.
        if (source is home and view_doc[1]) or (assembly is not None and source is assembly.Document):
            name = base.Label
            key_doc = (key_doc, base.Name)
        else:
            name = DT._part_number(source, config, base)
        if grouping == DT.CONFIG_GROUPING[1] or config == "Default":
            ident = key_doc
        elif grouping == DT.CONFIG_GROUPING[2]:
            ident = (name, config)
            name = DT._ident(name, config)
        else:
            ident = (key_doc, config)
            name = DT._ident(name, config)
        key = (ident, depth) if bom_type == "Indented" else ident
        each = DT._bom_quantity(base)
        if key in index:
            items[index[key]][2] += each
            return
        desc = DT._bom_description(base, config)
        index[key] = len(items)
        items.append([name, desc, each, depth, base, config])

    def walk(o, depth, promoted=False):
        if o.TypeId != "Assembly::AssemblyObject":
            add(o, depth)
            return
        for c in o.OutList:
            if c.TypeId in ("Assembly::JointGroup", "Assembly::ViewGroup") or not hasattr(c, "Shape"):
                continue
            if _is_sub(c):
                if DT._suppressed(c):
                    continue
                inner = getattr(c, "LinkedObject", None) or c
                mode = mode_of(DT, c)
                if mode == "Hide":
                    add(c, 0 if bom_type == "Flattened" else depth, o)     # one item, its parts not listed
                    continue
                if mode == "Promote":
                    walk(inner, depth, True)                            # its parts in its place
                    continue
                if bom_type == "Top-level only":
                    add(c, depth, o)
                    continue
                if bom_type == "Indented":
                    add(c, depth, o)
                if bom_type == "Flattened":
                    add(c, 0, o)
                    walk(inner, 0)
                    continue
                walk(inner, depth + 1)
                continue
            if DT._suppressed(c):
                continue
            if DT._not_component(c):
                continue
            try:
                if c.Shape.isNull():
                    continue
            except Exception as error:
                _fw_log("drawbomchild shape", error)
                continue
            add(c, depth, o)
    srcs = list(DT.DV.source_shapes(view))
    view_doc[0] = srcs[0] if srcs else None
    view_doc[1] = len(srcs) > 1 or any(o.TypeId == "Assembly::AssemblyObject" for o in srcs)
    for o in srcs:
        walk(o, 0)
    return DT._filtered(items, filters)


# --------------------------------------------------------------------------- Configuration Properties
def _is_assembly(doc):
    return any(o.TypeId == "Assembly::AssemblyObject" for o in getattr(doc, "Objects", ()))


def _add_controls(panel):
    from PySide import QtWidgets
    box = panel.bom.parentWidget()
    lay = box.layout()
    label = QtWidgets.QLabel("Child component display when used as subassembly:", box)
    label.setWordWrap(True)
    lay.addWidget(label)
    panel._fw_child = QtWidgets.QButtonGroup(box)
    name = panel.editing if panel.editing is not None else None
    now = child_display(panel.doc, name) if name else "Show"
    for mode in MODES:
        b = QtWidgets.QRadioButton(mode, box)
        b.setObjectName("SWConfigChild" + mode)
        b.setChecked(mode == now)
        panel._fw_child.addButton(b)
        lay.addWidget(b)


def chosen(panel):
    b = panel._fw_child.checkedButton() if getattr(panel, "_fw_child", None) is not None else None
    return b.text() if b is not None else None


def install(DA):
    if getattr(DA, "_fw_bom_child", False):
        return
    try:
        from . import drawtables as DT
        items0 = DT.bom_items

        def wrapped(view, bom_type="Top-level only", grouping=DT.CONFIG_GROUPING[0], filters=None, _items0=items0):
            if enabled():
                try:
                    if any_special(DT, list(DT.DV.source_shapes(view))):
                        return bom_items(DT, view, bom_type, grouping, filters)
                except Exception as error:
                    _fw_log("drawbomchild items", error)
            return _items0(view, bom_type, grouping, filters)
        DT.bom_items = wrapped
    except Exception as error:
        _fw_log("drawbomchild tables", error)
    try:
        from . import configmanager as CM
        if "child_display" not in CM.EXTRAS:
            CM.EXTRAS["child_display"] = KEY          # carried with a rename / delete as the other extras
        P = CM.AddPanel
        init0, accept0 = P.__init__, P.accept

        def __init__(self, *a, _init0=init0, **kw):
            _init0(self, *a, **kw)
            self._fw_child = None
            if not enabled() or not _is_assembly(self.doc):
                return
            try:
                _add_controls(self)
            except Exception as error:
                _fw_log("drawbomchild controls", error)

        def accept(self, _accept0=accept0):
            mode = chosen(self)
            name = (self.name.text().strip() or "Default") if mode else None
            ok = _accept0(self)
            if ok and mode:
                try:
                    set_child_display(self.doc, name, mode)
                except Exception as error:
                    _fw_log("drawbomchild save", error)
            return ok
        P.__init__, P.accept = __init__, accept
    except Exception as error:
        _fw_log("drawbomchild config page", error)
    DA._fw_bom_child = True
