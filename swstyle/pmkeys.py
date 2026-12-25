# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks habits in the PropertyManager fields.

- Fillet, Chamfer, Shell and Draft keep taking picks after a size is typed. FreeCAD's panels
  end picking whenever a value changes (setSelectionMode(none) / setButtons(none)), so in
  SolidWorks order (size first, then edges) the edges were never added and OK failed.
- Enter in a field takes the value and is OK, as in SolidWorks.
- Extrude and Cut start with the depth used last time.
- OK on a Fillet or Chamfer with nothing picked keeps the PropertyManager open (SolidWorks does
  nothing) instead of FreeCAD's "Fillet not possible on selected shapes" box.
- OK on a Revolve or Cut-Revolve with no Axis of Revolution, or with an axis it cannot revolve
  about, keeps the PropertyManager open with a hint instead of FreeCAD's "Input error" box.

install(view) is idempotent; propertymanager calls it on every refresh of the panel.
"""
from . import editobj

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
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import paths

DONE = "swstyle_pmkeys"
PICK_BUTTON = "buttonRefSel"
ALL_EDGES = "checkBoxUseAllEdges"
PICKED_DRESSUPS = {"PartDesign::Fillet": "Select items to fillet",
                   "PartDesign::Chamfer": "Select items to chamfer"}
REVOLVES = ("PartDesign::Revolution", "PartDesign::Groove")
NO_AXIS = "Select an axis of revolution"
DEPTHS = {"PartDesign::Pad": "LastExtrudeDepth", "PartDesign::Pocket": "LastCutDepth"}
_keepers = {}       # id(view) -> PickKeeper


def _editing():
    try:
        edit = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        return editobj.of(edit) if edit is not None else None
    except Exception as _fw_err:
        _fw_log("pmkeys.py:53", _fw_err)
        return None


def _alive(widget):
    try:
        widget.objectName()
        return True
    except RuntimeError as _fw_err:
        _fw_log("pmkeys.py:62", _fw_err)
        return False


def _on_change(widget, slot):
    """Calls slot after the panel's own handler of a value change."""
    name = widget.metaObject().className()
    if isinstance(widget, QtWidgets.QComboBox):
        widget.currentIndexChanged.connect(slot)
    elif isinstance(widget, QtWidgets.QAbstractButton):
        widget.toggled.connect(slot)
    elif "QuantitySpinBox" in name:
        if not QtCore.QObject.connect(widget, QtCore.SIGNAL("valueChanged(double)"), slot):
            widget.editingFinished.connect(slot)
    elif isinstance(widget, QtWidgets.QDoubleSpinBox) or isinstance(widget, QtWidgets.QSpinBox):
        widget.valueChanged.connect(slot)


class PickKeeper(QtCore.QObject):
    """Turns picking back on after FreeCAD turned it off for a value change."""

    def __init__(self, view, button):
        super().__init__(view)
        self.button = button
        self.armed = button.isChecked()
        self.user = False
        button.toggled.connect(self._toggled)
        button.installEventFilter(self)

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        kind = event.type()
        if kind == QtCore.QEvent.MouseButtonRelease or (
                kind == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Space, QtCore.Qt.Key_Return)):
            self.user = True
            QtCore.QTimer.singleShot(0, self._user_done)
        return False

    def _user_done(self):
        self.user = False

    def _toggled(self, on):
        if on or self.user:
            self.armed = on

    def rearm(self, *args):
        button = self.button
        if self.armed and _alive(button) and button.isEnabled() and not button.isChecked():
            button.setChecked(True)   # FreeCAD's own toggled handler starts picking again


def nothing_picked():
    """The hint to show when the open Fillet or Chamfer has no items, else None."""
    obj = _editing()
    hint = PICKED_DRESSUPS.get(obj.TypeId) if obj is not None else None
    if hint is None or getattr(obj, "UseAllEdges", False):
        return None
    base = obj.Base
    return hint if base is None or not base[1] else None


def no_axis():
    """The hint to show when the open Revolve has no usable axis, else None."""
    obj = _editing()
    if obj is None or obj.TypeId not in REVOLVES:
        return None
    from . import revolvepm
    if revolvepm.waiting_for_axis(obj):
        return NO_AXIS
    hint = revolvepm.missing_end(obj)
    if hint:
        return hint
    if revolvepm.excessive_sweep(obj):
        return revolvepm.SWEEP_LIMIT
    try:
        axis = obj.ReferenceAxis
        if not axis or axis[0] is None:
            return NO_AXIS
        if "Touched" in obj.State:
            obj.Document.recompute()
        from . import axisside
        hint = axisside.refusal(obj)    # before FreeCAD's own error: it says what to do about it
        if hint or obj.isValid():
            return hint
        return obj.getStatusString() or NO_AXIS
    except Exception as _fw_err:
        _fw_log("pmkeys.py:145", _fw_err)
        return None


PIPES = ("PartDesign::AdditivePipe", "PartDesign::SubtractivePipe")
LOFTS = ("PartDesign::AdditiveLoft", "PartDesign::SubtractiveLoft")


def half_specified():
    """The hint when the open Sweep or Loft still lacks what FreeCAD cannot build without (OK
    then shows FreeCAD's modal "Input error", and on the PC crashed it), else None (pkg99)."""
    obj = _editing()
    if obj is None:
        return None
    try:
        if obj.TypeId in PIPES:
            if _empty_link(obj.Profile):
                return "Select the profile first."
            if _empty_link(obj.Spine):
                return "Select the path first."
        elif obj.TypeId in LOFTS:
            if _empty_link(obj.Profile):
                return "Select the profiles first."
            if not obj.Sections:
                return "Select a second profile first."
    except Exception as _fw_err:
        _fw_log("pmkeys.py:171", _fw_err)
        return None
    return None


def _empty_link(link):
    if link is None:
        return True
    if isinstance(link, (list, tuple)):
        return link[0] is None
    return False


REQUIRED_BOXES = ("SWStyle_SweepProfile", "SWStyle_SweepPath", "SWStyle_LoftProfiles", "SWStyle_BoundaryDir1")


def empty_box(window):
    """The hint when the page still waits for a pick in an empty selection box (the pink one):
    OK then would hand FreeCAD a feature without its path or profile (Sweep: "No spine linked",
    a modal error; Loft on the PC: a crash), where SolidWorks just says what it needs (pkg99)."""
    if window is None:
        return None
    try:
        boxes = window.findChildren(QtWidgets.QListWidget)
    except Exception as _fw_err:
        _fw_log("pmkeys.py:196", _fw_err)
        return None
    for box in boxes:
        try:
            if not box.isVisible() or box.count() or not (box.property("swNeed") or box.objectName() in REQUIRED_BOXES):
                continue
            name = (box.toolTip() or "").split("\n")[0].strip().rstrip(".")
            if not name:
                name = box.objectName().replace("SWStyle_", "").replace("SW", "")
            name = name.split(":")[0].strip()
            if " " not in name and any(c.isupper() for c in name[1:]):
                return MISSING      # pkg432: an internal name ("axisSelections"), not words to show
            return "Select the %s first." % (name[:1].lower() + name[1:])
        except RuntimeError as _fw_err:
            _fw_log("pmkeys.py:208", _fw_err)
            continue
    return None


