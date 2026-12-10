# SPDX-License-Identifier: LGPL-2.1-or-later
"""Create a three-profile Loft with the SOLIDWORKS section interpolation."""

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets


COMMAND = "FreeWorks_ThreeSectionLoft"
TITLE = "Compatible Loft"


class Command:
    def GetResources(self):
        return {
            "MenuText": TITLE,
            "Pixmap": "PartDesign_AdditiveLoft",
            "ToolTip": "Select three origin-centered circle sketches to build a Loft that can be saved to a SOLIDWORKS Part file.",
        }

    def IsActive(self):
        doc = App.ActiveDocument
        return doc is not None and not Gui.Control.activeDialog() and any(
            obj.TypeId == "PartDesign::Body" for obj in doc.RootObjects)

    def Activated(self):
        import Part
        from swfiles import native_three_section_loft_author

        doc = App.ActiveDocument
        selected = Gui.Selection.getSelection()
        try:
            if len(selected) != 3 or any(obj.Document != doc or obj.TypeId != "Sketcher::SketchObject" for obj in selected):
                raise ValueError("Select the three circle sketches in the same Body.")
            body = selected[0].getParentGeoFeatureGroup()
            if body is None or body.TypeId != "PartDesign::Body":
                raise ValueError("Select the three circle sketches in the same Body.")
            feature = native_three_section_loft_author.create(doc, body, selected)
        except (AttributeError, OSError, ValueError, Part.OCCError) as error:
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), TITLE, str(error))
            return
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(feature)


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
