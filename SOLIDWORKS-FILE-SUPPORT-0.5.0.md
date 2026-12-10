# SOLIDWORKS file support in 0.5.0 (Release Candidate 1)

This is a Release Candidate: SOLIDWORKS file support is not complete. See KNOWN-LIMITATIONS-0.5.0-RC1.md for the
plain list of what doesn't work yet.

This page covers what FreeCAD with this add-on does with SOLIDWORKS part (.SLDPRT), assembly (.SLDASM) and drawing (.SLDDRW) files. For each kind of file it says three things: what opens, what you can change and save back as a SOLIDWORKS file, and what is refused.

## The short version
- **Opening.** SOLIDWORKS files open without SOLIDWORKS installed. Parts from SOLIDWORKS 2015 to 2025 open as a solid (parts with no solid of their own bring in only planes and sketches). Many also open with their feature tree, so you can edit them as FreeCAD features.
- **Saving back.** FreeCAD writes a SOLIDWORKS file itself only for edits it knows exactly. Each of these edits was compared with files that SOLIDWORKS saved for the same change. The tables below say which ones SOLIDWORKS has also opened.
- **Refusals.** If FreeCAD can't write your edit safely, it says so in plain words and offers safe choices: save as STEP, save as a FreeCAD file, or (for parts) save only the active Body. It refuses unsupported edits instead of writing changes it can't check.
- **Unchanged files.** A part, drawing or most assemblies you opened and didn't change are saved back byte for byte. The exception is a drawing that contains a broken-out view, which is refused.
- **File versions.**
  - Files FreeCAD writes keep the SOLIDWORKS version they came from where that version is supported. Otherwise they are SOLIDWORKS 2024 files.
  - Older SOLIDWORKS versions can't open newer files: a 2024 file won't open in SOLIDWORKS 2023 or older.
  - Saving to 2023 or 2022 is offered only for a few kinds of part, and is experimental.
  - 2025 files can be opened, but written back only after a Revolve angle change. 2026 files were not in our test set.
- **With SOLIDWORKS installed** on the same computer, FreeCAD uses SOLIDWORKS automatically: SOLIDWORKS itself writes the part, with its feature tree. It was not re-tested
  for 0.5.0. The advanced setting UseSolidWorks turns it off.

## Parts (.SLDPRT)

### What opens
| File version | Opens as | Notes |
|---|---|---|
| 2015 to 2024 | A solid (parts with no solid of their own bring in only planes and sketches). A FreeCAD feature tree when the features can be read | The tree is rebuilt from the file: sketches, extrudes, cuts, revolves, fillets, chamfers, patterns, mirrors, hole-wizard holes, shells and lofts. The rebuilt part must match the stored solid. Otherwise it opens as a plain solid and says why. |
| 2025 | A solid. A feature tree for many parts | 2025 sketches, including sketches on offset planes, and Sweep, Loft, Dome, Shell and fillets are read. Sketches placed on a model face may open without their plane. |
| Older than 2015 | Not supported | You get a message saying so. |

Parts with configurations open in their active configuration.

**How often the tree comes back.** In our test set of 113 public parts, 88 open with a feature tree that matches the
stored shape, and 11 more come close (all under 0.5% off, one with a pattern missing). 11 open with the exact shape
as a plain solid, and 3 motion-helper parts (belts, a chain path) bring in only planes and sketches. When the rebuilt tree
doesn't match the stored solid, FreeCAD warns you and uses the solid stored in the file.

### What saves back as a SOLIDWORKS file
"Checked in SOLIDWORKS" means that SOLIDWORKS 2024 opened a file FreeCAD wrote, rebuilt it, and that you could keep editing it. "FreeCAD only" means the saved file reopens correctly in FreeCAD, and the SOLIDWORKS check is still pending.

| Change made in FreeCAD | Applies to | Status |
|---|---|---|
| Nothing changed | Any part: the original file is written back unchanged | Checked (byte-identical copy) |
| Angle of a revolve, a full turn to a partial turn and back | Revolved parts, including 2025 files | Checked in SOLIDWORKS |
| Radius of a fillet or size of a chamfer | Fillets and chamfers FreeCAD can resize exactly | FreeCAD only |
| Depth of the first extrude (Pad), or of a later blind extrude or cut (Pocket) | Parts whose solid FreeCAD can stretch exactly, the way SOLIDWORKS does. Most single-body extruded parts qualify | FreeCAD only |
| Sizes in the tested part types | Cylinders and rectangular blocks, square plates and square tubes, D-shaped blocks, plates with holes, pockets, patterns and mirrors, two-body stepped parts, bearings, grooved rings, lofts and cylinder shells. You can change their radii, depths, spacings, angles and thicknesses | Checked in SOLIDWORKS for the 2024 files of each family. Files kept in an older version: FreeCAD only |
| Sketch-only parts with three lines: move the sketch and add a horizontal, vertical or aligned dimension, a second dimension next to the first one, or an angle between the first two lines | Three-line sketch parts | Checked in SOLIDWORKS. Re-saving those files after a further change: being checked |
| Sketch-only parts with a circle and an arc: add a diameter on the circle (changing it resizes the circle about its center) and a radius on the arc next to it | The circle-and-arc sketch part | FreeCAD only (SOLIDWORKS checks are queued) |