CROSSING = "The sketch has self-intersecting contours: a profile crosses itself. Fix the sketch first."
NO_SOLID = "The feature would give no solid (it has no volume). Change the values or the sketch."
BAD_SOLID = "The feature would give a self-intersecting (invalid) solid. Change the values, the profile or the path."
ADDSUB = ("PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Revolution", "PartDesign::Groove",
          "PartDesign::AdditivePipe", "PartDesign::SubtractivePipe", "PartDesign::AdditiveLoft",
          "PartDesign::SubtractiveLoft", "PartDesign::AdditiveHelix", "PartDesign::SubtractiveHelix")


def _crosses_itself(shape, tol=1e-6):
    """True when a wire of a profile crosses or touches itself away from the ends its edges share
    (a bow-tie), which SolidWorks refuses as a self-intersecting contour."""
    for wire in shape.Wires:
        edges = wire.Edges
        if len(edges) < 3 or len(edges) > 400:
            continue
        boxes = []
        for e in edges:
            bb = e.BoundBox
            bb.enlarge(10 * tol)
            boxes.append(bb)
        for i, a in enumerate(edges):
            for j in range(i + 1, len(edges)):
                b = edges[j]
                if not boxes[i].intersect(boxes[j]):
                    continue
                shared = [v for v in a.Vertexes for w in b.Vertexes if v.Point.distanceToPoint(w.Point) <= tol]
                try:
                    dist, pairs, _info = a.distToShape(b)
                except Exception:
                    continue
                if dist > tol:
                    continue
                for p, q in pairs:
                    if not any(p.distanceToPoint(v.Point) <= 10 * tol for v in shared):
                        return True
    return False


def _profiles(obj):
    out = []
    for name in ("Profile", "Sections"):
        link = getattr(obj, name, None)
        if link is None:
            continue
        items = link if isinstance(link, list) else [link]
        for item in items:
            o = item[0] if isinstance(item, tuple) else item
            if o is not None and hasattr(o, "Shape") and o.isDerivedFrom("Sketcher::SketchObject"):
                out.append(o)
    return out


def _sound(obj):
    """The open feature's own solid and its result are both right."""
    from . import importcheck
    return importcheck.sound(obj.AddSubShape) and (obj.Shape.isNull() or importcheck.sound(obj.Shape))


def bad_result():
    """rv31: the hint when the open Extrude, Revolve, Sweep or Loft would leave a feature SolidWorks
    refuses: a profile that crosses itself, no solid at all (a bow-tie swept), or an invalid,
    self-intersecting solid (a path tighter than the profile). FreeCAD builds those without an error,
    so OK kept them in the tree. Else None (FreeCAD's own errors keep their own message)."""
    obj = _editing()
    if obj is None or obj.TypeId not in ADDSUB:
        return None
    try:
        for sk in _profiles(obj):
            if _crosses_itself(sk.Shape):
                return CROSSING
        if "Touched" in obj.State:
            obj.Document.recompute()
        if not obj.isValid():
            return None
        from . import uptoends
        if uptoends.text(obj):      # (0.5.5) it does not end on the face it goes up to
            return uptoends.text(obj)
        from . import importcheck
        if getattr(obj, importcheck.WRONG, ""):     # (0.5.5) part of the model is missing: secondtry found no way
            return getattr(obj, importcheck.WRONG)
        tool = getattr(obj, "AddSubShape", None)
        if tool is None or tool.isNull():
            return None
        if not tool.Solids or tool.Volume <= 1e-9:
            return NO_SOLID
        if not _sound(obj):
            # The features after this one share its faces, and building them can damage those (OpenCascade changes them in
            # place): the extrude is right, only what is left of it is not. Judge it as it comes out by itself. The damage can
            # reach its sketch too (corners of millimetres), and an extrude of that is sound but has a wrong volume.
            for sk in _profiles(obj):
                sk.recompute()
            obj.recompute()
            if obj.isValid() and not _sound(obj):
                return BAD_SOLID
    except Exception as _fw_err:
        _fw_log("pmkeys.py:bad_result", _fw_err)
    return None


FAILED = "The feature could not be made with these settings: change them, or Cancel."
# FreeCAD's words for a failed page -> plain words (pkg429)
FAILED_WORDS = (("Finding axis failed", "Place the hole first: a point or a circle on the face gives its position."),)


def failed_result():
    """pkg429: the reason, in the page's warning box, when the open feature is in error, else None.
    FreeCAD's own pages (Hole on a face with no positions) took OK, kept the page open and said
    nothing; SolidWorks says why in the PropertyManager."""
    obj = _editing()
    if obj is None or not getattr(obj, "TypeId", "").startswith("PartDesign::") or obj.TypeId == "PartDesign::Body":
        return None
    try:
        if "Touched" in obj.State:
            obj.Document.recompute()
        if obj.isValid():
            return None
        text = obj.getStatusString() or ""
        for raw, plain in FAILED_WORDS:
            if raw in text:
                return plain
        try:
            from . import rebuilderrors
            text = rebuilderrors.describe(obj, text) or text
        except Exception as _fw_err:
            _fw_log("pmkeys.py:failed-words", _fw_err)
        return text.strip() or FAILED
    except Exception as _fw_err:
        _fw_log("pmkeys.py:failed_result", _fw_err)
        return None


MISSING = "This page still needs input above."
BLOCKED = "Correct the value marked in red first."


def missing(window):
    """What a page whose OK is not ready still needs, in SolidWorks' words where we know them."""
    hint = empty_box(window)
    if hint:
        return hint
    try:
        for box in window.findChildren(QtWidgets.QListWidget):
            if box.isVisible() and not box.count() and box.isEnabled():
                group = box.parentWidget()
                while group is not None and not isinstance(group, QtWidgets.QGroupBox):
                    group = group.parentWidget()
                name = group.title().replace("&", "").strip() if group is not None else ""
                if name and " " not in name and any(c.isupper() for c in name[1:]):
                    name = ""       # pkg432: an internal name ("axisSelections"), not a title to show
                if name:
                    return "Select the %s first." % (name[:1].lower() + name[1:])
    except Exception as _fw_err:
        _fw_log("pmkeys.py:missing", _fw_err)
    return MISSING


