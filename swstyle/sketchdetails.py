# SPDX-License-Identifier: LGPL-2.1-or-later
"""sketchmsg2-1218: five small sketch details read off SOLIDWORKS 2024 (solidworks-study shots 04, 30, 30b,
43a and FINDINGS), behind one switch, Mod/FreeWorks SketchDetailsSW (default on); off = 1103s.

1. Status-bar prompts say "Select ..." as SOLIDWORKS does (pmprompts.sw_words), a page's own Message shown
   as written, and the prompts with a SOLIDWORKS reading in its exact words.
2. Rectangle and Slot Parameters boxes are greyed until the first point is clicked (paramedit).
3. The Rectangle PropertyManager has no Options group (nativepms.FwRectanglePage).
4. Sketch with nothing picked draws the Front, Top and Right planes as blue outlines with their names in
   blue slanted letters inside a top corner, dotted dark lines where they cross, and an orange outline
   under the pointer (sketchstart.PlaneOverlay).
5. The Edit Sketch box has no icon left of its title (sketchstart.PlanePicker, propertymanager._title)."""


def on():
    try:
        from . import paths
        return paths.params().GetBool("SketchDetailsSW", True)
    except Exception:
        return True
