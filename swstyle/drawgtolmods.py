# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the feature control frame's All around / All over leader, Between, Unequally disposed and the
ASME Y14.5 2018 modifiers (dynamic profile, translation, continuous feature).

SolidWorks' Geometric Tolerance PM has, besides the frame's cells:
- All around and All over (ASME Y14.5): a small circle (two concentric circles for All over) where the leader
  bends, saying the tolerance applies all the way round the profile / over every surface;
- Between: two labels under the frame with the between arrow ("A ↔ B"), limiting a profile to the stretch
  between two points;
- Unequally disposed (ASME Y14.5 2009/2018): Ⓤ and the amount added outside the true profile after the
  tolerance ("0.5Ⓤ0.2").
- ASME Y14.5 2018: dynamic profile (▲ after the tolerance), translation (▷ after a datum reference) and
  continuous feature (CF before the frame).
Here none of these could be made: Ⓤ was only in the Note's Symbol Library (typed into the tolerance by hand),
and no leader circle or between line could be drawn on a frame.

On, the Geometric Tolerance PM's Modifiers group has All around and All over (one or neither), Between (two label
fields) and Unequally disposed (its amount), Dynamic profile, Continuous feature (CF) and Translation (which datum
reference: None, Primary, Secondary, Tertiary). The leader circle goes at the leader's first jog, or, with no jog,
just off the frame where the leader leaves it; Between's line goes under the frame (under the Below frame text
when there is one); Ⓤ and its amount follow the tolerance in its cell. The controls are named SWGtol*, so a placed
frame's pick-to-edit PM keeps and restores them (drawannotedit).

Off by default until the PC check passes: Preferences parameter "GtolModifiers" (Mod/FreeWorks/Drawings) = True,
read when the PM opens (off: the PM has no such controls). install() (drawannot calls it when it loads) wraps
GeometricTolerancePanel's build, cells and place, and drawannot.gtol_svg.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "GtolModifiers"
UNEQUAL = "Ⓤ"
BETWEEN = "↔"
DYNAMIC = "\u25b2"
TRANSLATION = "\u25b7"
RING = 1.2              # sheet mm: the all around circle's radius

_FW_SEEN = set()
_CTX = []               # the PM placing a frame: {"around", "between", "below"}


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


def unequal_cell(cell, tol, amount):
    """The tolerance cell with Ⓤ and amount right after the tolerance value."""
    if not amount:
        return cell
    at = cell.find(tol) if tol else -1
    if at < 0:
        return cell + UNEQUAL + amount
    end = at + len(tol)
    return cell[:end] + UNEQUAL + amount + cell[end:]


def after_tolerance(cell, tol, mark):
    """mark right after the tolerance value (and after Ⓤ and its amount when there)."""
    if not tol or cell.find(tol) < 0:
        return cell + mark
    end = cell.find(tol) + len(tol)
    if cell[end:end + 1] == UNEQUAL:
        end += 1
        while end < len(cell) and (cell[end].isdigit() or cell[end] in ".,"):
            end += 1
    return cell[:end] + mark + cell[end:]


def translated(cells, datums, n):
    """The cells with ▷ after the n-th datum reference (0 primary) when it has one."""
    named = [d for d in datums if d]
    if n >= len(datums) or not datums[n]:
        return cells
    k = named.index(datums[n])
    lead = len(cells) - len(named)
    i = lead + k
    if 0 <= i < len(cells) and cells[i].startswith(datums[n]):
        cells = list(cells)
        cells[i] = datums[n] + TRANSLATION + cells[i][len(datums[n]):]
    return cells


def between_text(a, b):
    a, b = (a or "").strip(), (b or "").strip()
    return "%s %s %s" % (a, BETWEEN, b) if a and b else ""


def _width(DA, cells):
    h = DA.TEXT_SIZE * 2.0
    return sum(max(h, DA._text_width(c, DA.TEXT_SIZE) + 2.5) for c in cells)


