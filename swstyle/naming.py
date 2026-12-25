# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks names in the feature tree.

SolidWorks names a new feature after its kind and a running number per part:
Sketch1, Boss-Extrude1, Cut-Extrude2, Fillet1... and the default planes are
Front Plane, Top Plane and Right Plane. FreeCAD names them Pad, Pocket001,
XY-plane. Only the Label (what the tree shows) changes; the internal Name, and
everything that refers to the feature by it, stays FreeCAD's.

A new feature is named as it is made. A file being opened keeps every name a
person gave; only labels FreeCAD gave by default (Pad, Pocket001, XY-plane...)
become SolidWorks names, numbered in tree order, so older parts read the same.
A paste or an undo keeps the names it carries.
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

import re
import sys

import FreeCAD as App

try:
    import FreeCADGui as Gui
    from PySide import QtCore
except ImportError:    # FreeCAD without its interface
    Gui = QtCore = None

# FreeCAD type -> SolidWorks feature name (numbered per document).
FEATURE_NAMES = {
    "Sketcher::SketchObject": "Sketch",
    "PartDesign::Pad": "Boss-Extrude",
    "PartDesign::Pocket": "Cut-Extrude",
    "PartDesign::Revolution": "Revolve",
    "PartDesign::Groove": "Cut-Revolve",
    "PartDesign::AdditivePipe": "Sweep",
    "PartDesign::SubtractivePipe": "Cut-Sweep",
    "PartDesign::AdditiveLoft": "Loft",
    "PartDesign::SubtractiveLoft": "Cut-Loft",
    "PartDesign::AdditiveHelix": "Helix-Boss",
    "PartDesign::SubtractiveHelix": "Helix-Cut",
    "PartDesign::Hole": "Hole",
    "PartDesign::Fillet": "Fillet",
    "PartDesign::Chamfer": "Chamfer",
    "PartDesign::Draft": "Draft",
    "PartDesign::Thickness": "Shell",
    "PartDesign::Mirrored": "Mirror",
    "PartDesign::LinearPattern": "LPattern",
    "PartDesign::PolarPattern": "CirPattern",
    "PartDesign::MultiTransform": "Pattern",
    "PartDesign::Scaled": "Scale",
    "PartDesign::Boolean": "Combine",
    "PartDesign::Plane": "Plane",
    "PartDesign::Line": "Axis",
    "PartDesign::Point": "Point",
    "PartDesign::CoordinateSystem": "Coordinate System",
    # an assembly's reference geometry (body-less datums, asmrefgeom.py): Plane1, Axis1 as in a part
    "Part::DatumPlane": "Plane",
    "Part::DatumLine": "Axis",
    "Part::DatumPoint": "Point",
    "Part::LocalCoordinateSystem": "Coordinate System",
}

# Origin role -> SolidWorks default plane. FreeCAD's Z points up, so its XY
# plane is the one SolidWorks calls Top.
PLANE_NAMES = {
    "XY_Plane": "Top Plane",
    "XZ_Plane": "Front Plane",
    "YZ_Plane": "Right Plane",
}

_observer = None


def install():
    """Start naming new features. Safe to call more than once."""
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
        for doc in App.listDocuments().values():
            rename_defaults(doc)


def uninstall():
    global _observer
    if _observer is not None:
        try:
            App.removeDocumentObserver(_observer)
        except Exception as _fw_err:
            _fw_log("naming.py:99", _fw_err)
        _observer = None


def next_label(doc, prefix):
    """prefix + one more than the highest number already used in doc."""
    pattern = re.compile(r"^%s(\d+)$" % re.escape(prefix))
    used = 0
    for obj in doc.Objects:
        match = pattern.match(obj.Label)
        if match:
            used = max(used, int(match.group(1)))
    return "%s%d" % (prefix, used + 1)


def _default_label(obj):
    """True when obj still carries the label FreeCAD gave it."""
    if obj.TypeId == "App::Plane":
        role = getattr(obj, "Role", "")
        return obj.Label in (role, role.replace("_Plane", "-plane"))
    base = re.sub(r"\d+$", "", obj.Name)
    # An FCStd author can choose an internal name and leave it as the visible
    # label. Retain that name when the presentation refreshes after opening.
    # Restrict automatic naming to the feature class's ordinary creation names.
    creation_type = obj.TypeId.split("::")[-1]
    if base not in (creation_type, _CREATION_ALIASES.get(obj.TypeId)):
        return False
    return obj.Label in (base, obj.Name)


_CREATION_ALIASES = {
    "Sketcher::SketchObject": "Sketch",
    "PartDesign::Plane": "DatumPlane",
    "PartDesign::Line": "DatumLine",
    "PartDesign::Point": "DatumPoint",
    "PartDesign::CoordinateSystem": "Local_CS",
}


def _numbered(label, prefix):
    return re.fullmatch(r"%s[1-9]\d*" % re.escape(prefix), label) is not None


def _tree_order(doc):
    """Objects of doc, each body's features in their tree order."""
    seen, out = set(), []
    for obj in doc.Objects:
        group = obj.Group if obj.TypeId == "PartDesign::Body" else [obj]
        for item in group:
            if item.Name not in seen:
                seen.add(item.Name)
                out.append(item)
    return out


