# SPDX-License-Identifier: LGPL-2.1-or-later
"""dispstyle-050: the Display Style goes with the document and with each display state, as in SolidWorks.

SolidWorks keeps the display style (Shaded With Edges, Shaded, Hidden Lines Removed, Hidden Lines Visible,
Wireframe) with the model: a part saved in Hidden Lines Removed opens in Hidden Lines Removed, and a display
state keeps "display mode" with hide/show, appearance and transparency, so activating another display state
(or, with Link Display States to configurations, another configuration) brings its style back. FreeWorks
kept each window's style only while FreeCAD ran: a part always opened in Shaded With Edges, and a display
state kept each item's own display mode but not the heads-up Display Style, so switching states or
configurations left the style as it was.

With this on:
- Save: the style the document's window is drawn in is written into the file (doc.Meta SWDisplayStyle).
- Open: the document comes up in the style it was saved in.
- Display states: Add Display State and switching states keep the style in each state; activating a
  state (from the ConfigurationManager, Change Display States, or a configuration linked to it) puts its
  style back. States kept before this switch have no style and leave the style as it is.
Only the active document's window can be restyled; for another one the style waits until it comes to the front.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DisplayStyleWithDocument (bool; on at the
next start of FreeCAD).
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

PARAM = "DisplayStyleWithDocument"
META = "SWDisplayStyle"
LOOK_KEY = "*DisplayStyle"           # the display state's entry (never an object's name: names have no "*")
STYLES = ("ShadedEdges", "Shaded", "HiddenLinesRemoved", "HiddenLinesVisible", "Wireframe")
# hlv.py's own modes and FreeCAD's Std_DrawStyle list (0 As is, 2 Wireframe, 5 Shaded, 6 Flat lines)
FROM_HLV = {"hlr": "HiddenLinesRemoved", "hlv": "HiddenLinesVisible", "shd": "Shaded", "swe": "ShadedEdges",
            "wf": "Wireframe"}
FROM_INDEX = {0: "ShadedEdges", 6: "ShadedEdges", 5: "Shaded", 2: "Wireframe"}
INDEX = {"ShadedEdges": 6, "Shaded": 5, "Wireframe": 2}
_PENDING = {}            # document name -> the style to put on when its window comes to the front


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _gui():
    import FreeCADGui as Gui
    return Gui


def _is_active(doc):
    try:
        gdoc = _gui().ActiveDocument
        return doc is not None and gdoc is not None and gdoc.Document is doc
    except Exception:
        return False


def _hlv():
    from . import hlv
    return hlv


def current(doc=None):
    """The SolidWorks style doc's window is drawn in (a STYLES key), or None when it cannot be told."""
    doc = doc if doc is not None else App.ActiveDocument
    if doc is None:
        return None
    try:
        h = _hlv().HIDDEN
    except Exception:
        h = None
    # hlv keeps the style it draws per document (each window its own); FreeCAD's own styles are read
    # from Std_DrawStyle, which follows the window in front
    mode = h.modes.get(doc.Name) if h is not None else None
    if mode in FROM_HLV:
        return FROM_HLV[mode]
    if not _is_active(doc):
        return _PENDING.get(doc.Name)
    try:
        for i, act in enumerate(_gui().Command.get("Std_DrawStyle").getAction()):
            if act.isChecked():
                return FROM_INDEX.get(i)
    except Exception as _fw_err:
        _fw_log("dispstyle.py:current", _fw_err)
    return None


def apply(doc, style):
    """Draws doc's window in style (now when it is the active one, else when it comes to the front)."""
    if style not in STYLES or doc is None:
        return False
    if not _is_active(doc):
        _PENDING[doc.Name] = style
        return False
    _PENDING.pop(doc.Name, None)
    if current(doc) == style:
        return True
    try:
        if style == "HiddenLinesRemoved":
            _hlv().show_hlr()
        elif style == "HiddenLinesVisible":
            _hlv().show()
        else:
            _gui().Command.get("Std_DrawStyle").getAction()[INDEX[style]].trigger()
        return True
    except Exception as _fw_err:
        _fw_log("dispstyle.py:apply", _fw_err)
        return False


# ---------------------------------------------------------------- the display states
def capture_more(doc, look):
    """displaystates.capture: the look also keeps the style (switch on, the style known)."""
    if enabled():
        style = current(doc)
        if style:
            look[LOOK_KEY] = {"style": style}
    return look


def restore_more(doc, look):
    """displaystates.restore: a state that kept a style puts it back."""
    if not enabled():
        return
    item = (look or {}).get(LOOK_KEY)
    if isinstance(item, dict):
        apply(doc, item.get("style"))


# ---------------------------------------------------------------- the file
def saving(doc):
    """Before the file is written: its style into doc.Meta (only when it changed)."""
    if not enabled() or doc is None:
        return
    style = current(doc)
    if not style:
        return
    try:
        meta = dict(doc.Meta)
        if meta.get(META) != style:
            meta[META] = style
            doc.Meta = meta
    except Exception as _fw_err:
        _fw_log("dispstyle.py:saving", _fw_err)


def opened(doc):
    """After a file is read: its saved style (it may come to the front a moment later)."""
    if not enabled() or doc is None:
        return
    try:
        style = dict(doc.Meta).get(META)
    except Exception:
        style = None
    if style in STYLES:
        _PENDING[doc.Name] = style
        _later(lambda: apply(doc, style) if _alive(doc) else None)


def activated(doc):
    style = _PENDING.get(getattr(doc, "Name", None))
    if style and enabled():
        _later(lambda: apply(doc, style) if _alive(doc) else None)


def _alive(doc):
    try:
        return App.getDocument(doc.Name) is doc
    except Exception:
        return False


def _later(fn, ms=300):
    try:
        from PySide import QtCore
        QtCore.QTimer.singleShot(ms, fn)
    except Exception as _fw_err:
        _fw_log("dispstyle.py:later", _fw_err)
        fn()


class _Observer:
    def slotStartSaveDocument(self, doc, filename):
        saving(doc)

    def slotFinishRestoreDocument(self, doc):
        opened(doc)

    def slotActivateDocument(self, doc):
        activated(doc)

    def slotDeletedDocument(self, doc):
        _PENDING.pop(doc.Name, None)


_installed = []


def install():
    """displaystates.register: watch the documents, and wrap capture / restore (the switch is read each time)."""
    if _installed or not enabled():
        return
    try:
        from . import displaystates as ds
        base_capture, base_restore = ds.capture, ds.restore

        def capture(doc):
            return capture_more(doc, base_capture(doc))

        def restore(doc, look):
            base_restore(doc, look)
            restore_more(doc, look)
        capture._fw_dispstyle = restore._fw_dispstyle = True
        ds.capture, ds.restore = capture, restore
        obs = _Observer()
        App.addDocumentObserver(obs)
        _installed.append((base_capture, base_restore, obs))
    except Exception as _fw_err:
        _fw_log("dispstyle.py:install", _fw_err)
