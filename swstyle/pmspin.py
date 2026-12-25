# SPDX-License-Identifier: LGPL-2.1-or-later
"""A PM number box that shows two decimals like SolidWorks ("10.00mm") and more only when the value needs them.

Pattern spacing, plane offsets and the reference geometry boxes keep three (or four) decimals so a typed 12.125
is kept as typed; Qt then wrote every value with all of them ("10.000mm"). This box writes trailing zeros only down
to two decimals, so a round value reads as in SolidWorks and a finer one still reads in full."""

from PySide import QtWidgets

SHOWN = 2


def trim(text, point, shown=SHOWN):
    """'10.000mm' style text without the trailing zeros past shown decimals (the unit is not in the text here)."""
    if point not in text:
        return text
    head, tail = text.split(point, 1)
    digits = len(tail) - len(tail.lstrip("0123456789"))
    frac, rest = tail[:digits], tail[digits:]
    while len(frac) > shown and frac.endswith("0"):
        frac = frac[:-1]
    return head + point + frac + rest


class TrimSpin(QtWidgets.QDoubleSpinBox):
    shown = SHOWN       # decimals always written

    def textFromValue(self, value):
        text = super().textFromValue(value)
        try:
            return trim(text, self.locale().decimalPoint(), self.shown)
        except Exception:
            return text
