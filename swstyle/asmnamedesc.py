# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks 2022 and later: the assembly's top row > Tree Display > Component Name and Description...
opens a dialog that sets what each component row shows, in three parts:

    Primary            ( Secondary )                      < Tertiary >
    o Component Name   [x] Configuration Name             [x] Display State Name
    o Component        [ ] Configuration Description
      Description      [ ] Component Description
    [ ] Do not show Configuration or Display State name if only one exists.
    Name Preview: Part1<1> (Default) <<Default>_Display State 1>

Component Description as the primary text falls back to the component name when the part has no
description. The dialog replaces Tree Display's separate Show Component Configuration Names, Show
Display State Names and Component Name and Description ticks (SolidWorks dropped them for it).

Off by default until the PC check passes: Preferences parameter "ComponentNameDialog" (FreeWorks
params) = True. install() (asmui calls it when it loads) wraps asmui._shown_texts and fmmenu's Tree
Display menu; with the switch off both behave as before.
"""

import FreeCAD as App

PARAM = "ComponentNameDialog"
PRIMARY = "TreeNamePrimary"                     # "Component Name" / "Component Description"
CFG_NAME = "TreeConfigNames"                    # shared with the old tick (default on)
CFG_DESC = "TreeConfigDescriptions"
COMP_DESC = "TreeSecondaryComponentDescription"
STATE = "TreeDisplayStateNames"                 # shared with the old tick (default on)
SINGLE = "TreeHideSingleNames"
PRIMARIES = ("Component Name", "Component Description")
TEXT = "Component Name and Description..."
OLD_ROWS = ("Component Name and Description.", "Show Component Configuration Names", "Show Display State Names")

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _p():
    from . import paths
    return paths.params()


def enabled():
    try:
        return _p().GetBool(PARAM, False)
    except Exception:
        return False


def settings():
    p = _p()
    primary = p.GetString(PRIMARY, PRIMARIES[0])
    return {"primary": primary if primary in PRIMARIES else PRIMARIES[0],
            "cfg_name": p.GetBool(CFG_NAME, True), "cfg_desc": p.GetBool(CFG_DESC, False),
            "comp_desc": p.GetBool(COMP_DESC, False), "state": p.GetBool(STATE, True),
            "single": p.GetBool(SINGLE, False)}


def store(s):
    p = _p()
    p.SetString(PRIMARY, s["primary"])
    p.SetBool(CFG_NAME, bool(s["cfg_name"]))
    p.SetBool(CFG_DESC, bool(s["cfg_desc"]))
    p.SetBool(COMP_DESC, bool(s["comp_desc"]))
    p.SetBool(STATE, bool(s["state"]))
    p.SetBool(SINGLE, bool(s["single"]))
    p.SetBool("TreeComponentDescriptions", False)       # the dialog's Component Description replaces the old tick


# --------------------------------------------------------------------------- texts
def _description(comp):
    try:
        from . import fmtree
        return (fmtree.component_description(comp) or "").strip()
    except Exception as _fw_err:
        _fw_log("asmnamedesc:desc", _fw_err)
        return ""


def _config(comp):
    """(the component's configuration, how many the part has, its description)."""
    names, now = [], None
    try:
        from . import asmmenu
        names, now = asmmenu.config_names(comp)
    except Exception as _fw_err:
        _fw_log("asmnamedesc:cfg", _fw_err)
    now = now or "Default"
    desc = ""
    try:
        from . import asmcfginst, configs
        desc = (configs.properties(asmcfginst.source(comp).Document, now) or {}).get("description") or ""
    except Exception:
        desc = ""
    return now, len(names or []), desc


def parts(name, description, cfg, cfg_count, cfg_desc, state, s):
    """The row's text from its pieces and the settings s."""
    primary = name
    if s["primary"] == "Component Description" and description:
        primary = description
    single = s["single"] and cfg_count <= 1
    second = []
    if s["cfg_name"] and not single:
        second.append(cfg)
    if s["cfg_desc"] and cfg_desc:
        second.append(cfg_desc)
    if s["comp_desc"] and description and primary != description:
        second.append(description)
    text = primary + (" (%s)" % ", ".join(second) if second else "")
    if s["state"] and not single and state:
        text += " <%s>" % state
    return text


def component_text(comp, base, mark="", s=None):
    """base is the row's own text ("(-) Part1<1>"): the instance name kept, the rest as the dialog says."""
    s = s or settings()
    cfg, count, cfg_desc = _config(comp)
    desc = _description(comp)
    name = base + (" " + mark if mark else "")
    if s["primary"] == "Component Description" and desc:
        label = comp.Label
        prefix = base[:-len(label)] if base.endswith(label) else ""        # (-) / (f): the row's own marks
        inst = label[label.rfind("<"):] if label.endswith(">") and "<" in label else ""
        desc = prefix + desc + inst + (" " + mark if mark else "")         # SolidWorks keeps the instance: Foot<3>
    return parts(name, desc, cfg, count, cfg_desc, "<%s>_Display State 1" % cfg, s)


def top_text(asm, s=None):
    s = s or settings()
    doc = asm.Document
    cfg, count, cfg_desc = "Default", 1, ""
    try:
        from . import configmanager, configs
        t = configmanager.table(doc)
        if t is not None:
            cfg = t.active() or cfg
            count = len(t.names())
        cfg_desc = (configs.properties(doc, cfg) or {}).get("description") or ""
    except Exception as _fw_err:
        _fw_log("asmnamedesc:top", _fw_err)
    state = None
    try:
        from . import asmdisplay
        state = asmdisplay.state_of(doc, cfg)
    except Exception as _fw_err:
        _fw_log("asmnamedesc:state", _fw_err)
    top = dict(s, primary=PRIMARIES[0], comp_desc=False)      # the top row is the document's own name
    return parts(doc.Label, "", cfg, count, cfg_desc, state or "Display State-1", top)


# --------------------------------------------------------------------------- dialog
def preview_text(s):
    desc = "Base plate<1>" if s["primary"] == "Component Description" else "Base plate" if s["comp_desc"] else ""
    return parts("Part1<1>", desc,
                 "Default", 2, "Machined" if s["cfg_desc"] else "", "<Default>_Display State 1", dict(s, single=False))


def dialog(parent=None):
    from PySide import QtWidgets
    import FreeCADGui as Gui
    s = settings()
    dlg = QtWidgets.QDialog(parent or Gui.getMainWindow())
    dlg.setObjectName("FW_ComponentNameDescription")
    dlg.setWindowTitle("Component Name and Description")
    lay = QtWidgets.QVBoxLayout(dlg)
    row = QtWidgets.QHBoxLayout()
    lay.addLayout(row)

    g1 = QtWidgets.QGroupBox("Primary")
    v1 = QtWidgets.QVBoxLayout(g1)
    radios = {}
    for name in PRIMARIES:
        r = QtWidgets.QRadioButton(name)
        r.setChecked(s["primary"] == name)
        v1.addWidget(r)
        radios[name] = r
    v1.addStretch(1)
    g2 = QtWidgets.QGroupBox("( Secondary )")
    v2 = QtWidgets.QVBoxLayout(g2)
    boxes = {}
    for key, label in (("cfg_name", "Configuration Name"), ("cfg_desc", "Configuration Description"),
                       ("comp_desc", "Component Description")):
        b = QtWidgets.QCheckBox(label)
        b.setChecked(s[key])
        v2.addWidget(b)
        boxes[key] = b
    v2.addStretch(1)
    g3 = QtWidgets.QGroupBox("< Tertiary >")
    v3 = QtWidgets.QVBoxLayout(g3)
    b = QtWidgets.QCheckBox("Display State Name")
    b.setChecked(s["state"])
    v3.addWidget(b)
    v3.addStretch(1)
    boxes["state"] = b
    for g in (g1, g2, g3):
        row.addWidget(g)
    single = QtWidgets.QCheckBox("Do not show Configuration or Display State name if only one exists.")
    single.setChecked(s["single"])
    lay.addWidget(single)
    boxes["single"] = single
    preview = QtWidgets.QLabel()
    preview.setObjectName("FW_NamePreview")
    lay.addWidget(preview)

    def now():
        out = {k: b.isChecked() for k, b in boxes.items()}
        out["primary"] = next((n for n, r in radios.items() if r.isChecked()), PRIMARIES[0])
        return out

    def update(*_a):
        preview.setText("Name Preview: " + preview_text(now()))
    for w in list(radios.values()) + list(boxes.values()):
        w.toggled.connect(update)
    update()
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    lay.addWidget(buttons)
    dlg.fw_now = now
    dlg.fw_radios, dlg.fw_boxes, dlg.fw_preview = radios, boxes, preview
    return dlg


def apply(s):
    store(s)
    try:
        from . import swkeys
        swkeys.rebuild_trees()
    except Exception as _fw_err:
        _fw_log("asmnamedesc:rebuild", _fw_err)


def open_dialog():
    dlg = dialog()
    if dlg.exec_():
        apply(dlg.fw_now())
        return True
    return False


# --------------------------------------------------------------------------- install
def _patch_menu():
    try:
        from . import fmmenu
    except Exception as _fw_err:
        _fw_log("asmnamedesc:fmmenu", _fw_err)
        return
    menu0 = getattr(fmmenu, "_tree_display_menu", None)
    if menu0 is None or getattr(menu0, "_fw_namedesc", False):
        return

    def _tree_display_menu(menu, _menu0=menu0):
        _menu0(menu)
        if not enabled():
            return
        try:
            from . import asmcore
            if App.ActiveDocument is None or not asmcore.is_assembly(App.ActiveDocument):
                return
        except Exception:
            return
        old = [a for a in menu.actions() if a.text() in OLD_ROWS]
        before = old[0] if old else None
        a = menu.addAction(TEXT)
        if before is not None:
            menu.removeAction(a)
            menu.insertAction(before, a)
        a.setObjectName("FW_ComponentNameAndDescription")
        a.triggered.connect(lambda checked=False: fmmenu._later(open_dialog))
        for o in old:
            menu.removeAction(o)
    _tree_display_menu._fw_namedesc = True
    fmmenu._tree_display_menu = _tree_display_menu


def install(AU):
    shown0 = AU._shown_texts
    if getattr(shown0, "_fw_namedesc", False):
        return

    def _shown_texts(asm, want, _shown0=shown0):
        if not enabled():
            return _shown0(asm, want)
        out = {}
        s = settings()
        try:
            from . import asmextref
            marks = {c.Label: asmextref.component_mark(c) for c in AU.ac.components(asm)}
        except Exception as _fw_err:
            _fw_log("asmnamedesc:marks", _fw_err)
            marks = {}
        for comp in AU.ac.components(asm):
            text = want.get(comp.Label)
            if text:
                shown = component_text(comp, text, marks.get(comp.Label) or "", s)
                if shown != text:
                    out[text] = shown
        out[asm.Label] = top_text(asm, s)
        return out
    _shown_texts._fw_namedesc = True
    AU._shown_texts = _shown_texts
    _patch_menu()