def rebuilding():
    """The part is being rebuilt. FreeCAD lets events through during a rebuild (so Esc can stop
    it), so an Enter, a click on OK or a queued timer can arrive while a page's preview is still
    building; closing the page then deleted the widgets the rebuild returns into (the tray
    tutorial's Linear Pattern crashed FreeCAD that way). So did a depth, Tab and the green check
    right after each other: a page's feature rebuilds alone, and marks no document."""
    from . import safetimer
    return safetimer.rebuilding()


def when_idle(fn, widget=None, tries=0):
    """Run fn now, or as soon as the rebuild in progress is done (as SolidWorks finishes the
    preview before it takes OK). A widget that is gone by then cancels it."""
    if rebuilding() and tries < 1200:          # 3 minutes at most
        QtCore.QTimer.singleShot(150, lambda: when_idle(fn, widget, tries + 1))
        return False
    if widget is not None and not _alive(widget):
        return False
    fn()
    return True


_PRESSING = []


def press(native):
    """Click the page's own OK or Cancel, one at a time. FreeCAD lets events through while that click still rebuilds
    the part, so the second half of a double-click (or a second Esc) closed the page a second time under the first
    and FreeCAD crashed. Such a click is dropped, not queued."""
    if _PRESSING or not _alive(native):
        return False
    _PRESSING.append(True)
    try:
        native.click()
    finally:
        del _PRESSING[:]
    return True


class _ExactSizes:
    """OK on a box, cylinder or another primitive (Part or Part Design): FreeCAD writes the sizes to the feature as
    its fields show them, so 10.125 mm became 10.12 mm for good, with nothing typed. The size the feature had when
    OK was pressed goes back in at that moment, in the same undo step."""

    KINDS = ("Part::Primitive", "PartDesign::FeaturePrimitive")

    def __init__(self, feature):
        self.feature = None
        self.sizes = {}
        try:
            if feature is None or not any(feature.isDerivedFrom(kind) for kind in self.KINDS):
                return
            for name in feature.PropertiesList:
                value = feature.getPropertyByName(name)
                if isinstance(value, App.Units.Quantity) or name == "Placement":
                    self.sizes[name] = value
            self.feature = feature
            App.addDocumentObserver(self)
        except Exception as error:
            _fw_log("pmkeys.exact_sizes", error)

    def slotChangedObject(self, obj, prop):
        if obj is not self.feature or prop not in self.sizes:
            return
        try:
            exact, now = self.sizes[prop], obj.getPropertyByName(prop)
            if prop == "Placement":
                if self._rounded_place(exact, now):
                    setattr(obj, prop, exact)
            elif now.Value != exact.Value and abs(App.Units.Quantity(exact.UserString).Value - now.Value) < 1e-9:
                setattr(obj, prop, exact)       # only the rounding of FreeCAD's own text, never another value
        except Exception as error:
            _fw_log("pmkeys.exact_size", error)

    @staticmethod
    def _rounded_place(exact, now):
        """now is exact with its position, angle and axis rounded, as the Location fields of a Part primitive write them."""
        from math import degrees

        def numbers(place):
            turn = place.Rotation
            return list(place.Base) + [degrees(turn.Angle)] + list(turn.RawAxis)
        old, new = numbers(exact), numbers(now)
        places = next((n for n in range(9) if all(abs(x - round(x, n)) < 1e-8 for x in new)), None)
        return places is not None and old != new and all(abs(x - y) <= 0.5 * 10 ** -places + 1e-8 for x, y in zip(old, new))

    def done(self):
        if self.feature is not None:
            self.feature = None
            App.removeDocumentObserver(self)


def accept(native):
    """The green check: press the panel's OK unless SolidWorks would just wait for picks, or a
    field on the page cannot be read (pmmessage). OK is never greyed (NO DEAD CONTROLS): pressed
    before the page is ready it says in red what is still missing."""
    if _PRESSING:
        return
    if rebuilding():
        when_idle(lambda: accept(native), native)
        return
    from . import pmmessage
    window = None
    try:
        window = native.window()
    except Exception as _fw_err:
        _fw_log("pmkeys.py:219", _fw_err)
    try:
        if pmmessage.blocked(window) or pmmessage.blocked(pmmessage._view_of(native)):
            Gui.getMainWindow().statusBar().showMessage(BLOCKED, 4000)
            return
    except Exception as _fw_err:
        _fw_log("pmkeys.py:214", _fw_err)
    hint = nothing_picked() or no_axis() or half_specified() or empty_box(window)
    if hint is None:
        # A click on the check may leave focus in the field. Its first
        # validation can occur here. Check the newly built solid only
        # after collecting that edit, and never accept an invalid value.
        take_typed()
        if not _alive(native):
            return
        if pmmessage.blocked(window) or pmmessage.blocked(pmmessage._view_of(native)):
            Gui.getMainWindow().statusBar().showMessage(BLOCKED, 4000)
            return
        from . import importcheck       # (0.5.5) a result that is wrong on an imported body
        hint = importcheck.refusal(_editing()) or bad_result()
    if hint is None and not native.isEnabled():
        hint = missing(window)
    if hint is None:
        hint = failed_result()
    if hint is None:
        feature = _editing()
        sizes = _ExactSizes(feature)
        try:
            press(native)
        finally:
            sizes.done()
        _release_axis(feature)
        return
    try:
        Gui.getMainWindow().statusBar().showMessage(hint, 4000)
    except Exception as _fw_err:
        _fw_log("pmkeys.py:227", _fw_err)
    try:
        pmmessage.notice(window, hint)
    except Exception as _fw_err:
        _fw_log("pmkeys.py:231", _fw_err)


def _release_axis(feature):
    """Drop only the accepted sketch axis, leaving other selections alone."""
    if feature is None:
        return
    try:
        if feature.TypeId not in REVOLVES or Gui.Control.activeDialog() or _editing() is not None:
            return
        axis = feature.ReferenceAxis
        if not axis or len(axis[1]) != 1 or not axis[1][0].startswith("Edge"):
            return
        sk = axis[0]
        if sk is None or sk.TypeId != "Sketcher::SketchObject":
            return
        doc, name, edge = sk.Document.Name, sk.Name, axis[1][0]
        # The viewport can pick Body -> Sketch.Edge4. The resolved selection
        # reads Sketch -> Edge4, but removal needs the original path.
        for item in Gui.Selection.getSelectionEx(doc, 0):
            for sub in item.SubElementNames:
                # FreeCAD 26.3 can insert a persistent tag such as ;g4;SKT.
                path = [item.ObjectName] + [s for s in sub.split(".") if not s.startswith(";")]
                if path[-2:] == [name, edge]:
                    Gui.Selection.removeSelection(doc, item.ObjectName, sub)
    except (AttributeError, RuntimeError, TypeError) as error:
        _fw_log("pmkeys.py:release axis", error)


