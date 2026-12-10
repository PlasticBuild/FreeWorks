# FreeWorks 0.5.1

FreeWorks is an add-on that gives stock FreeCAD a familiar CAD look and workflow. 0.5.1 is a **test release**: the 0.5.0 Release
Candidate 1 work plus a new install script. Most of what is new is about opening and saving SOLIDWORKS files without SOLIDWORKS installed, and
that work is not complete yet.

**Please read [KNOWN-LIMITATIONS-0.5.0-RC1.md](https://github.com/PlasticBuild/FreeWorks/blob/v0.5.1/KNOWN-LIMITATIONS-0.5.0-RC1.md) first.** It also ships in the zip. [SOLIDWORKS-FILE-SUPPORT-0.5.0.md](https://github.com/PlasticBuild/FreeWorks/blob/v0.5.1/SOLIDWORKS-FILE-SUPPORT-0.5.0.md)
lists in detail what opens and what saves back.

> **Update FreeCAD first.** This release is made and tested for **FreeCAD 26.3**, the newest FreeCAD. Please update to
> FreeCAD 26.3 before installing it: [download FreeCAD](https://www.freecad.org/downloads.php). If you need to stay on
> FreeCAD 1.1.4 for now, keep using [FreeWorks 0.4.1-alpha](https://github.com/PlasticBuild/FreeWorks/releases/tag/v0.4.1-alpha).

## Before you start
- **Keep your original SOLIDWORKS files.** Save to a new name, and open the result in SOLIDWORKS once before you rely on it.
- In most cases, when FreeCAD can't save an edit as a SOLIDWORKS file, it refuses and says why. The known limitations
  list the exceptions. Save as a FreeCAD file (.FCStd) to keep your FreeCAD edits.
- Made for stock FreeCAD 26.3 on Windows.

## Install (Windows)
1. Close FreeCAD. You need stock FreeCAD 26.3 for Windows.
2. Unzip `FreeWorks-0.5.1.zip`. It holds one folder, `FreeWorks`. (Unzipping with Windows Explorer or 7-Zip is much
   faster than PowerShell's Expand-Archive.)
3. Open PowerShell in the unzipped `FreeWorks` folder and run:
   `powershell -ExecutionPolicy Bypass -File .\install-freeworks.ps1`
   It asks FreeCAD 26.3 where its user `Mod` folder is and copies FreeWorks there (about 65,000 files, a few minutes,
   with progress shown). It works on any drive. An older `FreeWorks` folder is moved to `FreeWorks-backups` next to
   `Mod`; nothing is deleted.
   - Add `-DryRun` to see where it would install without changing anything.
   - To install somewhere else, set `$env:FREEWORKS_DIR` (a `Mod` folder or the `FreeWorks` folder) or pass `-Target <folder>`.
   - If you also have an older FreeCAD, or FreeCAD 26.3 is a portable copy, pass
     `-FreeCADCmd "<FreeCAD 26.3 folder>\bin\FreeCADCmd.exe"`. The script never installs for a FreeCAD older than 26.3.
4. Start FreeCAD. The ribbon, feature tree and view selector appear. Help > About should say FreeCAD 26.3.
5. To go back to plain FreeCAD, use Tools > Options > General > Switch to Stock FreeCAD. Nothing is deleted. To
   remove FreeWorks completely, close FreeCAD and delete the `FreeWorks` folder from `Mod`.

**Manual install** still works: in FreeCAD 26.3 open View > Panels > Python console, type `FreeCAD.getUserAppDataDir()`,
close FreeCAD, and copy the unzipped `FreeWorks` folder into the `Mod` folder inside that folder (create `Mod` if needed).

Work on copies of your SOLIDWORKS files, not the originals.

## Fixed in 0.5.1
- **Installing no longer needs a `D:` drive.** The new `install-freeworks.ps1` finds FreeCAD 26.3's own `Mod` folder,
  honours `FREEWORKS_DIR`, and stops with a clear message if a folder is on a drive that does not exist.

## New since 0.4.1

### SOLIDWORKS parts (.SLDPRT), without SOLIDWORKS
- **More parts open with their feature tree.** FreeCAD rebuilds the tree from the file, including files from
  SOLIDWORKS 2025, and checks it against the solid stored in the file. In our test set of 113 public parts, more than
  80 open with an exact, editable tree and about 10 more come close. Most others open as a plain solid, with a message saying why.
- **More edits save back to the part file:**
  - the depth of the first extrude, or of a later blind extrude or cut,
  - the angle of a Revolve that went a full turn (the only edit that saves back into 2025 files),
  - the radius of a fillet or the size of a chamfer (checked in FreeCAD only),
  - some sketch dimensions in simple sketches.

  More edit types are included but switched off while they are tested.
- **Saving is safer.** For supported SOLIDWORKS saves, files are written to a temporary file, read back and checked
  before they replace anything. When
  you save over an existing file, a .bak copy is kept.

### SOLIDWORKS assemblies (.SLDASM), without SOLIDWORKS
- **Assemblies open** with their parts, positions, subassemblies and most mates as FreeCAD joints. This includes Gear
  mates with their ratio, Hinge and Path mates.
- **These edits save back:**
  - moving or turning parts,
  - mate values,
  - flipped mates,
  - gear ratio,
  - the depth of a cut made in the assembly.

### SOLIDWORKS drawings (.SLDDRW), without SOLIDWORKS
- **Drawings open** with:
  - their sheets and views (including detail, section and alternate position views),
  - dimensions and notes,
  - center marks and center lines,
  - symbols and balloons,
  - bill of materials and revision tables.
- **These edits save back:**
  - moving and rescaling views,
  - note and dimension text,
  - adding and deleting notes,
  - adding some projected, model and detail views,
  - deleting and renaming views,
  - moving or deleting symbols, and editing their texts,
  - changing a one-digit balloon number,
  - symbols and balloons moving with their view,
  - a note's color, and deleting a note's leader,
  - table text,
  - deleting, hiding and showing dimensions, and adding back a deleted reference dimension,
  - deleting a center mark or center line,
  - adding or deleting a revision row,
  - hiding and turning views,
  - one straight section view through the front view, on simple drawings only (other drawings refuse the save).

### Interface
- Translations into Japanese, French, Spanish, Chinese (Simplified and Traditional), German, Italian and Brazilian
  Portuguese for the ribbon, tooltips, menus and most Options pages.
- **Sketching:** the snapping and automatic relation settings that match other CAD programs more closely are now on
  by default (Options > Sketch > Relations/Snaps). Settings you changed yourself are kept. 3D sketch Quick Snaps and
  a few Sketch page settings stay off; the known limitations list them.
- Options > General > **Switch to Stock FreeCAD** turns the add-on off from the next start. Nothing is deleted.
- **New tools, off by default** (switch them on in Options):
  - side-by-side part windows (Options > Display > Document windows),
  - a rebuild mark in the design tree (after a restart),
  - feature copy and move by dragging,
  - an interference check panel,
  - a rebuild question when you Save All on close,
  - sketch extrude from the context toolbar.

## Fixed
- **Chamfer edits** now reproduce the file changes SOLIDWORKS makes, on the chamfers we tested (checked in FreeCAD, not yet opened in
  SOLIDWORKS).
- **Some edits that were dropped are now refused instead.** These edits used to be left out of the saved SOLIDWORKS
  file without a message. Save As now refuses and says what to undo. The fixed edits:
  - reference dimensions and sketch relations in sketch parts,
  - hidden or suppressed assembly components,
  - drawing dimension changes that couldn't be saved,
  - renamed sketches.
- **Unchanged drawings with symbols** save again.
- **No more error box when the window title bar redraws.** (GitHub issue #8)
- **No more false "FreeCAD did not close normally" message** at start.
- **A possible hang** in the Relations panel while sketching is fixed.
- **No more crash when the pointer moves off a face** onto a plane or empty space (GitHub issue #17).
- **Some toolbar drop-down items work again** instead of failing with an error when clicked, such as
  Centrifugal Force under External Loads Advisor in Simulation.
- **Some task panels now get their normal look** (for example Fillet Options, Axis and Spline).
- **The menus now work right after your first File > New**, without clicking the window first.
- **No more crash when closing Section View** (View > Display > Section View).
- **Right-clicking a design tree row** shows its menu more reliably.
- **Picking a sketch edge before Extrude or Revolve** now uses the whole sketch, as other CAD programs do, instead of
  failing with "Wire is not closed". For Revolve and Revolved Cut, a picked straight line becomes the axis
  (GitHub issue #4).
- **View > Toolbars** works again.
- **Window menu:** Tile, the window list, Ctrl+Tab and New Window now work with drawings.
- **Picking a minimized window** from the Window list restores it, **Arrange Icons** works, and **Tile Horizontally**
  no longer overlaps windows when six or more are open.
- **Closing the last window of a drawing** now asks whether to save, then closes the drawing.
- **No more error** when a file dialog closes quickly.
- **Override Dims on Drag** no longer pulls a line's far end.
- **Rib:** flipping the material side now gives an error when the flipped side is open, as other CAD programs do.
- **Unchanged drawings with section and detail views** are no longer refused on Save As right after opening.
- **No more greyed-out buttons** for 3D Sketch, 3D Sketch On Plane, Offset On Surface and Spline On Surface while a
  2D sketch is open, or for Curve Driven, Sketch Driven, Table Driven, Fill and Variable Pattern, Rib, Mate Reference,
  Split Line and Boundary Boss/Base in an empty part. They now start, or say what to do first.
- **The Mate panel** gets its normal look again.
- **No more crash in the Mate panel** when you pick two cylindrical faces and then choose Tangent or Distance, or a hole and a point with Coincident.
- **Opening a SOLIDWORKS drawing** no longer adds center marks of its own.
- **Clicking a circle's radius on a line it touches** now adds Tangent.
- **FreeCAD 26.3:** fixes for sketch axis lines, the status bar, editing mates, Simulation, Revolve side options and
  part colors in assemblies.
- **File > New** no longer leaves the Start page on top of the new part (GitHub issue #15).
- **No more crash** when closing a part while Camera View is on, or when deleting a body while a Rectangle or Slot is
  being drawn. Sketch tools no longer stay blocked after a part is closed mid-tool.
- **Tiled windows:** the flyout tree no longer shows an old document or spills over the next window, and pressing F9
  twice keeps the property panel page. The view toolbar wraps to a second row only when the view is narrow.
- **Options:** Reset All and Reset This Page now also reset twelve check boxes that were missed, such as Sheet Metal.
- **Help:** the API Help pages and tooltips no longer show internal command names.
- **Drawing notes with their leader turned off** no longer show a leader when the drawing opens.
- **Tangent Arc** should no longer flip to a 90-degree arc after a far first move (checked with scripted moves).

## Known limitations
See [KNOWN-LIMITATIONS-0.5.0-RC1.md](https://github.com/PlasticBuild/FreeWorks/blob/v0.5.1/KNOWN-LIMITATIONS-0.5.0-RC1.md). In short:
- **The feature tree doesn't come back for every part.** Parts that don't rebuild exactly open as a plain solid.
- **Only some edits save back as SOLIDWORKS files.** Most other edits are refused with a message; the known limitations
  list the exceptions.
- **Assemblies:** adding or deleting parts, adding or deleting mates and renaming parts aren't supported yet.
- **Drawings:** adding most dimensions, adding section views to most drawings, and adding
  auxiliary, crop or broken-out views aren't supported yet. Adding a section view to an existing SOLIDWORKS drawing works only on some drawings, mainly ones whose title block matches the measured layout. Others are refused with a message, and the file is not changed. Drawings were tested on test drawings only.
- **With SOLIDWORKS installed,** FreeCAD uses SOLIDWORKS automatically to read and write the feature tree. This was not re-tested for
  this release.
- **Translations** have not been reviewed by native speakers.

## What's still missing
- **Full SOLIDWORKS file compatibility.** Many parts, assemblies and drawings open, but not every file opens with its
  full feature tree, and only the edits listed above save back.
- **Assembly edits:** adding or deleting parts, adding or deleting mates, and renaming parts.
- **Drawing edits:** adding most dimensions, section views on most drawings, and auxiliary, crop and broken-out views.
- **Some edits that are built but switched off** while they are tested, such as more sketch, feature and drawing edits.
- **On FreeCAD 26.3:** Simulation report publishing is off for now, Mesh Control ratio and mesh tolerance are not applied
  yet, and the Revolve panel can stay open after OK. The known limitations list the details.
- **Setup program:** there is no setup .exe; use the zip and the install script.
- **Linux and macOS** have not been tested.

## What's coming next
- **Release Candidate 2** aims at **full SOLIDWORKS file compatibility**: opening parts, assemblies and drawings with
  their full feature trees, and saving edits back.
- **The full 0.5.0 release** adds the fixes found in testing and turns on the edits and tools that are switched off
  or held back for now once they pass their checks, including the FreeCAD 26.3 Simulation and Revolve fixes above.
- Please report anything that goes wrong. Your reports decide what is fixed first.

## Reporting problems
Please use the project's GitHub Issues page:
https://github.com/PlasticBuild/FreeWorks/issues

[KNOWN-LIMITATIONS-0.5.0-RC1.md](https://github.com/PlasticBuild/FreeWorks/blob/v0.5.1/KNOWN-LIMITATIONS-0.5.0-RC1.md) says what to include. Please keep your original file, and attach it if you can share it.

