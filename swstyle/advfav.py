# SPDX-License-Identifier: LGPL-2.1-or-later
"""advfav-050: the Advanced Hole page gets SolidWorks' Favorite group.

SolidWorks' Advanced Hole PropertyManager has, as its Hole Wizard has, a Favorite group: a list of saved
holes and the buttons to apply the defaults, add or update, delete, save and load one ("on the Type tab,
under Favorite, you can add, update, delete, save, or load an advanced hole": SolidWorks blog, "Advanced
Hole Functionality for SOLIDWORKS 2017"). FreeWorks' Hole Wizard had its Favorites; its Advanced Hole page
had none, so a stack of elements had to be built again element by element every time.

With this on, the Advanced Hole page starts with a Favorite group:
- the list: "No Favorite Selected" and every saved advanced hole; picking one puts its Near Side and Far
  Side elements on the page (the Far Side check follows) and the preview is redone;
- Apply Defaults / No Favorites: the page's default stack (Counterbore over a through hole);
- Add or Update Favorite: asks a name (the selected favorite's, to update it) and keeps the page's
  Near Side and Far Side elements under it;
- Delete Favorite: removes the selected favorite (shown only while one is selected: no dead button);
- Save Favorite: writes the selected favorite, or the hole as it stands, to a .json file;
- Load Favorite: reads such a file (or a Hole Wizard-style {"name", "elements"} file), adds it to the list
  and applies it.
Favorites are kept between sessions (Mod/FreeWorks/AdvancedHole, Favorites), apart from the Hole Wizard's
(a Hole Wizard favorite is one hole type; an advanced hole is a stack).

An element that ends at a picked face, plane or vertex keeps its end condition in a favorite, not the pick: that
belongs to one part, so the page asks for it again.

On by default (off: no Favorite group): User parameter:BaseApp/Preferences/Mod/FreeWorks/AdvancedHoleFavorites
(bool; the next page).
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

PARAM = "AdvancedHoleFavorites"
STORE = "User parameter:BaseApp/Preferences/Mod/FreeWorks/AdvancedHole"
NONE = "No Favorite Selected"
NAME = "SWAdvancedHole_Favorite"
LAST = []                  # the open page (checks reach it here), at most one
BUTTONS = (("Defaults", "Apply Defaults / No Favorites"), ("Add", "Add or Update Favorite"),
           ("Delete", "Delete Favorite"), ("Save", "Save Favorite"), ("Load", "Load Favorite"))


def _tr(text):
    try:
        from .i18n import tr
        return tr(text)
    except Exception:
        return text


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


def favorites():
    """name -> the elements text (advancedhole.text: near side, then "far" and the far side)."""
    try:
        data = json.loads(App.ParamGet(STORE).GetString("Favorites", "") or "{}")
        return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v.strip()} if isinstance(data, dict) else {}
    except Exception as _fw_err:
        _fw_log("advfav.py:read", _fw_err)
        return {}


def set_favorites(data):
    App.ParamGet(STORE).SetString("Favorites", json.dumps(data, sort_keys=True))


def _ah():
    from . import advancedhole
    return advancedhole


# ---------------------------------------------------------------- the group
def install(panel):
    """advancedhole.Panel.__init__ (after the lists are built): the Favorite group first on the page."""
    if not enabled():
        return None
    from PySide import QtWidgets
    box = QtWidgets.QWidget()
    box.setWindowTitle(_tr("Favorite"))
    box.setObjectName(NAME + "Box")
    lay = QtWidgets.QVBoxLayout(box)
    row = QtWidgets.QHBoxLayout()
    panel.fav_buttons = {}
    icon = None
    try:
        from . import holespec
        icon = holespec._favorite_icon
    except Exception as _fw_err:
        _fw_log("advfav.py:icon", _fw_err)
    for key, tip in BUTTONS:
        b = QtWidgets.QToolButton(box)
        b.setObjectName(NAME + key)
        b.setToolTip(_tr(tip))
        b.setAutoRaise(True)
        if icon is not None:
            try:
                b.setIcon(icon(key))
            except Exception as _fw_err:
                _fw_log("advfav.py:icon2", _fw_err)
                b.setText(key)
        else:
            b.setText(key)
        b.clicked.connect(lambda _c=False, k=key: _pressed(panel, k))
        panel.fav_buttons[key] = b
        row.addWidget(b)
    row.addStretch(1)
    lay.addLayout(row)
    combo = QtWidgets.QComboBox(box)
    combo.setObjectName(NAME)
    combo.setToolTip(_tr("Saved advanced holes"))
    combo.activated.connect(lambda _i: choose(panel, combo.currentData()))
    lay.addWidget(combo)
    panel.fav_combo = combo
    panel.fav_name = None
    boxes = panel.form if isinstance(panel.form, list) else [panel.form]
    first = boxes[0]
    for prop in ("swstyle_pm_title", "swstyle_pm_icon"):     # the page's title and icon ride on its first box
        if first.property(prop) is not None:
            box.setProperty(prop, first.property(prop))
    panel.form = [box] + list(boxes)
    fill(panel)
    LAST[:] = [panel]
    return box


def fill(panel, chosen=None):
    names = sorted(favorites())
    if chosen is not None:
        panel.fav_name = chosen if chosen in names else None
    elif panel.fav_name not in names:
        panel.fav_name = None
    c = panel.fav_combo
    c.blockSignals(True)
    c.clear()
    c.addItem(_tr(NONE), NONE)
    for n in names:
        c.addItem(n, n)
    c.setCurrentIndex(names.index(panel.fav_name) + 1 if panel.fav_name else 0)
    c.blockSignals(False)
    panel.fav_buttons["Delete"].setVisible(panel.fav_name is not None)


def _pressed(panel, key):
    try:
        {"Defaults": defaults, "Add": add, "Delete": delete, "Save": save, "Load": load}[key](panel)
    except Exception as _fw_err:
        _fw_log("advfav.py:" + key, _fw_err)


# ---------------------------------------------------------------- what the buttons do
def current_text(panel):
    return _ah().text(*[[dict(r, ref=None) for r in rows] for rows in (panel.near, panel.far)])


def apply_text(panel, elements):
    """Put a stack of elements on the page (Near Side, Far Side and its check) and rebuild."""
    ah = _ah()
    near, far = ah.rows(elements)
    if not near:
        return False
    from . import advends
    for row in near + far:
        row["ref"] = None
    for row in near + far:
        if row["end"] in advends.NEED_REF:
            row["ref"] = advends.free_ref(panel.obj, near, far)
        ah.renew(row)
    panel.near[:] = near
    panel.far[:] = far
    panel._kept_far = list(far)
    panel.side, panel.current = "near", 0
    panel.far_on.blockSignals(True)
    panel.far_on.setChecked(bool(far))
    panel.far_on.blockSignals(False)
    panel._measure()
    panel._write()
    return True


def choose(panel, name):
    """The list: a favorite's elements, or (No Favorite Selected) the page as it is."""
    data = favorites()
    if name in data:
        apply_text(panel, data[name])
        fill(panel, name)
    else:
        fill(panel, NONE)