def take_typed():
    """A number still being typed when the check is clicked counts, as in SolidWorks: the page's
    fields take a value when the typing ends, and a click on the check does not end it (the Rib
    PM's Thickness typed as 6 and OK'd built a 10 mm rib)."""
    try:
        from PySide import QtWidgets
        for dock in Gui.getMainWindow().findChildren(QtWidgets.QDockWidget):
            if not dock.isVisible():
                continue        # the Tasks / Combo View dock, or the left pane that holds the PM
            for spin in dock.findChildren(QtWidgets.QAbstractSpinBox):
                if spin.isVisible() and spin.isEnabled() and not spin.keyboardTracking() and EnterKey._typing(spin):
                    spin.interpretText()
                    if EnterKey._typing(spin) and spin.metaObject().className().startswith("Gui::"):
                        spin.clearFocus()       # FreeCAD 26.3's own quantity boxes take typed text only on Enter or focus out
            cell = QtWidgets.QApplication.focusWidget()
            table = cell.parent() if cell is not None and dock.isAncestorOf(cell) else None
            if table is not None and isinstance(table.parent(), QtWidgets.QAbstractItemView):
                cell.clearFocus()       # a cell of the page's table (Table Driven Pattern) takes its text when it loses the focus
    except Exception as _fw_err:
        _fw_log("pmkeys.py:take_typed", _fw_err)


NO_NEGATIVE = {"lengthEdit": "depth", "lengthEdit2": "depth"}
ANGLES = ("revolveAngle", "revolveAngle2")
DEPTH_RANGE = "Please enter a number greater than or equal to 0.0001 and less than or equal to 1000000."
ANGLE_RANGE = "Please enter a number greater than or equal to 0\u00b0 and less than or equal to 360\u00b0."


