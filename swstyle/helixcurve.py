# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Helix/Spiral's curve, and its Region parameters table (Variable pitch).

Each row of the table is a place on the helix: its pitch there (P), the revolutions (Rev) and the height (H) from
the start, and the diameter (Dia). Pitch and diameter run evenly from one row to the next, so the height between two
rows is the revolutions between them times the mean of their pitches. Defined By says which of Rev and H is typed;
the other follows from it and is grey."""
import math

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

Qt = QtCore.Qt
V = App.Vector
PER_TURN = 48           # points on each turn: the curve is within a millionth of the radius of the true one
SAME = 1e-9


class TableError(RuntimeError):
    """What is wrong with the table, in words for the Message box."""


def fill(rows, by_height):
    """Works out H from Rev, or Rev from H, down the rows [pitch, revolutions, height, diameter] (mm); the first row
    is the start. Says what is wrong with the first row that cannot be."""
    for above, row in zip([None] + rows, rows):
        if above is None:
            row[1] = row[2] = 0.0
            continue
        mean = (above[0] + row[0]) / 2.0
        if by_height:
            if row[2] <= above[2] + SAME:
                raise TableError("The height (H) of each row must be more than that of the row above it.")
            if mean <= SAME:
                raise TableError("Two rows with a pitch (P) of 0 gain no height.")
            row[1] = above[1] + (row[2] - above[2]) / mean
        else:
            if row[1] <= above[1] + SAME:
                raise TableError("The revolutions (Rev) of each row must be more than those of the row above it.")
            row[2] = above[2] + (row[1] - above[1]) * mean
    return rows


def varies(obj):
    return bool(obj.VariablePitch) and obj.DefinedBy != "Spiral" and len(obj.RegionPitch) > 1


def table_of(obj, diameter):
    """The feature's table: [pitch, revolutions, height, diameter] of each row, or None when its pitch is constant.
    diameter: the circle's, for the rows that keep to it."""
    rows = typed_table(obj, diameter)
    return fill(rows, by_height(obj)) if rows else None


def by_height(obj):
    return obj.DefinedBy == "Height and Pitch" and len(getattr(obj, "RegionHeight", ())) == len(obj.RegionPitch)


def typed_table(obj, diameter):
    """The same as it was typed, whether it can be worked out or not: an older version's could have two rows at the
    same turn."""
    if not varies(obj):
        return None
    own = list(getattr(obj, "RegionOwnDiameter", ()))
    rows = [[p, rev, 0.0, dia] for rev, p, dia in
            sorted(zip(obj.RegionRevolutions, obj.RegionPitch, obj.RegionDiameter))]
    if len(rows) < 2:
        return None
    for k, row in enumerate(rows):
        if by_height(obj):
            row[2] = obj.RegionHeight[k]
        if len(own) == len(rows) and not own[k]:
            row[3] = diameter
    if rows[0][1] > SAME:           # an older version's table could start further on: the first row held until there
        rows.insert(0, [rows[0][0], 0.0, 0.0, rows[0][3]])
    return rows


class _Run:
    """A stretch of the curve, from revolution t0 to t1: its radius and height there, and how fast they change."""

    def __init__(self, t0, t1, radius, grow, height, pitch, gain=0.0, lean=0.0):
        self.t0, self.t1 = t0, t1
        self.radius, self.grow, self.height, self.pitch, self.gain, self.lean = radius, grow, height, pitch, gain, lean

    def at(self, t):
        """(radius, height, radius gained each turn, height gained each turn) at revolution t"""
        s = t - self.t0
        height = self.height + self.pitch * s + self.gain * s * s / 2.0
        rise = self.pitch + self.gain * s
        return self.radius + self.grow * s + height * self.lean, height, self.grow + rise * self.lean, rise


def runs(radius, revs, pitch, taper=0.0, outward=False, spiral=0.0, rows=None):
    """The curve's stretches. spiral: what a spiral gains in radius each turn (it stays in its plane)."""
    lean = math.tan(math.radians(taper)) * (1.0 if outward else -1.0)
    if spiral:
        return [_Run(0.0, revs, radius, spiral, 0.0, 0.0)]
    if not rows:
        return [_Run(0.0, revs, radius, 0.0, 0.0, pitch, lean=lean)]
    out = []
    for a, b in zip(rows, rows[1:]):
        turns = b[1] - a[1]
        out.append(_Run(a[1], b[1], a[3] / 2.0, (b[3] - a[3]) / 2.0 / turns, a[2], a[0], (b[0] - a[0]) / turns, lean))
    return out


def narrowest(stretches):
    """The smallest radius on the way (0 or less: the curve reaches its axis)."""
    return min(run.at(t)[0] for run in stretches for t in (run.t0, run.t1))


