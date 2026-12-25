# SPDX-License-Identifier: LGPL-2.1-or-later
"""dmsort-050: the DisplayManager's appearances listed by History, Alphabetical or Hierarchy, as SolidWorks.

SolidWorks' DisplayManager lists the part's appearances "by History (first to last added), Alphabetical,
or Hierarchy": History and Alphabetical list the appearances by name, Hierarchy lists the items the
appearances are attached to (Matt Lombard, "The DisplayManager", dezignstuff). FreeWorks' View
Appearances listed only the items (Part, Body, Feature, Face rows, the Hierarchy way), with no choice of
order, so a part with the same colour on twenty faces showed twenty rows and no row for the colour.

With this on, View Appearances has a drop-down at its top: History, Alphabetical, Hierarchy.

- Hierarchy: the list as before (one row per item that carries an appearance).
- History: one row per appearance (its name: "color" for a plain colour, else the kind of surface its
  illumination matches, as the Appearance PropertyManager is titled), in the order the appearances were
  added; under each, the items it is on. Appearances added before this was on come first, in tree order.
- Alphabetical: the same rows sorted by name.
Two different appearances with the same name are told apart as "color", "color (2)"...
On an appearance row: double-click or Edit Appearance... edits it on its items (those at the first
item's level, as the PropertyManager edits one level at a time); Remove Appearance takes it off all its
items in one Undo step. The item rows under it act as the Hierarchy rows do.

The order is kept per FreeCAD (Mod/FreeWorks DisplayManagerSortBy). When an appearance is added it is
stamped in the item's hidden SWAppearanceHistory map (saved with the part), so History survives reopening.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DisplayManagerSort (bool; the pane at
its next listing).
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


import FreeCAD as App

PARAM = "DisplayManagerSort"
ORDER_PARAM = "DisplayManagerSortBy"
ORDERS = ("History", "Alphabetical", "Hierarchy")
DEFAULT = "Hierarchy"
HISTORY = "SWAppearanceHistory"
GROUP = "appgroup"


def _p():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def enabled():
    try:
        return _p().GetBool(PARAM, False)
    except Exception:
        return False


def order():
    try:
        v = _p().GetString(ORDER_PARAM, DEFAULT)
    except Exception:
        v = DEFAULT
    return v if v in ORDERS else DEFAULT


def set_order(value):
    if value in ORDERS:
        try:
            _p().SetString(ORDER_PARAM, value)
        except Exception as _fw_err:
            _fw_log("dmsort.py:setorder", _fw_err)


# ---------------------------------------------------------------- history stamps
def _stamps(holder):
    return dict(getattr(holder, HISTORY, {}) or {})


def _holders(doc):
    try:
        from . import appearance
        return list(appearance.bodies(doc)) + list(appearance.loose_features(doc))
    except Exception:
        return []


def _next(doc):
    top = 0
    for h in _holders(doc):
        for v in _stamps(h).values():
            try:
                top = max(top, int(v))
            except ValueError:
                continue
    return top + 1


def stamp(holder, key):
    """appearance.apply: the appearance under key on holder (a Body or a loose solid) was just added."""
    if not enabled():
        return
    try:
        values = _stamps(holder)
        values[key] = str(_next(holder.Document))
        if HISTORY not in holder.PropertiesList:
            holder.addProperty("App::PropertyMap", HISTORY, "FreeCAD", "When each appearance was added")
        from .appearance import look_only
        look_only(holder, HISTORY)
        setattr(holder, HISTORY, values)
    except Exception as _fw_err:
        _fw_log("dmsort.py:stamp", _fw_err)


# ---------------------------------------------------------------- grouping
def holder_key(level, obj, sub):
    """(the object the appearance is stored on, its key) for a DisplayManager row."""
    from . import appearance
    if level in ("part", "body"):
        return obj, level
    return (appearance.body_of(obj) or obj), appearance.key_of(level, obj, sub)


def name_of(look):
    """The appearance's name from its stored values (appearance.appearance_name's rule)."""
    from . import appearance
    n = len(appearance.ILLUMINATION)
    light = tuple(look[4:4 + n]) if look and len(look) >= 4 + n else tuple(appearance.DEFAULT_LIGHT)
    light = tuple(round(x, 2) for x in light)
    for name, values in appearance.PRESETS:
        if light == tuple(round(x, 2) for x in values):
            return name.lower()
    return "color"


def groups(rows, how=None):
    """[(label, rgbt, [row, ...])] for History or Alphabetical, from displaymanager.appearance_rows."""
    from . import appearance
    how = how or order()
    found = {}
    for index, row in enumerate(rows):
        _label, rgbt, level, obj, sub, _stored = row
        when = None
        look = rgbt
        try:
            holder, key = holder_key(level, obj, sub)
            text = appearance.stored(holder).get(key)
            if text:
                look = appearance.decode(text, True) or rgbt
            raw = _stamps(holder).get(key)
            when = int(raw) if raw else None
        except Exception as _fw_err:
            _fw_log("dmsort.py:row", _fw_err)
        name = name_of(look)
        ident = (name, tuple(round(x, 4) for x in (look or ())))
        g = found.setdefault(ident, {"name": name, "rgbt": rgbt, "rows": [], "first": index, "when": None})
        g["rows"].append(row)
        if when is not None and (g["when"] is None or when < g["when"]):
            g["when"] = when
    out = list(found.values())
    # History: older first; added before stamping (no stamp) are the oldest, in tree order
    out.sort(key=lambda g: (g["when"] is not None, g["when"] or 0, g["first"]))
    if how == "Alphabetical":
        out.sort(key=lambda g: g["name"].casefold())     # stable: same names keep history order
    seen = {}
    result = []
    for g in out:
        seen[g["name"]] = seen.get(g["name"], 0) + 1
        label = g["name"] if seen[g["name"]] == 1 else "%s (%d)" % (g["name"], seen[g["name"]])
        result.append((label, g["rgbt"], g["rows"]))
    return result


# ---------------------------------------------------------------- the pane
def add_sort(page, row):
    """displaymanager.Page: the order drop-down at the right of the mode buttons (None while off)."""
    if not enabled():
        return None
    try:
        from PySide import QtWidgets
        box = QtWidgets.QComboBox(page)
        box.setObjectName("SWDisplayManagerSort")
        box.addItems(list(ORDERS))
        box.setCurrentIndex(ORDERS.index(order()))
        box.setToolTip("List the appearances by History, Alphabetical or Hierarchy")
        box.currentIndexChanged.connect(lambda i: (set_order(ORDERS[i]), page.refresh()))
        row.addWidget(box)
        return box
    except Exception as _fw_err:
        _fw_log("dmsort.py:box", _fw_err)
        return None


def fill(page, rows, make_item, ball, role):
    """Page.refresh in View Appearances: True when the rows were listed by appearance here."""
    box = getattr(page, "sort_box", None)
    if box is not None:
        box.setVisible(page.mode == "appearances")
    if box is None or not enabled() or order() == "Hierarchy":
        return False
    from PySide import QtWidgets
    for label, rgbt, members in groups(rows):
        top = QtWidgets.QTreeWidgetItem([label])
        top.setIcon(0, ball(rgbt))
        top.setData(0, role, (GROUP, [(lv, o.Name, sub, st) for _l, _c, lv, o, sub, st in members]))
        top.setToolTip(0, "%s: on %d item%s" % (label, len(members), "" if len(members) == 1 else "s"))
        for row in members:
            top.addChild(make_item(row))
        page.tree.addTopLevelItem(top)
        top.setExpanded(True)
    return True


def _members(doc, data):
    return [(lv, doc.getObject(name), sub, st) for lv, name, sub, st in data[1] if doc.getObject(name) is not None]


def edit_group(doc, data):
    """Edit Appearance... on an appearance row: its items at the first item's level."""
    from . import appearance
    members = _members(doc, data)
    if not members:
        return False
    level = members[0][0]
    return appearance.open_page(doc, level, [(o, sub) for lv, o, sub, _s in members if lv == level])


def remove_group(doc, data):
    """Remove Appearance on an appearance row: off all its items, one Undo step."""
    from . import appearance
    targets = []
    for lv, o, sub, st in _members(doc, data):
        if not st:
            continue
        holder = appearance.body_of(o) or o
        # the row names the item the appearance is stored under: the target is built from it as it is
        t = appearance.Target(lv, holder) if lv in ("part", "body") else \
            appearance.Target(lv, holder, o, sub if lv == "face" else "")
        if t is not None and not any(t.same(x) for x in targets):
            targets.append(t)
    if not targets:
        return False
    appearance.remove_with_undo(doc, targets)
    return True


def entries(doc, data):
    """The appearance row's right-click menu: [(text, run, enabled)]."""
    removable = any(st for _lv, _n, _s, st in data[1])
    return [("Edit Appearance...", lambda: edit_group(doc, data), True),
            ("Remove Appearance", lambda: remove_group(doc, data), removable)]