def ring_at(DA, cells, second, at, tip, jogs, angle, bent):
    """Where the all around circle goes (svg coordinates about the frame's centre), None with no leader."""
    if tip is None:
        return None
    if jogs:
        return DA._rel(at, jogs[0])
    tx, ty = DA._rel(at, tip)
    total = max(_width(DA, cells), _width(DA, second) if second else 0.0)
    anchor = "Closest"
    try:
        anchor = DA._doc_row(App.ActiveDocument, "Geometric Tolerances", "Leader anchor", "Closest")
    except Exception as error:
        _fw_log("drawgtolmods anchor", error)
    sx = -total / 2 if (anchor == "Left" or anchor not in ("Left", "Right") and tx < 0) else total / 2
    sy = 0.0
    if angle:
        ca, sa = math.cos(math.radians(-angle)), math.sin(math.radians(-angle))
        sx, sy = sx * ca, sx * sa
    if bent:
        sx += 3.0 if tx >= sx else -3.0           # the shoulder's end
    dx, dy = tx - sx, ty - sy
    L = math.hypot(dx, dy)
    if L < 1e-9:
        return sx, sy
    step = min(RING * 2.0, L / 2.0)
    return sx + dx / L * step, sy + dy / L * step


def ring_svg(x, y, over):
    out = '<circle cx="%g" cy="%g" r="%g" fill="none" stroke="#000" stroke-width="0.25"/>' % (x, y, RING)
    if over:
        out += '<circle cx="%g" cy="%g" r="%g" fill="none" stroke="#000" stroke-width="0.25"/>' % (x, y, RING * 1.6)
    return out