def rename_defaults(doc):
    """Give default-named features of an opened file their SolidWorks names. Names a person
    typed stay. The file is not marked changed when it was clean."""
    if _observer is None or _restoring(doc):
        return
    preserve_native = bool(doc.Meta.get("FreeWorksSourceKind"))
    renames = []
    for obj in _tree_order(doc):
        if obj.TypeId == "App::Plane":
            name = PLANE_NAMES.get(getattr(obj, "Role", ""))
            if name is not None and obj.Label != name and _default_label(obj):
                renames.append((obj, name))
            continue
        name = FEATURE_NAMES.get(obj.TypeId)

        if not preserve_native and name is not None and not _numbered(obj.Label, name) and _default_label(obj):
            renames.append((obj, name))
    pending = {obj.Name for obj, _ in renames}
    used = {}
    for obj in doc.Objects:
        for prefix in set(name for _, name in renames):
            if obj.Name not in pending and _numbered(obj.Label, prefix):
                used[prefix] = max(used.get(prefix, 0), int(obj.Label[len(prefix):]))
    if not renames:
        return
    gui = None
    try:
        gui = Gui.getDocument(doc.Name) if Gui is not None else None
        clean = gui is not None and not gui.Modified
    except Exception:
        clean = False
    for obj, name in renames:
        if obj.TypeId != "App::Plane":
            used[name] = used.get(name, 0) + 1
            name = "%s%d" % (name, used[name])
        _observer._set(obj, name)
    if clean:
        try:
            gui.Modified = False
        except Exception as _fw_err:
            _fw_log("naming.py:178", _fw_err)


def _restoring(doc):
    try:
        return bool(doc.Restoring)
    except Exception:
        return True  # Unknown state: leave names alone.


class _Observer:
    def __init__(self):
        self.busy = False
        self.fresh = {}         # features made in this turn of the event loop: (document, name) -> label

    def slotCreatedObject(self, obj):
        prefix = FEATURE_NAMES.get(obj.TypeId)
        if prefix is None or self.busy:
            return
        doc = obj.Document
        # A fresh object carries its Name as Label, or on FreeCAD 26.3 the first free label of its kind:
        # the second sketch is Sketch001 and reads "Sketch", because the first one reads Sketch1 by then.
        # Anything else came from a file, a paste or an undo and keeps what it has.
        if _restoring(doc) or getattr(doc, "Transacting", False) or not self._fresh_label(obj, prefix):
            return
        label = next_label(doc, prefix)
        self._set(obj, label)
        if QtCore is not None:
            if not self.fresh:
                QtCore.QTimer.singleShot(0, self.fresh.clear)
            self.fresh[(doc.Name, obj.Name)] = label

    @staticmethod
    def _fresh_label(obj, prefix):
        """FreeCAD's own label, or the bare word a page of this add-on makes the feature with (Mirror, LPattern)."""
        return _default_label(obj) or (re.sub(r"\d+$", "", obj.Name) == prefix and obj.Label in (prefix, obj.Name))

    def _keep_fresh(self, obj):
        """FreeCAD 26.3's own commands write a label right after they make a feature ("Sketch" for
        Sketch001, once the first one reads Sketch1): the running number goes back. A command's lines run
        as "<string>"; a label written by a macro or an importer stays."""
        label = self.fresh.get((obj.Document.Name, obj.Name))
        if label is None or obj.Label == label or not self._fresh_label(obj, FEATURE_NAMES[obj.TypeId]):
            return
        try:
            where = sys._getframe(2).f_code.co_filename
        except ValueError:
            where = "<string>"      # no Python on the stack: FreeCAD wrote it itself
        if where == "<string>":
            self._set(obj, label)

    def slotActivateDocument(self, doc):
        # FreeCAD 1.1 tells Python observers nothing when a file finishes opening; an opened
        # file becomes the active one. Wait for its view providers so its clean state is kept.
        if not App.GuiUp or QtCore is None:
            return
        name = doc.Name
        QtCore.QTimer.singleShot(0, lambda: _later(name))

    def slotChangedObject(self, obj, prop):
        # FreeCAD gives a new origin's planes their label ("XY-plane") and then
        # their Role right after creating them; rename once both are set.
        if prop == "Label" and self.fresh and not self.busy:
            self._keep_fresh(obj)
        if prop not in ("Label", "Role") or self.busy or obj.TypeId != "App::Plane":
            return
        name = PLANE_NAMES.get(getattr(obj, "Role", ""))
        if name is None or _restoring(obj.Document):
            return
        if obj.Label == obj.Role.replace("_Plane", "-plane"):
            self._set(obj, name)

    def _set(self, obj, label):
        self.busy = True
        try:
            obj.Label = label
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: could not name %s (%s)\n" % (obj.Name, error))
        finally:
            self.busy = False


def _later(name):
    doc = App.listDocuments().get(name)
    if doc is not None:
        rename_defaults(doc)

_RAW = ("out of range", "has no attribute", "NoneType", "is not iterable", "not subscriptable", "unsupported operand",
        "division by zero", "shape is invalid", "invalid literal", "Traceback", "object is not", "KeyError", "IndexError",
        "TypeError", "AttributeError", "ValueError")


def status_text(obj, what="This feature"):
    """A feature's error as a Property Manager message. The sheet metal engine's own sentences pass through;
    a raw Python error (\"list index out of range\", \"'NoneType' object has no attribute ...\") or an empty
    one becomes the refusal SolidWorks gives: the pick cannot take the feature."""
    text = (obj.getStatusString() or "").strip()
    if not text or text.lower() == "error" or any(w in text for w in _RAW):
        return "%s cannot be made on the selected edge or face. Select a different one." % what
    return text

