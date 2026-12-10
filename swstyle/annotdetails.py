# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the Annotations folder's Details... (Annotation Properties) has the whole display filter of Document
Properties > Detailing: besides Datums, Geometric tolerances, Datum targets, Notes, Feature, Reference and DimXpert
dimensions and Display all types, also Cosmetic threads, Shaded cosmetic threads, Surface finish and Welds; and,
under it, "Display items only in the view in which they are created". Each is the same setting as the Options box's
(the document's Detailing values, the cosmetic threads' own settings), so the two always agree, and OK applies it at
once: the surface finish symbols, weld symbols or threads hide or show, annotations made in another view direction
hide or show.

Before this those rows were only in Tools > Options > Document Properties > Detailing; Details... left them out.

Off by default until the PC check passes: Preferences parameter "AnnotationDetailsFull" (Mod/FreeWorks/MBD) = True.
install() (treevirtual calls it when it loads) wraps AnnotationProperties.__init__ and accept.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/MBD"
PARAM = "AnnotationDetailsFull"
DETAIL_ROWS = ("Surface finish", "Welds")                       # Detailing values, as the filter's other rows
THREAD_ROWS = (("Cosmetic threads", "Display", True), ("Shaded cosmetic threads", "Shaded", False))
IN_VIEW = "Display items only in the view in which they are created"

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


def _threads():
    from . import cosmeticthread
    return App.ParamGet(cosmeticthread.PARAMS)


def thread_value(key, default):
    try:
        return bool(_threads().GetBool(key, default))
    except Exception as error:
        _fw_log("annotdetails threads", error)
        return default


def in_view_value(doc):
    from . import optionspages
    return bool(optionspages.doc_value(doc, "Detailing", IN_VIEW, False))


def set_in_view(doc, on):
    """Display items only in the view in which they are created, for this document (as Options keeps it)."""
    from . import optionspages
    optionspages.set_stored("Detailing", IN_VIEW, bool(on))
    if doc is not None:
        meta = dict(doc.Meta)
        meta[optionspages.DOC_META + optionspages._store_key("Detailing", IN_VIEW)] = "1" if on else "0"
        doc.Meta = meta
        try:
            from . import mbd
            mbd.restyle_all(doc)
        except Exception as error:
            _fw_log("annotdetails restyle", error)


def install(TV):
    P = TV.AnnotationProperties
    if getattr(P, "_fw_full", False):
        return
    init0, accept0 = P.__init__, P.accept

    def __init__(self, doc, parent=None, _init0=init0):
        _init0(self, doc, parent)
        self._fw_threads = {}
        self._fw_in_view = None
        if not enabled():
            return
        try:
            from PySide import QtWidgets
            first = next(iter(self.checks.values()))
            grid = first.parentWidget().layout()
            n = len(self.checks)
            for text in DETAIL_ROWS:
                c = QtWidgets.QCheckBox(text)
                c.setObjectName("SWAnnotFilter" + text.replace(" ", ""))
                c.setChecked(TV.value(doc, text))
                self.checks[text] = c
                grid.addWidget(c, n // 2, n % 2)
                n += 1
            for text, key, default in THREAD_ROWS:
                c = QtWidgets.QCheckBox(text)
                c.setObjectName("SWAnnotFilter" + text.replace(" ", ""))
                c.setChecked(thread_value(key, default))
                self._fw_threads[key] = c
                grid.addWidget(c, n // 2, n % 2)
                n += 1
            self._fw_in_view = QtWidgets.QCheckBox(IN_VIEW)
            self._fw_in_view.setObjectName("SWAnnotOnlyInCreatedView")
            self._fw_in_view.setChecked(in_view_value(doc))
            lay = self.layout()
            lay.insertWidget(max(0, lay.count() - 1), self._fw_in_view)      # above OK / Cancel
        except Exception as error:
            _fw_log("annotdetails rows", error)

    def accept(self, _accept0=accept0):
        try:
            for key, c in getattr(self, "_fw_threads", {}).items():
                default = dict((k, d) for _t, k, d in THREAD_ROWS)[key]
                if c.isChecked() != thread_value(key, default):
                    _threads().SetBool(key, c.isChecked())
            box = getattr(self, "_fw_in_view", None)
            if box is not None and box.isChecked() != in_view_value(self.doc):
                set_in_view(self.doc, box.isChecked())
        except Exception as error:
            _fw_log("annotdetails accept", error)
        return _accept0(self)                   # the filter rows (Surface finish and Welds too) as before
    P.__init__, P.accept = __init__, accept
    P._fw_full = True