Dimensions you add to a sketch show in SOLIDWORKS as D1 and D2, and they reopen in FreeCAD as constraints with the same names.

### What is refused, and why
- **An unsupported edit.** Examples: a new or deleted feature, a changed sketch shape on a solid part, an end-condition change, more than one change in one save. These are refused with the safe choices listed under "The short version". With SOLIDWORKS installed, SOLIDWORKS can write the part instead.
- **Sketch edits:**
  - Moving a circle or arc.
  - Changing the arc radius while the circle's diameter is deleted or re-added.
  - Placing a radius label to the left of the arc's center.
  - Adding a kind of dimension FreeCAD doesn't support yet.
  
  Each refusal message says what to undo.
- **Parts with more than one configuration:** value edits (depths, angles, fillet and chamfer sizes) are refused,
  with a message that says why. Configured tube and profile parts are the exception: their edits are saved per
  configuration. Saving other configured parts comes in 0.5.1.
- **Adding dimensions to SOLIDWORKS sketches** is on by default. It can be switched off with an advanced setting (NativeD1Create, under Tools > Edit parameters, then BaseApp > Preferences > Mod > FreeWorks > SolidWorksFiles). When it is off, Save As says so and asks you to delete the new dimension.
- **Saving as a SOLIDWORKS version** other than the source version, 2024, or the experimental 2023/2022 choices.

## Assemblies (.SLDASM)

### What opens
- Assembly components (except component patterns), with their positions, rotations and fixed (grounded) state, and
  with the part files they use.
- Mates become FreeCAD joints:
  - Coincident, Concentric, Parallel, Perpendicular, Tangent, Distance, Angle, Lock, Limit Distance, Width, Gear (with
    the ratio stored in the file), Hinge (as a turning joint) and Path (made on the path curve stored in the file).
  - Mates FreeCAD has no match for (Screw, Rack and Pinion, Slot, Cam) are kept untouched in the file and listed in the message shown when the file opens.
- Cut-Extrude features made in the assembly open with their depth.
- The 15 SOLIDWORKS sample assemblies were used as a test set; 171 of their 199 mates open as working joints.