def _balloon(field, text):
    """SolidWorks' field check: a balloon tip at the field, the text left selected, focus kept."""
    try:
        edit = field.lineEdit()
        QtWidgets.QToolTip.showText(field.mapToGlobal(QtCore.QPoint(field.width() // 2, field.height())), text, field,
                                    QtCore.QRect(), 5000)
        if edit is not None:
            QtCore.QTimer.singleShot(0, edit.selectAll)
        field.setFocus()
    except Exception as _fw_err:
        _fw_log("pmkeys.py:balloon", _fw_err)


def _refused_key(field, event):
    """SolidWorks refuses a negative depth and a revolve angle outside 0 to 360 with a balloon at the
    field (live read 14). FreeCAD's fields dropped the minus sign or the digit that goes over 360
    without a word (-5 became 5, 720 became 72): the key is refused with SolidWorks' balloon instead."""
    try:
        name = field.objectName()
        text = event.text()
        if not text or (name not in NO_NEGATIVE and name not in ANGLES):
            return False
        hint = None
        if text == "-":
            hint = DEPTH_RANGE if name in NO_NEGATIVE else ANGLE_RANGE
        elif name in ANGLES and text.isdigit():
            edit = field.lineEdit()
            cur = edit.text()
            if edit.hasSelectedText():
                a = edit.selectionStart()
                cur = cur[:a] + text + cur[a + len(edit.selectedText()):]
            else:
                a = edit.cursorPosition()
                cur = cur[:a] + text + cur[a:]
            import re
            m = re.match(r"\s*([0-9]+(?:[.,][0-9]*)?)", cur)
            if m and float(m.group(1).replace(",", ".")) > 360.0:
                hint = ANGLE_RANGE
        if hint is None:
            return False
        _balloon(field, hint)
        return True
    except Exception as _fw_err:
        _fw_log("pmkeys.py:refused_key", _fw_err)
        return False


DEPTH_MIN = 0.0001      # mm, the low end of SolidWorks' depth range (DEPTH_RANGE)


def _depth_floor(field, event):
    """SolidWorks: Down, Page Down or a wheel notch toward you stops a depth box at its smallest
    positive value; the side is flipped with Reverse Direction, never by stepping below zero.
    FreeCAD's quantity box stepped 5 mm to -5 mm. True when the step was taken here."""
    try:
        if field.objectName() not in NO_NEGATIVE:
            return False
        kind = event.type()
        if kind == QtCore.QEvent.Wheel:
            if event.angleDelta().y() >= 0:
                return False
            notches = max(1, abs(event.angleDelta().y()) // 120)
        elif kind == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Down, QtCore.Qt.Key_PageDown):
            notches = 10 if event.key() == QtCore.Qt.Key_PageDown else 1
        else:
            return False
        value = field.property("rawValue")
        step = field.property("singleStep")
        if value is None or step is None:
            return False
        value, step = float(value), float(step)
        if value - step * notches >= DEPTH_MIN - 1e-12:
            return False            # an ordinary step: FreeCAD's box takes it
        if value > DEPTH_MIN + 1e-12:
            field.setProperty("rawValue", DEPTH_MIN)
        event.accept()
        return True
    except Exception as _fw_err:
        _fw_log("pmkeys.py:depth_floor", _fw_err)
        return False


class EnterKey(QtCore.QObject):
    """Enter takes a typed value and presses OK."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.seen = {}

    @staticmethod
    def _typing(field):
        """The field holds typed text its value has not taken yet (pkg106: a focus round trip
        between the typing and Enter re-read the text as seen, and Enter was OK with the old
        value)."""
        try:
            edit = field.lineEdit()
            return edit is not None and edit.isModified()
        except Exception:
            return False

    def eventFilter(self, field, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        kind = event.type()
        if kind == QtCore.QEvent.FocusIn:
            if not self._typing(field):
                self.seen[id(field)] = field.text()
        elif kind == QtCore.QEvent.KeyPress and _refused_key(field, event):
            return True
        elif kind in (QtCore.QEvent.KeyPress, QtCore.QEvent.Wheel) and _depth_floor(field, event):
            return True
        elif kind == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            # SolidWorks: Enter in a field takes the typed value AND is OK ("type 40 and press Enter" finishes the
            # Extrude in its tutorials; walks of T1, T5-T7 and the mug all expected it). Before, the first Enter
            # only took the value and a second one was needed.
            if self._typing(field):
                # the field takes its typed value on this Return itself (FreeCAD's quantity boxes commit there), then OK
                QtCore.QTimer.singleShot(0, lambda: self._take(field))
                QtCore.QTimer.singleShot(200, self.accept)
                return False
            QtCore.QTimer.singleShot(0, self.accept)
            return True
        return False

    def _take(self, field):
        """A field that did not take the typed text on its Return (a plain spin box): read it now."""
        try:
            if _alive(field) and self._typing(field):
                field.interpretText()
        except Exception as _fw_err:
            _fw_log("pmkeys:enter", _fw_err)

    def _record(self, field):
        if _alive(field):
            self.seen[id(field)] = field.text()

    def accept(self):
        roles = QtWidgets.QDialogButtonBox
        for box in self.view.findChildren(QtWidgets.QDialogButtonBox):
            for button in box.buttons():
                if box.buttonRole(button) == roles.AcceptRole and not button.isHidden():
                    accept(button)              # not ready: says in red what is missing, as the header OK
                    return


def _own_feature(obj):
    """FreeWorks' own Part feature (Flatten, the surface features...): a python feature of ours."""
    try:
        return obj.TypeId.endswith("Python") and type(obj.Proxy).__module__.split(".")[0] in ("swstyle", "smcore")
    except Exception:
        return False


def install(view):
    obj = _editing()
    if obj is not None and (not obj.TypeId.startswith("PartDesign::") or obj.TypeId == "PartDesign::Body") \
            and not _own_feature(obj):
        return
    if obj is None:
        # FreeWorks' own pages (Fillet, Plane, Linear Pattern...) edit no object: their fields
        # get the Enter key too (pkg106: Enter in the Fillet radius never reached OK)
        from . import pmconfirm
        if not pmconfirm.open():
            return
    keeper = _keepers.get(id(view))
    button = view.findChild(QtWidgets.QToolButton, PICK_BUTTON)
    if obj is not None and button is not None and (keeper is None or not _alive(keeper.button) or keeper.button is not button):
        keeper = _keepers[id(view)] = PickKeeper(view, button)
    enter = view.findChild(EnterKey)
    if enter is None:
        enter = EnterKey(view)
    for widget in view.findChildren(QtWidgets.QWidget):
        if widget.property(DONE) or not widget.isVisible():
            continue
        if widget.objectName() in (PICK_BUTTON, ALL_EDGES) or widget.objectName().startswith("SWStyle"):
            continue
        if isinstance(widget, (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox, QtWidgets.QCheckBox)):
            widget.setProperty(DONE, True)
            if keeper is not None:
                _on_change(widget, keeper.rearm)
            if isinstance(widget, QtWidgets.QAbstractSpinBox):
                widget.installEventFilter(enter)
                if widget.hasFocus():
                    enter.seen[id(widget)] = widget.text()
    if obj is not None:
        _start_depth(view, obj)


class _InitialDepth:
    """Seed a new extrusion after the command sets its default, before the first solid."""

    def __init__(self, sketch, kind, depth):
        self.sketch = sketch
        self.kind = kind
        self.depth = depth
        self.feature = None
        self._seeded = self._ready = self._writing = self._repeat = None

    def slotCreatedObject(self, obj):
        if obj.TypeId == self.kind and obj.Document is self.sketch.Document:
            self.feature = obj

    def _seed_normal(self, obj):
        # 26.3 creates the first solid, writes N_Axis and computes the
        # identical solid again, then computes the actual edit preview.
        # Put the normal on the new feature before the first solve.
        if (App.Version()[:2] != ["26", "3"] or self.sketch.TypeId != "Sketcher::SketchObject"
                or obj.ReferenceAxis is not None or obj.UseCustomVector):
            return
        obj.ReferenceAxis = (self.sketch, ["N_Axis"])
        self._seeded = obj

    def _normal(self, obj):
        return (obj.ReferenceAxis == (self.sketch, ["N_Axis"]) and not obj.UseCustomVector
                and obj.Type == "Length" and obj.Length.Value == self.depth
                and not obj.ExpressionEngine and obj.isValid() and not obj.Shape.isNull())

    def slotRecomputedDocument(self, doc):
        obj, self._seeded = self._seeded, None
        if obj is None:
            return
        try:
            if (doc is obj.Document and "Up-to-date" in obj.State and not obj.MustExecute
                    and self._normal(obj)):
                self._ready = obj
        except Exception as error:
            _fw_log("pmkeys.seed_result", error)

    def slotBeforeChangeObject(self, obj, prop):
        # A second edit, including a nested observer write, invalidates
        # the candidate. Never clear pending work on another object.
        if obj is self._repeat or obj is self._writing:
            self._repeat = self._writing = None
        if obj is not self._ready:
            return
        self._ready = None
        try:
            if (prop == "ReferenceAxis" and "Up-to-date" in obj.State
                    and not obj.MustExecute and self._normal(obj)):
                self._writing = obj
        except Exception as error:
            _fw_log("pmkeys.before_axis", error)

    def slotChangedObject(self, obj, prop):
        if obj is not self._writing:
            return
        self._writing = None
        try:
            if prop == "ReferenceAxis" and not obj.MustExecute and self._normal(obj):
                self._repeat = obj
        except Exception as error:
            _fw_log("pmkeys.after_axis", error)

    def _finish_normal(self, doc):
        obj, self._repeat = self._repeat, None
        if obj is None:
            return
        try:
            if (obj.Document is doc and doc is App.ActiveDocument and self._normal(obj)
                    and obj.MustExecute and "Touched" in obj.State
                    and all("Up-to-date" in dep.State and not dep.MustExecute for dep in obj.OutList)):
                # The only change since the successful solve was another
                # assignment of exactly the same link. The native document
                # recompute and subsequent edit-mode solve both still run.
                obj.purgeTouched()
        except Exception as error:
            _fw_log("pmkeys.finish_axis", error)

    def slotBeforeRecomputeDocument(self, doc):
        self._finish_normal(doc)
        obj = self.feature
        if obj is None:
            return
        try:
            if doc is not obj.Document or doc is not App.ActiveDocument:
                return
            profile = obj.Profile
            if isinstance(profile, tuple):
                profile = profile[0]
            if profile is not self.sketch:
                return
            self.feature = None
            if obj.Type != "Length" or not obj.Shape.isNull() or obj.ExpressionEngine:
                return
            if self.depth <= 0:
                # No remembered depth. Keep the native command default.
                self.depth = obj.Length.Value
                if self.depth <= 0:
                    return
            if obj.Length.Value != self.depth:
                obj.Length = self.depth
            if obj.Length.Value == self.depth:
                # Do not overwrite input typed before the first panel refresh.
                if _observer is not None:
                    _observer.forget_depth(obj)
                self._seed_normal(obj)
        except Exception as exc:
            _fw_log("pmkeys.initial_depth", exc)


def _launch_extrusion(native, sketch):
    """Batch intermediate window repaints during the native Pad/Pocket setup."""
    window = Gui.getMainWindow()
    if (native not in ("PartDesign_Pad", "PartDesign_Pocket")
            or window is None or not window.isVisible() or not window.updatesEnabled()
            or QtWidgets.QApplication.activeModalWidget() is not None
            or sketch is None or App.ActiveDocument is not sketch.Document):
        return Gui.runCommand(native, 0)

    # Repainting the OpenGL widget alone still composites the whole window
    # for every intermediate recompute. Keep all recomputes and observers.
    # A nested event loop (e.g. a modal question) must be able to repaint
    # even when the synchronous command has not returned.
    pending = True

    def resume():
        nonlocal pending
        if pending:
            pending = False
            try:
                window.setUpdatesEnabled(True)
            except RuntimeError as error:
                _fw_log("pmkeys.resume", error)

    # FreeCAD processes timers during a long rebuild even without a
    # nested event loop. A single timeout can show the edge-on workpiece
    # and an empty tree between recomputes. Check for an actual dialog
    # or nested loop, with an upper bound when events are being serviced.
    level = getattr(QtCore.QThread.currentThread(), "loopLevel", None)
    start_level = level() if level else None
    clock = QtCore.QElapsedTimer()
    clock.start()

    def check_dialog():
        if not pending:
            return
        if (clock.elapsed() >= 1500 or QtWidgets.QApplication.activeModalWidget() is not None
                or start_level is None or level() > start_level):
            resume()
        else:
            QtCore.QTimer.singleShot(100, check_dialog)

    window.setUpdatesEnabled(False)
    try:
        QtCore.QTimer.singleShot(100 if level else 450, check_dialog)
        return Gui.runCommand(native, 0)
    finally:
        resume()


def _first_layers(view, feature, sketch):
    """Have the profile and shaded solid ready for the first panel paint."""
    from . import pmpreview, previewstyle
    if (view is None or not view.isVisible() or not feature.isValid()
            or feature.Shape.isNull() or _editing() is not feature):
        return
    pmpreview.show_now(view)
    previewstyle.show_now(feature, sketch)


def _open_panel(sketch, kind):
    """Prepare the new extrusion page before the first window composition."""
    from . import propertymanager, shell
    feature = _editing()
    if (feature is None or feature.TypeId != kind or sketch is None
            or App.ActiveDocument is not sketch.Document):
        return
    profile = feature.Profile
    if (profile[0] if isinstance(profile, tuple) else profile) is not sketch:
        return
    host = shell.shell()
    pane = getattr(host, "left_pane", None)
    page = pane.pages.get("Tasks") if pane is not None else None
    window = Gui.getMainWindow()
    if (page is None or not page.isVisible() or not window.updatesEnabled()
            or QtWidgets.QApplication.activeModalWidget() is not None):
        return
    # The header installs the camera and rows. Let Qt lay out its newly
    # shown controls before repainting, without pumping a nested event loop.
    def repaint():
        if _alive(window):
            window.setUpdatesEnabled(True)

    queued = False
    window.setUpdatesEnabled(False)
    try:
        if propertymanager.style(page):
            _first_layers(propertymanager._view(page), feature, sketch)
            QtCore.QTimer.singleShot(0, repaint)
            queued = True
    finally:
        if not queued:
            repaint()


def run_extrusion(native, sketch):
    """Only observe a Pad or Pocket command launched from an open sketch."""
    kind = {"PartDesign_Pad": "PartDesign::Pad", "PartDesign_Pocket": "PartDesign::Pocket"}.get(native)
    depth = paths.params().GetFloat(DEPTHS[kind], 0.0) if kind else 0.0
    observe = kind and (depth > 0 or App.Version()[:2] == ["26", "3"])
    seed = _InitialDepth(sketch, kind, depth) if observe else None
    if seed is not None:
        App.addDocumentObserver(seed)
    try:
        result = _launch_extrusion(native, sketch)
    finally:
        if seed is not None:
            App.removeDocumentObserver(seed)
    if kind is not None:
        try:
            _open_panel(sketch, kind)
        except Exception as error:
            _fw_log("pmkeys.open_panel", error)
    return result


def _start_depth(view, obj):
    if _observer is None or not _observer.take_depth(obj):
        return
    depth = paths.params().GetFloat(DEPTHS[obj.TypeId], 0.0)
    field = view.findChild(QtWidgets.QWidget, "lengthEdit")
    if depth > 0 and field is not None:
        field.setProperty("rawValue", depth)


def finished(doc_name, name):
    """The panel closed with OK: remember the depth for the next Extrude or Cut."""
    try:
        obj = App.getDocument(doc_name).getObject(name)
    except Exception:
        return
    from . import bossthrough
    if obj is None or bossthrough.owns(obj, "Length"):
        return      # Through All: nobody typed that depth
    if obj.TypeId in DEPTHS and obj.Type in ("Length", "TwoLengths"):
        paths.params().SetFloat(DEPTHS[obj.TypeId], float(obj.Length.Value))


def forget(view):
    _keepers.pop(id(view), None)


class _Observer:
    """New Extrudes and Cuts start at the last depth. Ones read from a file (opening a part, or
    pasting / importing features) keep their own: the first Edit Feature of a pad in an opened part
    took the last depth of another part, and Cancel kept it (robustness run 240)."""

    def __init__(self):
        self.restoring = set()
        self.pending = None

    def forget_depth(self, obj):
        if self.pending is not None and self.pending[0] is obj:
            self.pending = None

    def take_depth(self, obj):
        # Native creation and the first panel refresh must belong to the
        # same transaction. A rebuilt import also emits slotCreatedObject.
        if self.pending is None or self.pending[0] is not obj:
            return False
        _, transaction = self.pending
        self.pending = None
        try:
            active = App.getActiveTransaction()
            return bool(active and active[1] == transaction
                        and obj.Document is App.ActiveDocument
                        and obj.Type == "Length" and not obj.ExpressionEngine
                        and getattr(obj, "SideType", "") != "Two sides")
        except Exception as error:
            _fw_log("pmkeys.depth_transaction", error)
            return False

    def slotDeletedObject(self, obj):
        self.forget_depth(obj)

    def slotDeletedDocument(self, doc):
        self.pending = None
        self.restoring.discard(doc.Name)

    def slotUndoDocument(self, doc):
        self.pending = None

    def slotRedoDocument(self, doc):
        self.pending = None

    def slotStartRestoreDocument(self, doc):
        self.pending = None
        self.restoring.add(doc.Name)

    def slotFinishRestoreDocument(self, doc):
        self.restoring.discard(doc.Name)

    def slotCreatedObject(self, obj):
        if obj.TypeId not in DEPTHS:
            return
        self.pending = None
        doc = obj.Document
        if (doc.Name in self.restoring or getattr(doc, "Restoring", False)
                or getattr(doc, "Transacting", False)):
            return
        try:
            active = App.getActiveTransaction()
            if active and active[1] is not None:
                self.pending = (obj, active[1])
        except Exception as error:
            _fw_log("pmkeys.created_transaction", error)


_observer = None


class WheelGuard(QtCore.QObject):
    """The mouse wheel over a PM's spin box or drop-down that is not being edited scrolls the panel, as in SolidWorks:
    Qt's own fields took the wheel (and the focus) and changed their value or choice under the pointer while the
    user only meant to scroll a long PM. The field being edited (it has the focus) still steps with the wheel."""

    @staticmethod
    def _in_pane(widget):
        w = widget.parentWidget()
        while w is not None:
            if w.metaObject().className() == "Gui::TaskView::TaskView":
                return True
            w = w.parentWidget()
        return False

    @staticmethod
    def _in_tool_page(widget):
        """A sketch PropertyManager page (Line Properties, Circle, Sketch Fillet ...): sketchtoolpm / relationspm."""
        w = widget.parentWidget()
        while w is not None:
            if w.objectName() == "SWRelationsPM":
                return True
            w = w.parentWidget()
        return False

    def _unit_text(self, box):
        if isinstance(box, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
            # a box made before the add-on started (or by C++) keeps Qt's own setSuffix: spell it here once shown
            want = sw_suffix(box.suffix())
            if want != box.suffix() and not box.hasFocus() and self._in_pane(box):
                cls = QtWidgets.QDoubleSpinBox if isinstance(box, QtWidgets.QDoubleSpinBox) else QtWidgets.QSpinBox
                _qt_set_suffix.get(cls, cls.setSuffix)(box, want)
        elif box.inherits("Gui::QuantitySpinBox") and (self._in_pane(box) or self._in_tool_page(box)) \
                and not box.property("fw_deg_text"):
            edit = box.lineEdit()
            if edit is not None:
                box.setProperty("fw_deg_text", True)
                def select_length(b=box):
                    QtCore.QTimer.singleShot(0, lambda: _select_length(b))
                edit.selectionChanged.connect(select_length)
                select_length()
                edit.textEdited.connect(lambda *_a, b=box: _typing(b, True))
                edit.editingFinished.connect(lambda b=box: (_typing(b, False), QtCore.QTimer.singleShot(0, lambda: _deg_text(b))))
                edit.textChanged.connect(lambda *_a, b=box: QtCore.QTimer.singleShot(0, lambda: _deg_text(b)))
            # after the box's own showEvent: it rewrites the text in FreeCAD's spelling, and a text it
            # did not write sends valueChanged, so the open feature rebuilt once per field (speed-053e)
            QtCore.QTimer.singleShot(0, lambda b=box: _deg_text(b))

    def eventFilter(self, watched, event):
        try:
            if not isinstance(event, QtCore.QEvent):
                return False
            kind = event.type()
            if kind == QtCore.QEvent.Show and isinstance(watched, (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox)):
                # Qt gives a field the focus on a wheel turn (WheelFocus) before anyone sees the event: a PM field
                # takes the focus from a click or Tab only, so the wheel cannot start editing it
                if watched.focusPolicy() == QtCore.Qt.WheelFocus and self._in_pane(watched):
                    watched.setFocusPolicy(QtCore.Qt.StrongFocus)
                if fc_text_back(watched):
                    QtCore.QTimer.singleShot(0, lambda b=watched: _respell(b))
                self._unit_text(watched)
                return False
            if kind == QtCore.QEvent.KeyPress:
                if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
                    box = watched if isinstance(watched, QtWidgets.QAbstractSpinBox) else watched.parent()
                    if isinstance(box, QtWidgets.QAbstractSpinBox) and fc_text_back(box):       # as for FocusOut below
                        QtCore.QTimer.singleShot(0, lambda: _respell(box))
                return False
            if kind == QtCore.QEvent.FocusOut and isinstance(watched, QtWidgets.QAbstractSpinBox):
                # FreeCAD's box reads its text again as it loses the focus. It knows its own ("0.06 in") and keeps the
                # exact value. "0.06in" it takes for typed text: a depth of 1/16 in became 0.06 in when the page was
                # opened and OK was pressed.
                back = fc_text_back(watched)
                if watched.property("fw_deg_text"):
                    _typing(watched, False)
                    QtCore.QTimer.singleShot(0, lambda b=watched: _deg_text(b))
                elif back:
                    QtCore.QTimer.singleShot(0, lambda b=watched: _respell(b))
                return False
            if kind != QtCore.QEvent.Wheel:
                return False
            field = watched
            if not isinstance(field, (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox)):
                parent = field.parentWidget() if isinstance(field, QtWidgets.QWidget) else None
                if not isinstance(parent, (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox)):
                    return False
                field = parent
            if field.hasFocus() or (isinstance(field, QtWidgets.QComboBox) and field.view().isVisible()):
                return False
            area, w = None, field.parentWidget()
            while w is not None:
                if isinstance(w, QtWidgets.QScrollArea):
                    area = w
                if w.metaObject().className() == "Gui::TaskView::TaskView":
                    break
                w = w.parentWidget()
            if w is None or area is None:
                return False        # not in the task pane: Qt's own behaviour
            bar = area.verticalScrollBar()
            step = event.angleDelta().y()
            if step and bar.maximum() > 0:
                bar.setValue(bar.value() - int(step / 120.0 * bar.singleStep() * 3))
            return True
        except RuntimeError:
            return False
        except Exception as _fw_err:
            _fw_log("pmkeys.py:wheel", _fw_err)
            return False


# SolidWorks writes a PM value with its unit right after the number: "10.00mm", "45.00deg". Qt's boxes here were
# given " mm" and "°" (and FreeCAD's own quantity boxes write "°"), so one panel showed three spellings.
SW_SUFFIX = {" mm": "mm", " in": "in", "°": "deg", " °": "deg", " deg": "deg"}


def sw_suffix(suffix):
    """The suffix as SolidWorks spells it ("mm", "deg"); any other suffix as it is."""
    return SW_SUFFIX.get(suffix, suffix) if isinstance(suffix, str) else suffix


_qt_set_suffix = {}


def _wrap_suffix():
    """Every spin box written by FreeWorks code takes the SolidWorks spelling of its unit."""
    for cls in (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox):
        if cls in _qt_set_suffix:
            continue
        real = cls.setSuffix
        _qt_set_suffix[cls] = real

        def set_suffix(self, suffix, _real=real):
            return _real(self, sw_suffix(suffix))
        try:
            cls.setSuffix = set_suffix
        except Exception as _fw_err:
            _qt_set_suffix.pop(cls, None)
            _fw_log("pmkeys.py:suffix", _fw_err)


def _select_length(box):
    """Include the displayed length unit in a replacement of the complete number.

    Qt selects just 12.00 in 12.00mm. Typing 10mm then produced 10mmmm.
    Run after the native focus handler and unit formatting. Leave the caret,
    partial selections, equations and in-progress edits alone.
    """
    try:
        if not box.hasFocus() or box.property("fw_deg_typing"):
            return
        edit = box.lineEdit()
        if edit is None or edit.selectionStart() != 0:
            return
        picked = edit.selectedText()
        if (picked and any(ch.isdigit() for ch in picked)
                and all(ch in "0123456789.,+-' " for ch in picked)
                and edit.text()[len(picked):].strip() in ("mm", "cm", "m", "in", "ft", "um", "µm", "mil", "thou")):
            edit.selectAll()
    except RuntimeError:
        pass  # The task panel closed during the focus change.


FC_TEXT, SW_TEXT = "fw_fc_text", "fw_sw_text"


def remember_fc_text(edit, fc_text, sw_text):
    """A quantity field's text respelled the SolidWorks way (5.00mm, 0.00deg): keep FreeCAD's own spelling."""
    edit.setProperty(FC_TEXT, fc_text)
    edit.setProperty(SW_TEXT, sw_text)


def fc_text_back(box):
    """Before a Gui::QuantitySpinBox's showEvent: put FreeCAD's spelling back, signals held. showEvent writes
    FreeCAD's text again, and a text that changed sends valueChanged: the feature being edited rebuilt once per
    field each time its page showed (a Cut runs its boolean every time). The SolidWorks spelling comes back
    right after the show. Also before the box loses the focus or gets Enter, where it reads its text again.
    True when the text was put back."""
    try:
        if not box.inherits("Gui::QuantitySpinBox"):
            return False
        edit = box.lineEdit()
        if edit is None:
            return False
        sw_text, fc_text = edit.property(SW_TEXT), edit.property(FC_TEXT)
        if not sw_text or fc_text is None or edit.text() != sw_text or box.property("fw_deg_typing") or \
                edit.property("swtyping"):
            return False
        whole = edit.hasSelectedText() and edit.selectedText() == sw_text
        start, length, pos = edit.selectionStart(), len(edit.selectedText()), edit.cursorPosition()
        blocked = edit.blockSignals(True)
        try:
            edit.setText(fc_text)
            if whole:
                edit.selectAll()
            elif length and start >= 0:
                edit.setSelection(start, min(length, len(fc_text) - start))
            else:
                edit.setCursorPosition(min(pos, len(fc_text)))
        finally:
            edit.blockSignals(blocked)
        return True
    except RuntimeError:
        return False


def _respell(box):
    """The SolidWorks spelling again after fc_text_back and the box's showEvent."""
    try:
        if box.property("fw_deg_text"):
            _deg_text(box)
        else:
            from . import pmlayout
            pmlayout._close_unit(box.lineEdit())
    except RuntimeError:
        pass
    except Exception as error:
        _fw_log("pmkeys._respell", error)


def _deg_text(box):
    """A FreeCAD quantity box in a PM shows "360.00deg" rather than "360.00°" while it is not being typed in."""
    try:
        edit = box.lineEdit()
        if edit is None or box.property("fw_deg_typing"):
            return                  # the user is typing in it: leave their text alone
        text = edit.text()
        from . import pmlength
        spelled = pmlength.halves_up(box, text)
        if box.property("fw_bare_units"):
            # bareunits-1121: a sketch entity's PM (Line Properties, Circle, Point) writes a length with no unit
            # and an angle with the degree sign, "53.06442274" and "40.66173321°" (SW 2025 beginner video, Dark)
            spelled = spelled.replace(" °", "°").replace(" deg", "°").replace("deg", "°")
            for unit in (" mm", "mm", " in", "in"):
                if spelled.endswith(unit):
                    spelled = spelled[:-len(unit)]
                    break
        else:
            spelled = spelled.replace(" °", "deg").replace("°", "deg")
            for unit in (" mm", " in"):          # some FreeCAD unit schemas write "40.00 mm": SolidWorks writes 40.00mm
                if spelled.endswith(unit):
                    spelled = spelled[:-len(unit)] + unit.strip()
        if spelled != text:
            whole = edit.hasSelectedText() and edit.selectedText() == text
            picked = edit.selectedText() if edit.hasSelectedText() else ""
            start = edit.selectionStart()
            pos = edit.cursorPosition()
            number = re.match(r"-?[\d.,]+", text)
            rounded = re.match(r"-?[\d.,]+", spelled)
            number_picked = bool(picked and number and rounded and start == 0 and picked == number.group())
            blocked = edit.blockSignals(True)
            try:
                fc_text = edit.property(FC_TEXT) if edit.property(SW_TEXT) == text else text     # FreeCAD's own, once
                edit.setText(spelled)
                remember_fc_text(edit, fc_text, spelled)
                if whole:
                    edit.selectAll()        # a PM opens with its first value selected, ready to type over
                elif number_picked:
                    edit.setSelection(0, rounded.end())
                elif picked and spelled[start:start + len(picked)] == picked:
                    # FreeCAD selects the number only ("10.00" of "10.00 mm"): keep it selected, or typed
                    # "60" went after it ("10.0060mm", Triple Clamp TC11 on A600)
                    edit.setSelection(start, len(picked))
                else:
                    edit.setCursorPosition(min(pos, len(edit.text())))
            finally:
                edit.blockSignals(blocked)
    except RuntimeError:
        pass


def _typing(box, on):
    try:
        box.setProperty("fw_deg_typing", bool(on))
    except RuntimeError:
        pass


_wheel = None

SHARED_FILTERS = "SharedEventFilters"


def _shared_filter(guard):
    """speed053b: the wheel guard rides on the add-on's one application filter (events.py) instead of being a
    QApplication filter of its own: every Qt event in FreeCAD went through each FreeWorks application filter (a Python
    call and an event type lookup each, ~2 us), and closing a sketch alone sends ~5,000 events. It acts on Show,
    FocusOut, Wheel and Enter only, where the order among application filters does not matter. Switch: Mod/FreeWorks
    SharedEventFilters (default on; off = its own filter, as before). True when registered there."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SHARED_FILTERS, True):
            return False
        from . import events
        events.register("pmkeys.wheelguard", (QtCore.QEvent.Show, QtCore.QEvent.FocusOut, QtCore.QEvent.Wheel,
                                               QtCore.QEvent.KeyPress), guard.eventFilter, first=True)
        return True
    except Exception as _fw_err:
        _fw_log("pmkeys.py:shared wheel guard", _fw_err)
        return False


def start():
    global _observer, _wheel
    _wrap_suffix()
    if _wheel is None:
        app = QtWidgets.QApplication.instance()
        if app is not None:
            _wheel = WheelGuard(app)
            if not _shared_filter(_wheel):
                app.installEventFilter(_wheel)
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