def install(DA):
    if getattr(DA, "_fw_gtol_mods", False):
        return
    from PySide import QtWidgets
    P = DA.GeometricTolerancePanel
    build0, cells0, place0 = P.build, P.cells, P.place

    def build(self, _build0=build0):
        _build0(self)
        self._fw_mods = False
        if not enabled():
            return
        try:
            box = self.free.parentWidget()
            lay = box.layout()
            self.around = QtWidgets.QCheckBox("All around", box)
            self.around.setObjectName("SWGtolAllAround")
            self.over = QtWidgets.QCheckBox("All over", box)
            self.over.setObjectName("SWGtolAllOver")
            self.around.toggled.connect(lambda on: on and self.over.setChecked(False))
            self.over.toggled.connect(lambda on: on and self.around.setChecked(False))
            row = QtWidgets.QHBoxLayout()
            self.between_a = QtWidgets.QLineEdit("", box)
            self.between_a.setObjectName("SWGtolBetweenFrom")
            self.between_b = QtWidgets.QLineEdit("", box)
            self.between_b.setObjectName("SWGtolBetweenTo")
            row.addWidget(QtWidgets.QLabel("Between:", box))
            row.addWidget(self.between_a)
            row.addWidget(QtWidgets.QLabel(BETWEEN, box))
            row.addWidget(self.between_b)
            urow = QtWidgets.QHBoxLayout()
            self.unequal = QtWidgets.QCheckBox("Unequally disposed " + UNEQUAL, box)
            self.unequal.setObjectName("SWGtolUnequal")
            self.unequal_v = QtWidgets.QLineEdit("", box)
            self.unequal_v.setObjectName("SWGtolUnequalValue")
            self.unequal_v.setToolTip("How much of the tolerance zone is outside the true profile")
            urow.addWidget(self.unequal)
            urow.addWidget(self.unequal_v)
            lay.addWidget(self.around)
            lay.addWidget(self.over)
            lay.addLayout(row)
            lay.addLayout(urow)
            # ASME Y14.5 2018: dynamic profile (after the tolerance), translation (on a datum reference),
            # continuous feature (CF, before the frame)
            self.dynamic = QtWidgets.QCheckBox("Dynamic profile " + DYNAMIC, box)
            self.dynamic.setObjectName("SWGtolDynamicProfile")
            self.cf = QtWidgets.QCheckBox("Continuous feature (CF)", box)
            self.cf.setObjectName("SWGtolContinuousFeature")
            trow = QtWidgets.QHBoxLayout()
            self.translation = QtWidgets.QComboBox(box)
            self.translation.setObjectName("SWGtolTranslation")
            self.translation.addItems(["None", "Primary", "Secondary", "Tertiary"])
            self.translation.setToolTip("The datum reference that may translate (" + TRANSLATION + ")")
            trow.addWidget(QtWidgets.QLabel("Translation " + TRANSLATION + ":", box))
            trow.addWidget(self.translation)
            lay.addWidget(self.dynamic)
            lay.addWidget(self.cf)
            lay.addLayout(trow)
            self._fw_mods = True
        except Exception as error:
            _fw_log("drawgtolmods build", error)

    def cells(self, _cells0=cells0):
        out = _cells0(self)
        if getattr(self, "_fw_mods", False) and self.unequal.isChecked() and len(out) > 1:
            out = list(out)
            out[1] = unequal_cell(out[1], self.tol.text(), self.unequal_v.text().strip())
        if getattr(self, "_fw_mods", False) and len(out) > 1:
            out = list(out)
            if self.dynamic.isChecked():
                out[1] = after_tolerance(out[1], self.tol.text(), DYNAMIC)
            n = self.translation.currentIndex() - 1
            if 0 <= n < len(self.datums):
                out = translated(out, [e.text().strip() for e in self.datums], n)
        return out

    def place(self, p, tip, _place0=place0):
        if not getattr(self, "_fw_mods", False):
            return _place0(self, p, tip)
        around = "over" if self.over.isChecked() else ("around" if self.around.isChecked() else "")
        _CTX.append({"cf": self.cf.isChecked(), "around": around, "between": between_text(self.between_a.text(), self.between_b.text()),
                     "below": bool(self.below.text()), "bent": self.leader_kind_text() == "Bent Leader"})
        try:
            return _place0(self, p, tip)
        finally:
            _CTX.pop()
    P.build, P.cells, P.place = build, cells, place
    gtol0 = DA.gtol_svg

    def gtol_svg(cells, at, tip=None, second=None, angle=0.0, _gtol0=gtol0, **kw):
        body, reach = _gtol0(cells, at, tip, second, angle=angle, **kw)
        if not _CTX:
            return body, reach
        ctx = _CTX[-1]
        try:
            if ctx["around"]:
                q = ring_at(DA, cells, second, at, tip, kw.get("jogs") or (), angle, ctx["bent"])
                if q is not None:
                    body += ring_svg(q[0], q[1], ctx["around"] == "over")
            if ctx.get("cf"):                        # CF just before the frame, on its middle line
                x = -max(_width(DA, cells), _width(DA, second) if second else 0.0) / 2 - 1.0
                body += ('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g" text-anchor="end">CF</text>'
                         % (x, DA.TEXT_SIZE * 0.35, DA.TEXT_SIZE))
                reach = max(reach, -x + DA.TEXT_SIZE * 2)
            if ctx["between"]:
                rows = 2 if second else 1
                half = DA.TEXT_SIZE * rows
                y = half + DA.TEXT_SIZE + 0.5 + ((DA.TEXT_SIZE + 1.0) if ctx["below"] else 0.0)
                x = -max(_width(DA, cells), _width(DA, second) if second else 0.0) / 2
                body += ('<text x="%g" y="%g" font-family="osifont, Arial" font-size="%g">%s</text>'
                         % (x, y, DA.TEXT_SIZE, DA._esc(ctx["between"])))
                reach = max(reach, y + DA.TEXT_SIZE)
        except Exception as error:
            _fw_log("drawgtolmods svg", error)
        return body, reach
    DA.gtol_svg = gtol_svg
    DA._fw_gtol_mods = True