def defaults(panel):
    apply_text(panel, _ah().DEFAULT)
    fill(panel, NONE)


def _ask(title, label, text):
    from PySide import QtWidgets
    import FreeCADGui as Gui
    name, ok = QtWidgets.QInputDialog.getText(Gui.getMainWindow(), title, label, text=text)
    return name.strip() if ok and name and name.strip() else None


def add(panel, name=None):
    """Add or Update Favorite: the page's elements under a name (asked; the selected favorite's to update)."""
    if name is None:
        name = _ask(_tr("Add or Update Favorite"), _tr("Enter a name for the favorite:"),
                    panel.fav_name or "Advanced Hole %d" % (len(favorites()) + 1))
    if not name:
        return None
    data = favorites()
    data[name] = current_text(panel)
    set_favorites(data)
    fill(panel, name)
    return name


def delete(panel):
    name = panel.fav_name
    data = favorites()
    if name in data:
        del data[name]
        set_favorites(data)
    fill(panel, NONE)


def save(panel, path=None):
    """Save Favorite: the selected favorite (or the hole as it stands) to a file."""
    name = panel.fav_name or "Advanced Hole"
    elements = favorites().get(panel.fav_name) if panel.fav_name else None
    elements = elements or current_text(panel)
    if path is None:
        from PySide import QtWidgets
        import FreeCADGui as Gui
        path, _f = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), _tr("Save Favorite"), name + ".json",
                                                         _tr("Advanced hole favorite (*.json)"))
    if not path:
        return None
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"name": name, "kind": "Advanced Hole", "elements": elements}, f, indent=1)
    return path


def read_file(path):
    """(name, elements) from a saved favorite, else None."""
    import os
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("elements"), str):
        return None
    if not _ah().rows(data["elements"])[0]:
        return None
    name = str(data.get("name") or os.path.splitext(os.path.basename(path))[0]).strip()
    return name, data["elements"]


def load(panel, path=None):
    """Load Favorite: a saved file into the list (under its name), applied to the page."""
    if path is None:
        from PySide import QtWidgets
        import FreeCADGui as Gui
        path, _f = QtWidgets.QFileDialog.getOpenFileName(Gui.getMainWindow(), _tr("Load Favorite"), "",
                                                         _tr("Advanced hole favorite (*.json)"))
    if not path:
        return None
    try:
        got = read_file(path)
    except Exception as error:
        App.Console.PrintWarning("Advanced Hole: favorite not loaded (%s)\n" % error)
        return None
    if got is None:
        App.Console.PrintWarning("Advanced Hole: %s is not an advanced hole favorite\n" % path)
        return None
    name, elements = got
    data = favorites()
    data[name] = elements
    set_favorites(data)
    apply_text(panel, elements)
    fill(panel, name)
    return name