class Path:
    """The curve through the stretches, in frame (its Z the axis, its origin the circle's centre)."""

    def __init__(self, stretches, start=0.0, clockwise=False, reverse=False, frame=None):
        self.stretches, self.start, self.frame = stretches, math.radians(start), frame or App.Placement()
        self.turn, self.up = (-2.0 if clockwise else 2.0) * math.pi, -1.0 if reverse else 1.0

    def point(self, run, t):
        r, h, _dr, _dh = run.at(t)
        a = self.start + self.turn * t
        return self.frame.multVec(V(r * math.cos(a), r * math.sin(a), self.up * h))

    def way(self, run, t):
        """Where it goes at revolution t, as far as it gets in a turn."""
        r, _h, dr, dh = run.at(t)
        a, w = self.start + self.turn * t, r * self.turn
        return self.frame.Rotation.multVec(V(dr * math.cos(a) - w * math.sin(a), dr * math.sin(a) + w * math.cos(a),
                                             self.up * dh))

    def ends(self):
        return self.point(self.stretches[0], self.stretches[0].t0), self.point(self.stretches[-1], self.stretches[-1].t1)

    def edge(self):
        """A spline through points on it: it passes through every row of the table, and leaves and arrives in the
        true direction."""
        import Part
        first, last = self.stretches[0], self.stretches[-1]
        pace = 2.0 * math.pi * max(abs(first.radius), 1e-6)         # the parameter runs with the length
        points, marks = [self.point(first, first.t0)], [first.t0 * pace]
        for run in self.stretches:
            n = max(3, int(math.ceil((run.t1 - run.t0) * PER_TURN - 1e-6)))
            for i in range(1, n + 1):
                t = run.t0 + (run.t1 - run.t0) * i / float(n)
                points.append(self.point(run, t))
                marks.append(t * pace)
        spline = Part.BSplineCurve()
        spline.interpolate(Points=points, Parameters=marks, InitialTangent=self.way(first, first.t0) * (1.0 / pace),
                           FinalTangent=self.way(last, last.t1) * (1.0 / pace), Scale=False)
        return spline.toShape()

    def old_edge(self, obj):
        """The curve as versions before 0.5.5 drew it, for the features they made: up to 1 % too high or too low
        with a variable pitch."""
        import Part
        runs, rows = self.stretches, []
        if obj.VariablePitch:
            rows = sorted(zip(obj.RegionRevolutions, obj.RegionPitch, obj.RegionDiameter))
        spiral = obj.DefinedBy == "Spiral"
        end = max(r[0] for r in rows) if len(rows) > 1 else runs[-1].t1
        lean, points, height, before = runs[0].lean, [], 0.0, 0.0
        n = max(2, int(math.ceil(end * PER_TURN)))
        for i in range(n + 1):
            t = end * i / float(n)
            pitch, radius = _between(rows, t) if len(rows) > 1 and not spiral else (runs[0].pitch, runs[0].radius)
            if spiral:
                radius += runs[0].grow * t
            else:
                height += pitch * (t - before)
                radius += height * lean
            before, a = t, self.start + self.turn * t
            points.append(self.frame.multVec(V(radius * math.cos(a), radius * math.sin(a), self.up * height)))
        spline = Part.BSplineCurve()
        spline.interpolate(points)
        return spline.toShape()


def _between(rows, t):
    """Pitch and radius at revolution t of an older table [(revolutions, pitch, diameter)]."""
    if t <= rows[0][0]:
        return rows[0][1], rows[0][2] / 2.0
    for (t0, p0, d0), (t1, p1, d1) in zip(rows, rows[1:]):
        if t <= t1:
            f = (t - t0) / (t1 - t0) if t1 != t0 else 0.0
            return p0 + (p1 - p0) * f, (d0 + (d1 - d0) * f) / 2.0
    return rows[-1][1], rows[-1][2] / 2.0


# ------------------------------------------------------------------------------------------- the table on the page
P, REV, H, DIA = range(4)


