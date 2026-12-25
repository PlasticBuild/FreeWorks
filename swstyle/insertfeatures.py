# SPDX-License-Identifier: LGPL-2.1-or-later
"""More of SolidWorks' Insert > Features: Split, Cavity, Join and Stud Wizard.

Each is a PartDesign feature with a PropertyManager made by simplefeature; here is only the
shape each one makes. Split leaves several solid bodies in the Body (multibody.py lists them
in Solid Bodies(N)).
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
import Part

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
except ImportError:
    Gui = None

from . import offsetjoin, ownframe
from . import simplefeature as sf
from .simplefeature import Field
from . import bodynames, bodyrefs, bodyspeed

V = App.Vector
TINY = 1e-3


def _allow_bodies(obj):
    body = obj.getParentGeoFeatureGroup()
    if body is not None and "AllowCompound" in body.PropertiesList and not body.AllowCompound:
        body.AllowCompound = True


def _big_plane(face, base):
    """A flat face made large enough to cross the whole part."""
    surface = face.Surface
    box = base.BoundBox
    size = max(box.DiagonalLength, 1.0) * 2
    point = surface.projectPoint(box.Center)
    plane = Part.Plane(point, surface.Axis)
    u, v = plane.parameter(point)
    return plane.toShape(u - size, u + size, v - size, v + size)


def _knives(obj, base):
    """Faces that cut the part: planes and flat faces made big, other faces as they are, and the
    wires of sketches swept through the part along the sketch normal."""
    out = []
    reach = max(base.BoundBox.DiagonalLength, 1.0) * 2
    for source, shape in sf.elements(obj, "Tools"):
        if shape.isNull():
            continue
        faces = shape.Faces
        wires = [w for w in shape.Wires if not faces] if not faces else []
        if not faces and not wires and shape.Edges:
            wires = [Part.Wire(Part.__sortEdges__(shape.Edges))] if hasattr(Part, "__sortEdges__") else \
                [Part.Wire(e) for e in shape.Edges]
        for face in faces:
            out.append(_big_plane(face, base) if isinstance(face.Surface, Part.Plane) else face)
        if wires:
            normal = getattr(source, "Placement", App.Placement()).Rotation.multVec(V(0, 0, 1))
            try:
                normal = Part.Face(Part.Wire(wires[0])).normalAt(0, 0) if wires[0].isClosed() else normal
            except Exception as _fw_err:
                _fw_log("insertfeatures.py:73", _fw_err)
            for wire in wires:
                start = wire.copy()
                start.translate(normal * -reach)
                out.extend(start.extrude(normal * (2 * reach)).Faces)
    return out


def _targets(obj, base):
    """Target Bodies: (the solids the trim tools cut, the solids left as they are). All bodies, or
    the bodies picked (a face, edge or vertex of each)."""
    solids = list(base.Solids)
    if getattr(obj, "Target", "All bodies") != "Selected bodies" or "TargetBodies" not in obj.PropertiesList:
        return solids, []
    if bodyrefs.on("BodyPicksTracked"):
        held = bodyrefs.held(obj, "TargetBodies", solids)
        if not held:
            return solids, []
        return [solids[i] for i in held], [s for i, s in enumerate(solids) if i not in held]
    from .loftsweep import body_holds
    picked = [shape for _o, shape in sf.elements(obj, "TargetBodies")]
    if not picked:
        return solids, []
    cut = [s for s in solids if any(body_holds(s, p) for p in picked)]
    return cut, [s for s in solids if not any(s.isSame(c) for c in cut)]


def _pieces(obj, base):
    """The part split by the trim tools, in a fixed order (by place along X, then Y, then Z)."""
    knives = _knives(obj, base)
    if not knives:
        return []
    cut, _left = _targets(obj, base)
    if not cut:
        return []
    solids = bodynames.split(bodynames.compound(cut), knives, 1e-6)
    solids = sorted(solids, key=lambda s: tuple(round(c, 4) for c in (s.CenterOfMass.x, s.CenterOfMass.y,
                                                                       s.CenterOfMass.z)))
    return bodyrefs.numbered(obj, solids)


def _keep_list(text, count):
    text = (text or "").strip().lower()
    if text in ("", "all"):
        return list(range(count))
    out = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a) - 1, int(b)))
        elif part:
            out.append(int(part) - 1)
    bad = [i + 1 for i in out if i < 0 or i >= count]
    if bad:
        raise RuntimeError("There are only %d bodies: no body %s" % (count, ", ".join(map(str, bad))))
    return sorted(set(out))


def _renumber(obj, pieces):
    """The bodies to keep and the files belong to bodies, not to places in the list: after an earlier edit changed
    the bodies, their numbers are written again. A new body goes with the one nearest to it."""
    if not bodyrefs.on("BodyPicksTracked"):
        return
    if "KnownPieces" not in obj.PropertiesList:
        obj.addProperty("App::PropertyStringList", "KnownPieces", "Split", "The bodies the numbers were given to")
        obj.setEditorMode("KnownPieces", 2)
    known = list(obj.KnownPieces)
    if known and bodyrefs.holds_numbers(obj):
        was, new = bodyrefs.moves(known, pieces)
        if was != {k: k for k in range(len(known))} or new:
            import json
            files = split_files(obj)
            if (obj.Keep or "").strip().lower() not in ("", "all"):
                keep = _keep_list(obj.Keep, len(known))
                stay = {was[k] for k in keep if was[k] is not None} | {i for i, k in new.items() if k in keep}
                if not stay:
                    raise RuntimeError("The bodies this Split keeps are gone. Edit it and choose the bodies again.")
                obj.Keep = ",".join(str(i + 1) for i in sorted(stay))
            if files:
                obj.Files = json.dumps({str(was[int(k) - 1] + 1): path for k, path in files.items()
                                        if was.get(int(k) - 1) is not None}, sort_keys=True)
    if bodyrefs.short(known) != bodyrefs.texts(pieces):
        obj.KnownPieces = bodyrefs.states(pieces)


def _split(obj, base):
    if "Files" not in obj.PropertiesList:      # made with the feature: opening its PM changes nothing
        obj.addProperty("App::PropertyString", "Files", "Split", "Bodies saved to files (JSON)")
    pieces = _pieces(obj, base)
    if not pieces:
        return None, None
    if len(pieces) < 2:
        raise RuntimeError("The trim tools do not cut the part")
    _renumber(obj, pieces)
    keep = _keep_list(obj.Keep, len(pieces))
    if not keep:
        raise RuntimeError("Keep at least one body")
    text = "%d bodies: %s" % (len(pieces), ", ".join(
        "%d (%.0f mm³)" % (i + 1, p.Volume) for i, p in enumerate(pieces)))
    if obj.Bodies != text:
        obj.Bodies = text
    _allow_bodies(obj)
    files = split_files(obj)
    if getattr(obj, "Consume", False):
        keep = [i for i in keep if str(i + 1) not in files]     # Consume cut bodies: saved ones leave
        if not keep:
            raise RuntimeError("Every kept body is saved to a file and consumed: keep one in the part")
    kept = [pieces[i] for i in keep] + _targets(obj, base)[1]
    return bodynames.compound(kept), None


def split_files(obj, strict=False):
    """Stored paths describe the model. They do not authorize a write."""
    import json

    def entries(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate row in Split file list.")
        return result

    try:
        result = json.loads(getattr(obj, "Files", "") or "{}", object_pairs_hook=entries)
        if not isinstance(result, dict) or any(
                not k.isascii() or not k.isdecimal() or k.startswith("0") or
                not isinstance(v, str) or not v for k, v in result.items()):
            raise ValueError("Invalid Split file list.")
        return result
    except Exception as error:
        if strict:
            raise ValueError("Review the file list. Use Clear File Names to reset it.") from error
        return {}


def _split_id(doc):
    if hasattr(doc, "getBookedTransactionID"):
        return doc.getBookedTransactionID() or None
    active = App.getActiveTransaction()
    return active[1] if active else None


def _piece_key(piece):
    # A repeated slice makes fresh shapes. Check row order, location and geometry.
    box = piece.BoundBox
    center = piece.CenterOfMass
    return (len(piece.Faces), len(piece.Edges), tuple(round(n, 8) for n in (
        piece.Volume, piece.Area, center.x, center.y, center.z,
        box.XMin, box.XMax, box.YMin, box.YMax, box.ZMin, box.ZMax)))


def _split_plan(path, used):
    import os
    from . import filecmds, filelock
    leaf = os.path.basename(path)
    if (not os.path.isabs(path) or not os.path.isdir(os.path.dirname(path))
            or not leaf.lower().endswith(".fcstd") or not leaf[:-6].strip(" .")
            or leaf.lower().endswith(".fcbak.fcstd")
            or any(c in '\\/:*?"<>|' or ord(c) < 32 for c in leaf)
            or getattr(os.path, "isreserved", lambda p: False)(leaf)):
        raise ValueError("Choose an existing folder and a new .FCStd name for each body.")
    ticket = filecmds._pack_ticket(path, set())
    if ticket[0] in used or ticket[1] is not None or filelock.held_by_other(path):
        raise ValueError("Choose a different file for each body. Already selected or in use: %s" % path)
    used.add(ticket[0])
    return ticket


def _saved_piece(pending, name):
    import zipfile
    from xml.etree import ElementTree
    from .asmpackgo import _packed_stamp
    stamp = _packed_stamp(pending)
    if not stamp[1] or not stamp[2]:
        raise OSError("FreeCAD did not produce a part file.")
    with zipfile.ZipFile(pending) as archive:
        if archive.namelist().count("Document.xml") != 1:
            raise OSError("A saved body has no unique document index.")
        with archive.open("Document.xml") as stream:
            root = ElementTree.parse(stream).getroot()
        objects = root.findall("./Objects/Object")
        if (len(objects) != 1 or objects[0].get("name") != name
                or objects[0].get("type") != "Part::Feature"):
            raise OSError("The saved body does not match the expected object.")
        feature = root.find("./ObjectData/Object[@name='%s']" % name)
        shape = feature.find("./Properties/Property[@name='Shape']") if feature is not None else None
        files = [node.get("file") for node in shape.iter() if node.get("file")] if shape is not None else []
        if (not files or any(archive.namelist().count(f) != 1 or not archive.getinfo(f).file_size
                             for f in files) or archive.testzip() is not None):
            raise OSError("The saved body has no readable shape data.")
    if _packed_stamp(pending) != stamp:
        raise OSError("The saved part changed during the check.")
    return stamp


def _stage_piece(source, number, piece, colour, pending, review):
    import os
    import uuid
    from . import scratchdoc
    before = dict(App.listDocuments())
    tag = "SplitBody_" + uuid.uuid4().hex
    if tag in before:
        raise RuntimeError("The working document name is already in use.")
    doc = App.newDocument(tag, hidden=True, temp=True)
    name = doc.Name
    if name in before or any(doc is prior for prior in before.values()):
        raise RuntimeError("FreeCAD returned an existing document. It has been left open.")

    def owned(feature=None):
        review(working=doc)
        if (App.listDocuments().get(name) is not doc or not doc.Temporary or doc.FileName
                or doc.InList or doc.Partial or doc.HasPendingTransaction
                or getattr(doc, "Restoring", False) or getattr(doc, "Recomputing", False)
                or doc.UndoCount or getattr(doc, "RedoCount", 0)):
            raise RuntimeError("The Split working document changed. Check the open models.")
        if ((feature is None and doc.Objects) or (feature is not None and
                (len(doc.Objects) != 1 or doc.getObject(feature.Name) is not feature))):
            raise RuntimeError("Unexpected objects in the Split working document.")
        if App.GuiUp:
            try:
                gui = Gui.getDocument(doc)
            except KeyError:
                gui = None
            if gui is not None and (gui.getInEdit() or gui.activeView() is not None):
                raise RuntimeError("The working document is now in use.")

    owned()
    doc.UndoMode = 0
    scratchdoc.match_units(doc, source)
    owned()
    body = doc.addObject("Part::Feature", "Body%d" % int(number))
    body.Shape = piece.copy()
    if colour is not None and App.GuiUp and body.ViewObject is not None:
        body.ViewObject.ShapeColor = colour
    doc.recompute()
    owned(body)
    if ("Invalid" in body.State or body.Shape.isNull() or not body.Shape.isValid()
            or _piece_key(body.Shape) != _piece_key(piece) or os.path.lexists(pending)):
        raise ValueError("Check the solid for body %s before saving." % number)
    from . import saveas
    saveas.save_copy(doc, pending)
    owned(body)
    stamp = _saved_piece(pending, body.Name)
    owned(body)
    if doc.isTouched() or _piece_key(body.Shape) != _piece_key(piece):
        raise RuntimeError("The Split working part changed during Save.")
    owned(body)
    if App.closeDocument(name) is False or name in App.listDocuments():
        raise RuntimeError("Could not confirm closure of the Split working part.")
    if App.ActiveDocument is None and scratchdoc.is_open(source):
        App.setActiveDocument(source.Name)
    review()
    return stamp


def save_split_bodies(obj, outputs=None, *, pieces=None, review=None):
    """Write rows explicitly selected during this edit. Never replay stored file paths."""
    import os
    from . import filecmds, filelock
    from .asmpackgo import _packed_stamp
    if outputs is None or pieces is None or review is None:
        raise ValueError("Choose files in the Split dialog before saving bodies.")
    from . import exportguard
    exportguard.require([obj.BaseFeature], rebuild=False)       # the pieces were cut from it
    review()
    source = obj.Document
    used, jobs, staged, done = set(), [], [], []
    for number, path in sorted(outputs.items(), key=lambda pair: int(pair[0])):
        i = int(number) - 1
        if not 0 <= i < len(pieces) or pieces[i].isNull() or not pieces[i].isValid():
            raise ValueError("Check the selection of body %s." % number)
        jobs.append((number, path, _split_plan(path, used)))
    colour = None
    if obj.Propagate and App.GuiUp and obj.BaseFeature.ViewObject is not None:
        colour = obj.BaseFeature.ViewObject.ShapeColor
    for number, path, ticket in jobs:
        review()
        pending = filecmds._pack_pending(path)
        if filecmds._pack_key(pending) in used:
            raise FileExistsError("A working name conflicts with a selected file.")
        stamp = _stage_piece(source, number, pieces[int(number) - 1], colour, pending, review)
        staged.append((path, ticket, pending, stamp))
    for path, ticket, pending, stamp in staged:
        review()
        if _packed_stamp(pending) != stamp or filelock.held_by_other(path):
            raise OSError("Check the staged body and the selected path: %s" % path)
        filecmds._pack_commit(pending, path, ticket, set())
        if os.name != "nt":
            item = os.lstat(pending)
            if (item.st_nlink != 2 or not os.path.samefile(pending, path)
                    or (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns) != stamp):
                raise OSError("Check the private copy of %s." % path)
            os.unlink(pending)
        done.append((path, stamp))
    review()
    for path, stamp in done:
        if _packed_stamp(path) != stamp:
            raise OSError("The saved body changed: %s" % path)
    return [path for path, _ in done]


if Gui is not None:
    class SplitPanel(bodyspeed.QuickPanel):
        """SolidWorks' Split PM: Trim Tools, Cut Part, the Resulting Bodies table (a tick per body to keep
        and its File), Consume cut bodies and Propagate visual properties."""

        def __init__(self, obj):
            if "Files" not in obj.PropertiesList:
                obj.addProperty("App::PropertyString", "Files", "Split", "Bodies saved to files (JSON)")
            self._writing = False
            self._selected = {}
            self._doc = obj.Document
            self._active = App.ActiveDocument
            self._binding = self._doc.Name, self._doc.FileName, obj.Name
            super().__init__(obj)
            self._booking = _split_id(self._doc)
            self.error.setTextFormat(QtCore.Qt.PlainText)
            keep = self.widgets["Keep"]
            form = keep.parentWidget().layout()
            row, _role = form.getWidgetPosition(keep)
            for r in (row - 1, row):
                item = form.itemAt(r, QtWidgets.QFormLayout.SpanningRole)
                if item is not None and item.widget() is not None:
                    item.widget().hide()
            self.cut = QtWidgets.QPushButton("Cut Part")
            self.cut.setObjectName("SWSplitCutPart")
            self.cut.clicked.connect(self.cut_part)
            self.table = QtWidgets.QTableWidget(0, 3)
            self.table.setObjectName("SWSplitBodies")
            self.table.setHorizontalHeaderLabels(["", "Body", "File"])
            self.table.verticalHeader().hide()
            # splitcols-1121: the three columns fit the 300 px pane, as SolidWorks' table does
            head = self.table.horizontalHeader()
            head.setMinimumSectionSize(22)
            head.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
            head.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
            head.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
            self.table.setMinimumHeight(110)
            self.table.itemChanged.connect(self._ticked)
            self.table.cellDoubleClicked.connect(self._file_for)
            form.insertRow(row + 1, self.cut)
            form.insertRow(row + 2, self.table)
            self.auto = QtWidgets.QPushButton("Auto-assign Names")
            self.auto.setObjectName("SWSplitAutoNames")
            self.auto.setToolTip("Choose a folder for new copies of the resulting bodies")
            self.auto.clicked.connect(self.auto_names)
            form.insertRow(row + 3, self.auto)
            clear = QtWidgets.QPushButton("Clear File Names")
            clear.setToolTip("Remove the assignments in this feature. Existing files stay on disk.")
            clear.clicked.connect(self.clear_names)
            form.insertRow(row + 4, clear)
            hint = QtWidgets.QLabel("Only files chosen during this edit will be written. "
                                    "Use a new name for each part.")
            hint.setWordWrap(True)
            form.insertRow(row + 5, hint)
            self.fill()
            self._initial = self._selection()

        def _selection(self):
            return (self.obj.Files, self.obj.Keep, self.obj.Consume, self._keys)

        def _live(self, working=None):
            from . import pagestep
            name, path, feature = self._binding
            if (App.ActiveDocument is not self._active and (working is None or
                    (App.ActiveDocument is not working and App.ActiveDocument is not None))):
                raise ValueError("Return to the original Split document.")
            doc = self._doc
            if (not sf._widgets_alive(self) or App.listDocuments().get(name) is not doc or doc.FileName != path
                    or doc.getObject(feature) is not self.obj or self.obj.Document is not doc
                    or getattr(self, "_fw_closed", False)
                    or not pagestep.same_step(doc, self._booking, _split_id(doc))):
                raise ValueError("The Split edit changed. Review the open document and transaction.")

        def _warn(self, error):
            message = "Split stopped. Check the selected rows and any files already written. %s" % error
            App.Console.PrintWarning(message + "\n")
            if sf._widgets_alive(self):
                self.error.setText(message)
                self.error.setVisible(True)
            return False

        def _assign(self, files, selected):
            import json
            self._live()
            self.obj.Files = json.dumps(files)
            self._selected = selected
            self._doc.recompute()
            self.fill()
            self._show()

        def clear_names(self):
            if self._writing:
                return
            try:
                self._assign({}, {})
            except Exception as error:
                self._warn(error)

        def auto_names(self):
            import os
            if self._writing or not self._keys:
                return
            try:
                self._live()
                doc = self._doc
                start = os.path.dirname(doc.FileName) if doc.FileName else ""
                part = os.path.splitext(os.path.basename(doc.FileName))[0] if doc.FileName else doc.Label
                part = "".join(c if c.isalnum() or c in "-_ ." else "_" for c in part).strip(" .") or "Part"
                before = self._selection()
                folder = QtWidgets.QFileDialog.getExistingDirectory(Gui.getMainWindow(), "Split output folder", start)
                if not folder:
                    return
                self._live()
                if before != self._selection():
                    raise ValueError("Review the changed rows before assigning names.")
                files = {str(i + 1): os.path.join(folder, "%s-Body%d.FCStd" % (part, i + 1))
                         for i in range(len(self._keys))}
                self._assign(files, {k: (path, self._keys[int(k) - 1]) for k, path in files.items()})
            except Exception as error:
                self._warn(error)

        def cut_part(self):
            if self._writing:
                return
            self.obj.touch()
            self.obj.Document.recompute()
            self.fill()
            self._show()

        def fill(self):
            base = self.obj.BaseFeature.Shape if self.obj.BaseFeature is not None else None
            try:
                pieces = _pieces(self.obj, base) if base is not None else []
            except Exception:
                pieces = []
            try:
                keep = set(_keep_list(self.obj.Keep, len(pieces)))
            except Exception:
                keep = set(range(len(pieces)))
            files = split_files(self.obj)
            self._keys = tuple(_piece_key(p) for p in pieces)
            self.table.blockSignals(True)
            self.table.setRowCount(len(pieces))
            for i, p in enumerate(pieces):
                tick = QtWidgets.QTableWidgetItem()
                tick.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
                tick.setCheckState(QtCore.Qt.Checked if i in keep else QtCore.Qt.Unchecked)
                self.table.setItem(i, 0, tick)
                name = QtWidgets.QTableWidgetItem("Body %d (%.0f mm³)" % (i + 1, p.Volume))
                name.setFlags(QtCore.Qt.ItemIsEnabled)
                self.table.setItem(i, 1, name)
                f = QtWidgets.QTableWidgetItem(files.get(str(i + 1), "<None>"))
                picked = self._selected.get(str(i + 1))
                f.setToolTip("Will save a new copy on OK" if picked == (f.text(), self._keys[i])
                             else "Double-click to choose a new file. Stored paths are for reference only.")
                f.setFlags(QtCore.Qt.ItemIsEnabled)
                self.table.setItem(i, 2, f)
            self.table.blockSignals(False)

        def set_keep(self, numbers):
            n = self.table.rowCount()
            value = "all" if sorted(numbers) == list(range(1, n + 1)) else ",".join(str(k) for k in sorted(numbers))
            # Panel._changed reads the hidden editor again after changes to other fields.
            editor = self.widgets["Keep"]
            previous = editor.blockSignals(True)
            try:
                editor.setPlainText(value)
            finally:
                editor.blockSignals(previous)
            self.obj.Keep = value
            self.obj.Document.recompute()
            self.fill()
            self._show()

        def _ticked(self, item):
            if self._writing:
                self.fill()
                return
            if item.column() != 0:
                return
            ticked = [r + 1 for r in range(self.table.rowCount())
                      if self.table.item(r, 0).checkState() == QtCore.Qt.Checked]
            if not ticked:
                self.fill()
                return
            self.set_keep(ticked)

        def set_file(self, number, path):
            import os
            if self._writing:
                return
            self._live()
            files = split_files(self.obj, strict=True)
            selected = dict(self._selected)
            key = str(number)
            if path:
                if not 1 <= number <= len(self._keys):
                    raise ValueError("Cut Part again before choosing files.")
                if not os.path.splitext(path)[1]:
                    path += ".FCStd"
                files[key] = path
                selected[key] = (path, self._keys[number - 1])
            else:
                files.pop(key, None)
                selected.pop(key, None)
            self._assign(files, selected)

        def _file_for(self, row, col):
            if col != 2 or self._writing:
                return
            try:
                self._live()
                before = self._selection()
                path, _ = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), "Save Body",
                                                                "Body%d.FCStd" % (row + 1), "FreeCAD part (*.FCStd)")
                if not path:
                    return
                self._live()
                if self._selection() != before:
                    raise ValueError("Review the changed rows before choosing files.")
                self.set_file(row + 1, path)
            except Exception as error:
                self._warn(error)

        def _fw_before_commit(self):
            self._live()
            obj = self.obj
            files = split_files(obj, strict=True)
            if not files and not self._selected:
                return
            base = obj.BaseFeature
            if base is None:
                raise ValueError("Check the source feature.")
            shape = base.Shape
            pieces = _pieces(obj, shape)
            keys = tuple(_piece_key(p) for p in pieces)
            if (len(keys) < 2 or keys != self._keys or any(int(k) > len(keys) for k in files)):
                raise ValueError("Use Cut Part to review the current bodies and choose their files again.")
            chosen = dict(self._selected)
            selection = self._selection()
            if obj.Consume and (self._initial != selection or chosen) and set(files) != set(chosen):
                raise ValueError("Choose new files for every assigned row before consuming bodies, "
                                 "or clear the file names.")
            if not chosen:
                if obj.Files != self._initial[0]:
                    raise ValueError("Review the changed file list before accepting.")
                return
            if any(files.get(k) != path or keys[int(k) - 1] != signature
                   for k, (path, signature) in chosen.items()):
                raise ValueError("A selected body or path changed. Choose its file again.")
            # Rows with matching centres and geometry cannot be distinguished after a reslice.
            from collections import Counter
            occurrences = Counter(keys)
            if any(occurrences[signature] != 1 for _path, signature in chosen.values()):
                raise ValueError("Cannot distinguish the selected pieces. Review the Split targets.")
            if self._booking is None or not self._doc.UndoMode:
                raise ValueError("Reopen Split with Undo enabled before saving bodies.")
            from . import filecmds, filelock
            result = obj.Shape
            if result.isNull() or not result.isValid():
                raise ValueError("Check the Split preview before saving.")

            def review(working=None):
                self._live(working)
                if (self._active is not self._doc or self._doc.Partial
                        or filecmds.is_read_only(self._doc)
                        or (self._doc.FileName and filelock.enabled() and filelock.held_by_other(self._doc.FileName))
                        or self._selection() != selection or self._selected != chosen
                        or obj.BaseFeature is not base or not shape.isEqual(base.Shape)
                        or not result.isEqual(obj.Shape) or "Invalid" in obj.State or "Touched" in obj.State
                        or getattr(self, "_fw_change_due", False) or not sf._widgets_alive(self)):
                    raise ValueError("Check the original document and the current Split selection.")

            save_split_bodies(obj, {k: v[0] for k, v in chosen.items()}, pieces=pieces, review=review)
            review()

        def accept(self):
            if self._writing:
                return False
            self._writing = True
            try:
                self._live()
                if not hasattr(sf.Panel, "_fw_before_commit"):
                    raise RuntimeError("Split requires the matching feature panel.")
                return super().accept()
            except Exception as error:
                return self._warn(error)
            finally:
                self._writing = False

        def reject(self):
            if self._writing:
                return False
            try:
                self._live()
            except Exception as error:
                return self._warn(error)
            return super().reject()
else:
    SplitPanel = None


SPLIT = sf.Spec(
    "SWStyle_Split", "Split", "Split", "Splits the part into several bodies with planes, faces or sketches.",
    "FEATURES_SPLIT", "Part_SliceApart",
    [Field("Tools", "pick", "Trim Tools", tip="Planes, faces, surfaces or sketches that cut the part",
           what=("Face", ""), many=True),
     Field("Target", "radio", "Target Bodies", "All bodies", values=["All bodies", "Selected bodies"],
           box="Target Bodies"),
     Field("TargetBodies", "pick", "Bodies to split", tip="Pick a face of each body the trim tools cut",
           what=("Face", "Edge", "Vertex"), many=True, optional=True,
           shown=lambda o: getattr(o, "Target", "") == "Selected bodies", box="Target Bodies"),
     Field("Bodies", "info", "Resulting bodies", ""),
     Field("Keep", "text", "Bodies to keep", "all",
           tip="Which of the resulting bodies stay: all, or their numbers from the list above"),
     Field("Consume", "bool", "Consume cut bodies", False),
     Field("Propagate", "bool", "Propagate visual properties", True)],
    _split, refine=False, panel=SplitPanel)


# --------------------------------------------------------------------------- Cavity
def cavity_tool(obj):
    """The design components of a Cavity, scaled: the solid it cuts with."""
    tools = obj.Tools or []
    cutters = []
    frame = App.Placement()
    if obj.About == "Coordinate System":
        # SolidWorks' Cavity: scale about a coordinate system (its axes for a non-uniform scale)
        cs = getattr(obj, "CoordinateSystem", None)
        if cs is None:
            raise RuntimeError("Pick the coordinate system to scale about")
        frame = cs.getGlobalPlacement() if hasattr(cs, "getGlobalPlacement") else cs.Placement
        body = obj.getParentGeoFeatureGroup() if hasattr(obj, "getParentGeoFeatureGroup") else None
        if body is not None:
            frame = body.getGlobalPlacement().inverse().multiply(frame)
    for tool in tools:
        shape = ownframe.shape(tool, obj)
        if shape.isNull() or not shape.Solids:
            raise RuntimeError("%s has no solid" % tool.Label)
        for solid in shape.Solids:
            if obj.About == "Centroid":
                centre = solid.CenterOfMass
            elif obj.About == "Coordinate System":
                centre = frame.Base
            else:
                centre = V(0, 0, 0)
            if obj.Uniform:
                fx = fy = fz = 1.0 + float(obj.Scale) / 100.0
            else:
                fx, fy, fz = (1.0 + float(obj.ScaleX) / 100.0, 1.0 + float(obj.ScaleY) / 100.0,
                              1.0 + float(obj.ScaleZ) / 100.0)
            if min(fx, fy, fz) <= 0:
                raise RuntimeError("The scale must leave the tool bigger than nothing")
            m = App.Matrix()
            m.move(centre * -1)
            s = App.Matrix()
            s.scale(fx, fy, fz)
            back = App.Matrix()
            back.move(centre)
            if obj.About == "Coordinate System":
                rot = App.Placement(V(), frame.Rotation).toMatrix()
                s = rot.multiply(s.multiply(rot.inverse()))     # X, Y, Z along the coordinate system's axes
            cutters.append(solid.transformGeometry(back.multiply(s.multiply(m))))
    return cutters[0] if len(cutters) == 1 else cutters[0].fuse(cutters[1:])


def _cavity(obj, base):
    if not obj.Tools:               # also when the body picked is gone: the part was whole again without a message
        raise RuntimeError("Pick the Design Component")
    cutter = cavity_tool(obj)
    common = base.common(cutter)
    if common.isNull() or common.Volume < 1e-9:
        raise RuntimeError("The design part does not overlap this part")
    return base.cut(cutter), common


CAVITY = sf.Spec(
    "SWStyle_Cavity", "Cavity", "Cavity",
    "Cuts the shape of another body out of the part, scaled for shrinkage.", "FEATURES_CAVITY", "Part_Cut",
    [Field("Tools", "pick", "Design Component", tip="The body (or bodies) whose shape is cut out", what="Object",
           many=True),
     Field("About", "enum", "Scale about", "Centroid", values=["Centroid", "Origin", "Coordinate System"]),
     Field("CoordinateSystem", "pick", "Coordinate system", what="Feature", optional=True,
           shown=lambda o: o.About == "Coordinate System"),
     Field("Uniform", "bool", "Uniform scaling", True),
     Field("Scale", "float", "Scale factor (%)", 0.0, low=-50.0, high=50.0, shown=lambda o: o.Uniform),
     Field("ScaleX", "float", "X scale (%)", 0.0, low=-50.0, high=50.0, shown=lambda o: not o.Uniform),
     Field("ScaleY", "float", "Y scale (%)", 0.0, low=-50.0, high=50.0, shown=lambda o: not o.Uniform),
     Field("ScaleZ", "float", "Z scale (%)", 0.0, low=-50.0, high=50.0, shown=lambda o: not o.Uniform)],
    _cavity, subtractive=True)


# --------------------------------------------------------------------------- Join
def _join(obj, base):
    tools = obj.Parts or []
    if not tools:
        return None, None
    shapes = []
    for tool in tools:
        shape = ownframe.shape(tool, obj)
        if shape.isNull() or not shape.Solids:
            raise RuntimeError("%s has no solid" % tool.Label)
        shapes.extend(shape.Solids)
    added = shapes[0] if len(shapes) == 1 else shapes[0].fuse(shapes[1:])
    if float(obj.Gap) > 0:
        try:
            added = offsetjoin.tried(added, float(obj.Gap), 1e-6, False, False, 0, 0, False)
        except offsetjoin.Endless:
            raise RuntimeError("FreeCAD finds no end growing these parts by the gap. Try another Gap closure")
        except Exception:
            raise RuntimeError("The gap closure could not grow these parts")
    result = base.fuse(added, 1e-6) if base is not None and not base.isNull() else added
    if obj.ForceToSame is False and len(result.Solids) > 1:
        _allow_bodies(obj)
    return result, added


JOIN = sf.Spec(
    "SWStyle_Join", "Join", "Join", "Joins other bodies or parts into this part.", "FEATURES_JOIN", "Part_Fuse",
    [Field("Parts", "pick", "Parts to join", tip="Bodies or parts to join into this one", what="Object", many=True),
     Field("ForceToSame", "bool", "Force to same surface", False),
     Field("Gap", "length", "Gap closure", 0.0)],
    _join, needs_body=False)


# --------------------------------------------------------------------------- Stud Wizard
def _stud_sizes():
    from . import thread
    return thread.SIZES


STUD_TYPES = ["Stud on surface", "Stud on shaft"]


def _stud_on_shaft(obj, base):
    """SolidWorks' Stud on shaft (2024: a plain shaft the size of the thread too): the thread goes on
    the shaft from the circular edge at its end, inwards; the shaft's own diameter is the thread's."""
    where = sf.elements(obj, "Position")
    if not where:
        return None, None
    edge = where[0][1]
    if edge.ShapeType != "Edge" or not hasattr(edge.Curve, "Center") or not hasattr(edge.Curve, "Radius"):
        raise RuntimeError("Pick the circular edge at the end of the shaft")
    if base is None or base.isNull():
        raise RuntimeError("Stud on shaft needs the shaft's body")
    centre, radius = V(edge.Curve.Center), float(edge.Curve.Radius)
    axis = V(edge.Curve.Axis).normalize()
    probe = min(radius * 0.5, 0.5)
    inward = axis if base.isInside(centre + axis * probe, 1e-6, True) else axis * -1
    if not base.isInside(centre + inward * probe, 1e-6, True):
        raise RuntimeError("The edge is not at the end of a solid shaft")
    diameter = 2.0 * radius
    sizes = _stud_sizes()
    name, _d, pitch = min(sizes, key=lambda s: abs(s[1] - diameter))
    length = float(obj.Length)
    if length <= 0:
        raise RuntimeError("Thread length must be more than 0")
    tool = Part.Shape()
    pieces = []
    chamfer = min(float(obj.Chamfer), radius / 2.0, length / 2.0)
    if chamfer > 0:
        pieces.append(Part.makeCylinder(diameter, chamfer, V(0, 0, 0), V(0, 0, 1)).cut(
            Part.makeCone(radius - chamfer, radius, chamfer, V(0, 0, 0), V(0, 0, 1))))
    if obj.Undercut and float(obj.UndercutLength) > 0:
        under = float(obj.UndercutLength)
        inner = _undercut_radius(obj, radius, pitch)
        pieces.append(Part.makeCylinder(diameter, under, V(0, 0, length), V(0, 0, 1)).cut(
            Part.makeCylinder(inner, under, V(0, 0, length), V(0, 0, 1))))
    if obj.Thread == "Modeled":
        from . import thread
        pieces.append(thread.groove(radius, pitch, length, False, False))
    place = App.Placement(centre, App.Rotation(V(0, 0, 1), inward))
    result = base
    for piece in pieces:
        piece = piece.copy()
        piece.Placement = place.multiply(piece.Placement)
        result = result.cut(piece)
    try:
        if obj.Size != name:
            obj.Size = name               # the shaft sets the size, as SolidWorks matches it
    except Exception as _fw_err:
        _fw_log("insertfeatures.py:506", _fw_err)
    marker = Part.makeCylinder(radius, length, V(0, 0, 0), V(0, 0, 1))
    marker.Placement = place
    return result, marker


def _undercut_radius(obj, radius, pitch):
    """SolidWorks' Undercut diameter (0: the thread's root, its default)."""
    d = float(getattr(obj, "UndercutDiameter", 0.0) or 0.0)
    r = d / 2.0 if d > 0 else radius - 0.61343 * pitch
    return max(min(r, radius - 1e-3), 0.05)


def _stud(obj, base):
    if getattr(obj, "Type", STUD_TYPES[0]) == "Stud on shaft":
        return _stud_on_shaft(obj, base)
    picked = sf.elements(obj, "Face")
    if not picked:
        return None, None
    face = picked[0][1]
    if face.ShapeType != "Face":
        raise RuntimeError("Pick a flat face or a circular edge")
    centre = face.CenterOfMass
    where = sf.elements(obj, "Position")
    if where:
        shape = where[0][1]
        if shape.ShapeType == "Edge" and hasattr(shape.Curve, "Center"):
            centre = shape.Curve.Center
        elif shape.ShapeType == "Vertex":
            centre = shape.Point
    if not isinstance(face.Surface, Part.Plane):
        raise RuntimeError("Stud Wizard needs a flat face")
    centre = face.Surface.value(*face.Surface.parameter(centre))
    u, v = face.Surface.parameter(centre)
    normal = face.normalAt(u, v).normalize()
    size = dict((s[0], (s[1], s[2])) for s in _stud_sizes())[obj.Size]
    diameter, pitch = size
    length = float(obj.Length)
    if length <= 0:
        raise RuntimeError("Stud length must be more than 0")
    stud = Part.makeCylinder(diameter / 2.0, length + TINY, V(0, 0, -TINY), V(0, 0, 1))
    chamfer = min(float(obj.Chamfer), diameter / 4.0, length / 2.0)
    if chamfer > 0:
        ring = Part.makeCylinder(diameter, chamfer, V(0, 0, length - chamfer), V(0, 0, 1)).cut(
            Part.makeCone(diameter / 2.0, diameter / 2.0 - chamfer, chamfer, V(0, 0, length - chamfer), V(0, 0, 1)))
        stud = stud.cut(ring)
    if obj.Undercut and float(obj.UndercutLength) > 0:
        under = float(obj.UndercutLength)
        neck = Part.makeCylinder(diameter, under, V(0, 0, 0), V(0, 0, 1)).cut(
            Part.makeCylinder(_undercut_radius(obj, diameter / 2.0, pitch), under, V(0, 0, 0), V(0, 0, 1)))
        stud = stud.cut(neck)
    if obj.Thread == "Modeled":
        from . import thread
        start = float(obj.UndercutLength) if obj.Undercut else 0.0
        stud = stud.cut(thread.groove(diameter / 2.0, pitch, max(length - start, pitch), False, False)
                        .translated(V(0, 0, start)))
    rot = App.Rotation(V(0, 0, 1), normal)
    stud.Placement = App.Placement(centre, rot)
    result = base.fuse(stud, 1e-6) if base is not None and not base.isNull() else stud
    return result, stud


STUD = sf.Spec(
    "SWStyle_StudWizard", "Stud Wizard", "Stud", "A threaded stud standing on a flat face.",
    "FEATURES_STUD_WIZARD", "PartDesign_AdditiveCylinder",
    [Field("Type", "radio", "Stud", "Stud on surface", values=STUD_TYPES, legacy="Stud on surface",
           tip="On surface: a new stud stands on a flat face. On shaft: the thread goes on a shaft already there"),
     Field("Face", "pick", "Face for the stud", tip="A flat face", what=("Face",),
           shown=lambda o: getattr(o, "Type", STUD_TYPES[0]) != "Stud on shaft"),
     Field("Position", "pick", "Circular edge or point for the stud center", what=("Edge", "Vertex"),
           optional=True),
     Field("Size", "enum", "Size (ISO metric)", "M6", values=[s[0] for s in _stud_sizes()]),
     Field("Length", "length", "Length", 20.0, tip="Stud length; on a shaft, how far the thread runs from the end"),
     Field("Thread", "enum", "Thread", "Cosmetic", values=["Cosmetic", "Modeled"],
           tip="Cosmetic: a plain cylinder at the thread's size. Modeled: a real helical thread"),
     Field("Chamfer", "length", "End chamfer", 0.5),
     Field("Undercut", "bool", "Undercut", False),
     Field("UndercutLength", "length", "Undercut length", 2.0, shown=lambda o: o.Undercut),
     Field("UndercutDiameter", "length", "Undercut diameter", 0.0, shown=lambda o: o.Undercut,
           tip="The neck's diameter; 0 takes the thread's root diameter")],
    _stud)


ALL = [SPLIT, CAVITY, JOIN, STUD]


def register():
    for spec in ALL:
        sf.register(spec)