### What saves back as a SOLIDWORKS file
| Change made in FreeCAD | Status |
|---|---|
| Nothing changed: the original file is written back unchanged (a few assemblies with special joints, such as universal joints, are re-written instead) | Checked (byte-identical copy) |
| Depth of a Cut-Extrude made in the assembly | Checked in SOLIDWORKS (opened with 0 errors) |
| Mate values (distances, gear ratios), component positions and rotations, flipped mates | FreeCAD only |
| Edits to sub-assemblies, written next to the saved top assembly (parts you didn't change are copied unchanged) | FreeCAD only |

### What is refused, and why
- Suppressing a mate, changing a mate's type, motion limits, offsets or second distance, Lock rotation on a
  concentric mate, or scaling a part or making it into an array.
- Saving an assembly with mates FreeCAD can only approximate (for example Path mates), even if unchanged. Save it as
  a FreeCAD file instead.
- Adding or deleting components, adding mates, renaming a component, changing hide or suppress state, or switching
  configurations. These are still in testing (planned for 0.5.1).
- Deleting a mate. In tests, SOLIDWORKS opened some saved assemblies with no mates at all, so it is refused until
  0.5.1. Save as a FreeCAD file instead.
- Saving an assembly that was opened without all its part files. Put the part files in the same folder as the
  assembly, open it again and save, or save as a FreeCAD file.
- Saving while a joint does not hold. The message names the joint, so you can fix it first.
- Screw, Rack and Pinion, Slot and Cam mates, component patterns, and assembly hole series and fillets: not rebuilt yet.

## Drawings (.SLDDRW)

### What opens
- The sheets, in order, with their paper size and sheet scale.
- Views: front, top, right and isometric model views, projected views, detail and section views, and alternate
  position views of assemblies. Each view is a FreeCAD TechDraw view of the part, and the part opens editable, so a
  change to the part shows in the views.
- The dimensions on the views, including diameter and radius.
- Sheet notes and notes inside views.
- Center marks and center lines.
- Surface finish symbols, datum tags, geometric tolerance frames and balloons, with their leaders.
- Bill of materials and revision tables.

### What saves back as a SOLIDWORKS file
"Matches SOLIDWORKS's own saves" means the bytes FreeCAD writes were compared with files SOLIDWORKS saved for the
same change.

| Change made in FreeCAD | Status |
|---|---|
| Nothing changed: the original file is written back unchanged (except a drawing with a broken-out view, which is refused) | Checked (byte-identical copy) |
| Moving a view, changing a view's scale, including views of assembly drawings (center marks and notes inside the view move and scale with it; views projected from it do not follow, so move them by the same amount); rescaling a view that has symbols or balloons is not saved yet | Matches SOLIDWORKS's own saves; checked in SOLIDWORKS |
| Moving a view with its surface finish symbols, datum tags, geometric tolerance frames and balloons | Checked in SOLIDWORKS |
| Changing a note's color on its own, or deleting a note's leader | Checked in SOLIDWORKS |
| Moving a sheet note, or a dimension's text | Matches SOLIDWORKS's own saves |
| Changing a one-line note's text | Matches SOLIDWORKS's own saves |
| Moving, editing or deleting a note inside a view | Checked in SOLIDWORKS |
| Adding a sheet note, one line or several | Matches SOLIDWORKS's own saves |
| Deleting a sheet note | FreeCAD only (SOLIDWORKS check pending) |
| Changing a dimension's text: prefix, suffix, or the whole text | Checked in SOLIDWORKS |
| Adding a view: a projected Top, Bottom, Left or Right view, or a Right or Isometric model view | FreeCAD only (SOLIDWORKS check pending) |
| Adding a detail view (not on a drawing that has a broken-out view) | Checked in SOLIDWORKS |
| Deleting a dimension, hiding a dimension, or showing a hidden one again | FreeCAD only (SOLIDWORKS check pending) |
| Adding a reference dimension on exactly the edges that another reference dimension of the same type in that view already measures | Checked in SOLIDWORKS |
| Hiding a view, or turning a view (its notes, leaders and dimensions turn with it) | FreeCAD only (SOLIDWORKS check pending) |
| Deleting a view (delete its projected views first) | Matches SOLIDWORKS's own saves |
| Adding one straight section view (a horizontal or vertical cut through the middle of the front view, label A) to a simple drawing close to the template | Checked in SOLIDWORKS |
| Renaming a view, changing a detail or section label letter | Matches SOLIDWORKS's own saves |
| Deleting a whole center mark | Matches SOLIDWORKS's own saves |
| Deleting a center line | FreeCAD only (SOLIDWORKS check pending) |
| Moving or deleting a surface finish symbol, datum tag, geometric tolerance frame or balloon | Matches SOLIDWORKS's own saves |
| Changing a one-character balloon to another single digit (for example 1 to 7) | Checked in SOLIDWORKS |
| Editing a surface finish symbol, datum tag (one or two capital letters) or geometric tolerance frame text, including the secondary datum letter | Checked in SOLIDWORKS |
| Changing a revision table or bill of materials cell's text | Checked in SOLIDWORKS |
| Adding or deleting a revision table row, deleting a revision table, editing bill of materials headers | FreeCAD only (SOLIDWORKS check pending) |
| Editing the part a drawing shows: the part is saved beside the drawing | FreeCAD only (SOLIDWORKS check pending) |

### What is refused, and why
- Editing a table title that is shown (for example a BOM title). Other table cells still save.
- Moving a view on a drawing with balloons or symbols, when other annotations of that view would have to move with it.
- Emptying the last revision row's REV. text, or filling an empty REV. text (including adding a revision row with an
  empty REV.).
- Saving a drawing that contains a broken-out view, even with no edits (this includes note, view, detail and section
  edits on it). SOLIDWORKS doesn't open our saves of these drawings, so save as a FreeCAD file instead.
Save As .SLDDRW stops with a message that names each change it can't store yet. Saving as a FreeCAD file keeps your
FreeCAD edits.
- Adding any other dimension.
- Adding a section view to most drawings. It saves only on simple drawings that are close to the template, as a
  straight cut through the middle of the front view, and never on a drawing that has a broken-out view. On other
  drawings FreeCAD refuses with a message, so save as a
  FreeCAD file instead (the general fix is planned for 0.5.1). Offset, aligned and half sections are not saved.
- Adding a detail view to a drawing that has a broken-out view. FreeCAD refuses with a message, so save as a FreeCAD
  file instead.
- Adding an auxiliary, crop, break or broken-out view, or any view that isn't a plain view of a part the drawing
  already uses.
- Changing a view's display style, hidden or tangent lines, or caption.
- About 70 other view, note, dimension, balloon, symbol, table, leader and sheet property edits, for example dimension tolerances, a
  dimension's number of decimal places, note wrap width and title block texts.
- Changing the sheet scale, or adding, removing, renaming or reordering sheets.
- Moving or resizing a detail circle, or moving a section line.
- Changing a note's font, size, bold or italic (or its color together with one of those).
- Any other balloon text change (letters, two or more characters, empty balloons), or dragging a balloon's arrow off its point (moving the balloon itself is saved).
- Moving a datum tag that sits on a slanted edge, or deleting a symbol's leader on its own.
- Changing a datum label to anything but one or two capital letters, or a symbol text to more than one line.
- Moving a center mark, deleting one arm of it, or adding center marks, center lines or cosmetic lines.
- Two revision tables on one sheet, adding more than one revision row at once, or editing the bill of materials
  quantity (QTY.) header.
- Adding or changing a section's hatch.
- Two notes with the same text: give them different text before moving, editing or deleting one.

## Before you rely on it
- Keep your original SOLIDWORKS file until you have opened the saved one in SOLIDWORKS once.
- When a Save As is refused, saving as a FreeCAD file keeps your FreeCAD edits.