class RegionTable(QtWidgets.QTableWidget):
    """The Region parameters: a value typed in the empty last row adds a row; Delete, or the right mouse button,
    takes one out. What cannot be typed is grey."""

    edited = QtCore.Signal()

    def __init__(self, name):
        super().__init__(0, 4)
        self.setObjectName(name)
        self.setHorizontalHeaderLabels(["P", "Rev", "H", "Dia"])
        for column, tip in enumerate(("Pitch", "Revolutions from the start", "Height from the start", "Diameter")):
            self.horizontalHeaderItem(column).setToolTip(tip)
        self.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.horizontalHeader().setMinimumSectionSize(24)
        self.verticalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Fixed)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 8)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.rows = []              # [pitch, revolutions, height, diameter] of each row, in mm
        self.own = []               # whether its diameter was typed (else it is the circle's)
        self.by_height = False
        self.circle = 0.0
        self.error = ""
        self._busy = False
        self.itemChanged.connect(self._typed)

    # ----------------------------------------------------------------------------------------------- what it holds
    def give(self, rows, own):
        self.rows, self.own = [list(r) for r in rows], list(own)

    def show_rows(self, by_height, circle):
        """Shows the rows, with what follows from the rest worked out again. circle: the sketch circle's diameter."""
        self.by_height, self.circle = by_height, circle
        for row, own in zip(self.rows, self.own):
            if not own:
                row[DIA] = circle
        self.error = ""
        try:
            fill(self.rows, by_height)
        except TableError as error:
            self.error = str(error)
        from .curves import cell_text
        self._busy = True
        try:
            if self.rowCount() != len(self.rows) + 1:
                self.setRowCount(len(self.rows) + 1)
            seen = min(max(self.rowCount(), 4), 8)
            self.setFixedHeight(self.horizontalHeader().sizeHint().height() + 2 * self.frameWidth() + 2 +
                                seen * self.verticalHeader().defaultSectionSize())
            grey = QtGui.QColor("#8a8a8a")
            for i in range(len(self.rows) + 1):
                for j in range(4):
                    item = self.item(i, j)
                    if item is None:
                        item = QtWidgets.QTableWidgetItem()
                        self.setItem(i, j, item)
                    last = i == len(self.rows)
                    text = "" if last else ("%g" % round(self.rows[i][j], 10) if j == REV else cell_text(self.rows[i][j]))
                    free = self.typed_in(i, j)
                    item.setText(text)
                    item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | (Qt.ItemIsEditable if free else Qt.NoItemFlags))
                    item.setData(Qt.ForegroundRole, None if free else QtGui.QBrush(grey))
        finally:
            self._busy = False

    def typed_in(self, i, j):
        """Whether a cell takes a value: the start has no revolutions or height and stands on the circle."""
        if j == (REV if self.by_height else H):
            return False
        return i > 0 or j == P or (j == DIA and bool(self.own) and bool(self.own[0]))

    # ------------------------------------------------------------------------------------------------ what is typed
    def _typed(self, item):
        if self._busy:
            return
        i, j, text = item.row(), item.column(), item.text().strip()
        new = i >= len(self.rows)
        value = self._value(j, text)
        if value is not None and not (new and not self.rows):
            if new:
                last, before = self.rows[-1], self.rows[-2] if len(self.rows) > 1 else self.rows[-1]
                turns = last[REV] - before[REV] if last[REV] > before[REV] else 1.0
                self.rows.append([last[P], last[REV] + turns, last[H] + turns * max(last[P], SAME), last[DIA]])
                self.own.append(self.own[-1])
            self.rows[i][j] = value
            if j == DIA:
                self.own[i] = abs(value - self.circle) > 1e-7
        self.show_rows(self.by_height, self.circle)         # what cannot be read goes back to what it was
        if value is not None:
            self.edited.emit()

    @staticmethod
    def _value(column, text):
        from .curves import _length
        try:
            value = float(text.replace(",", ".")) if column == REV else _length(text)
        except ValueError:
            return None
        if value is None or not math.isfinite(value) or value < 0 or (value == 0 and column == DIA):
            return None
        return value

    def insert_row(self, i):
        """A row between row i and the next, half way; after the last one, a turn more."""
        a = self.rows[i]
        if i + 1 < len(self.rows):
            new, own = [(x + y) / 2.0 for x, y in zip(a, self.rows[i + 1])], self.own[i] or self.own[i + 1]
        else:
            new, own = [a[P], a[REV] + 1.0, a[H] + max(a[P], SAME), a[DIA]], self.own[i]
        self.rows.insert(i + 1, new)
        self.own.insert(i + 1, own)
        self._changed_rows()

    def delete_row(self, i):
        """The start and one row after it always stay."""
        if 0 < i < len(self.rows) and len(self.rows) > 2:
            del self.rows[i], self.own[i]
            self._changed_rows()

    def _changed_rows(self):
        self.show_rows(self.by_height, self.circle)
        self.edited.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete and self.state() != QtWidgets.QAbstractItemView.EditingState:
            self.delete_row(self.currentRow())
            event.accept()
            return
        super().keyPressEvent(event)

    def _menu(self, point):
        i = self.rowAt(point.y())
        if not 0 <= i < len(self.rows):
            return
        menu = QtWidgets.QMenu(self)
        menu.setObjectName("SWHelixRegionMenu")
        menu.addAction("Insert Row", lambda: self.insert_row(i))
        if i > 0 and len(self.rows) > 2:
            menu.addAction("Delete Row", lambda: self.delete_row(i))
        menu.exec(self.viewport().mapToGlobal(point))
