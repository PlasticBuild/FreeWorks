# FreeWorks 0.5.0 Release Candidate 1: known limitations

**Please read this before you use 0.5.0 RC1 on real work.**

"Release Candidate 1" means this is a test release. It is the build we plan to call 0.5.0, but we want people to try it
first and tell us what breaks. Most of the limits below are about **SOLIDWORKS files**. Work you save as a FreeCAD file
(.FCStd) is not affected by these SOLIDWORKS file limits.

## The short version
1. **Keep your original SOLIDWORKS files.** Save to a new name, and open the result in SOLIDWORKS once before you rely on it.
2. **Opening a SOLIDWORKS part gives you its shape** (SOLIDWORKS 2015 to 2025). The editable **feature tree** comes
   back exactly for 88 of the 113 parts in our test set, and close for 11 more. Otherwise the part opens as a plain
   solid and tells you why.
3. **Saving back as a SOLIDWORKS file only works for certain edits.** For any other edit, FreeCAD refuses the save and
   says why. Nothing is dropped without a message. **Save As FreeCAD file keeps your FreeCAD edits.**
4. **With SOLIDWORKS installed** on the same computer, FreeCAD hands SOLIDWORKS files to SOLIDWORKS, which reads and
   writes the feature tree directly. This happens automatically, but it was not re-tested for 0.5.0. Without
   SOLIDWORKS, accuracy depends on the part.
5. **Drawings were tested on test drawings only**, not on a large set of real-world drawings.

## Before you start
- RC1 is made for **stock FreeCAD 26.3 on Windows**. Most of the earlier testing was on FreeCAD 1.1.4. Linux was checked only by automated tests. macOS was not tested.
- **FreeCAD 26.3:** the main areas (sketch snapping and automatic relations, selection, property panels, detail views,
  hole threads, Revolve options) behave the same as on 1.1.4. Things to know on 26.3:
  - FreeCAD 26.3 itself warns "created with an older FreeCAD version" when it saves files from 1.1. You can turn this
    off in Edit > Preferences > General > Document.
  - A file saved in 26.3 may not open fully in 1.1.4, because 26.3 adds new feature and constraint types. Keep 1.1
    copies of your files.
  - 26.3's new sketch Text and Group constraints are skipped by Move/Copy Entities.
  - On FreeCAD 26.3, a Simulation Mesh Control applies its element size, but its Ratio (how fast the size grows away from the control) and the Mesh tolerance setting are not applied yet.
  - On FreeCAD 26.3, Simulation Report Options > Publish is turned off for now and shows a message instead. Your report options are kept.
  - On FreeCAD 26.3, saving a picture of the view (View > Save Picture) while a Simulation result plot is shown may stop responding. Hide the plot first.
  - On FreeCAD 26.3, the Revolve panel may stay open after OK. Close it with Close or Escape.
  - A Revolve set to Up To Face can fail with "Could not revolve the sketch!" after the model it points at changes. Edit the Revolve and pick the face again. This also happens with FreeCAD's own Revolution on 26.3.
  - **Rigid groups** made with 26.3's own Assembly > Create Rigid Group show in the Mates folder under FreeCAD's name
    (RigidGroupJoint), and are not listed in a component's "Mates in" folder. They work and solve normally.
  - **Open ECAD File** (circuit board import) does nothing on 26.3, because FreeCAD 26.3 no longer includes its circuit-board
    (IDF) importer. It works on 1.1.4. Export to ECAD (STEP) is not affected.
  - The add-on goes in the Mod folder inside the folder shown when you type FreeCAD.getUserAppDataDir() in
    the Python console (View > Panels > Python console) and press Enter. On 26.3 that is the same folder as 1.1 (v1-1), unless you accepted 26.3's offer to migrate your settings
    (then v26-3). Without migrating, FreeCAD 1.1 and 26.3 share the same add-on and settings.
- **Assembly video export to MP4** needs ffmpeg, a free video program you install separately. AVI and PNG work
  without it.
- Many of the newer tools are **off by default**. You can switch them on in Tools > Options. They are off because they
  haven't had enough real use yet. The release notes list them.
- Options > General > **Switch to Stock FreeCAD** turns the add-on off from the next start. Nothing is deleted.

## Sketching
- **Offset Entities on an open line or chain** adds two short construction lines joining the ends of the original
  and the offset. They hold the offset in place. Other CAD programs may not add them.
- **Linear and Circular Sketch Pattern:** changing the spacing of a pattern whose first entity has no dimensions can
  move the whole row slightly (about 1 mm), not only the copies. Dimension the first entity to stop it.
- **Line tool:** the number next to the pointer shows the angle only while the line is level or upright. Elsewhere it
  shows only the length.
- **3D Sketch:** the small plane marker follows the pointer the whole time. In other CAD programs it may stay at the first point.
- **Centerpoint Arc:** an end placed straight above or level with the center gets a Vertical or Horizontal relation to
  it. Other CAD programs may not add this.
- **Display/Delete Relations** lists a few rows that other CAD programs leave out: one Tangent row for every side of
  an inscribed polygon (beside Patterned), a slot's own Tangent and Equal rows, and two Coincident rows for the corner
  point a Sketch Fillet keeps.
- **Changing a dimension** can move more of the sketch than other CAD programs do: FreeCAD may move any free entity,
  where other CAD programs keep the entity drawn first in place. Options > Sketch > "Move only the newest geometry when
  a relation or dimension is applied" (off by default) does it their way.
- **Optional relation settings that match other CAD programs more closely are off by default** in Options > Sketch:
  - slot Horizontal on the centerline,
  - ellipse axis end Coincident,
  - fillet Equal chain,
  - Sketch Fillet keeps a corner point only where the corner has dimensions or relations.
- **3D sketch Quick Snaps** (Quadrant, Intersection, Tangent, Perpendicular, Parallel, Angle, Length, snapping to the
  model and onto splines) are off by default. Switch them on in Options > Sketch > Relations/Snaps.

## SOLIDWORKS part files (.SLDPRT)

### Opening
- **SOLIDWORKS 2015 to 2025:** the part opens as a solid. Parts with no solid of their own (for example motion-helper belts) bring in only their planes and sketches. 2026 files were not tested.
- **Feature tree:** FreeCAD rebuilds the tree from the file and checks the result against the solid stored in the
  file. If they don't match, you get the solid only, with a message.
  - In our test set of 113 public parts:
    - 88 open with an editable feature tree that matches the stored shape.
    - 11 more open with the tree, but slightly off (all within 0.5% of the stored shape, one with a pattern missing).
    - 11 open with the exact shape, but as a plain solid with no editable tree.
    - 3 motion-helper parts (two belts and a chain path) bring in only their planes and sketches.

    Big parts have a time limit for the rebuild, so results can vary a little between runs.
  - Some parts with many chamfers and fillets can take several minutes to open (one test part takes about 6 minutes).
    FreeCAD may look busy during this time; let it finish. This is planned to be faster in 0.5.1.
  - When the rebuilt tree doesn't match the stored solid, FreeCAD warns you and uses the solid stored in the file.
- **Older than SOLIDWORKS 2015:** not supported. You get a message saying so.
- **Configurations:** the part opens in its active configuration. Check the size of a part with several
  configurations before you rely on it.
- **Not shown:** custom properties, equations and the material are kept in the file but not shown in FreeCAD.
- **Some features may be missing from the tree** even when the part opens with a tree. The Report view (View > Panels > Report view) lists them.
  Check the tree before you edit.

### Why a part opens as a plain solid
The most common reasons in our tests:
- **Gear teeth and other patterns** that don't rebuild exactly.
- **Sketches copied from model edges** (Convert Entities): the file doesn't store their curves.
- **Long chains of extrudes.**
- **Loft, Boundary and some Sweep features** are not always rebuilt the same way between the profiles.
- **Some fillets and chamfers** fail in FreeCAD's fillet code, pick the wrong edges or run out of time: many edges
  at once, awkward corners, curved faces, or two large rounds meeting on a thin wall. If fillets look wrong after
  opening, turn off the advanced setting FilletEaseNoSliver (Tools > Edit parameters, then BaseApp > Preferences >
  Mod > FreeWorks > SolidWorksFiles) and open the part again.
- **Drafted extrudes and "up to surface" extrudes** can land slightly off.
- **Bodies imported into SOLIDWORKS** (from STEP or IGES) have no history there either, so they open as a solid.
- **Move/Copy Body and Combine** in multi-body parts are only partly supported.
- **Hole Wizard holes** are rebuilt from the hole's shape, not its saved settings, so rare hole types may differ.
  If a part's holes look wrong after opening, turn off the advanced setting HoleSkipProfilePoints (Tools > Edit
  parameters, then BaseApp > Preferences > Mod > FreeWorks > SolidWorksFiles) and open the part again.
- **A mirrored part** needs its source part in the same folder.
- **Sketches with no stored position** in the file can't be placed exactly, so the rebuild comes out too far off.
- **Very long feature trees and very detailed parts, such as large gears,** can run out of rebuild time (about 4
  minutes per part), because each rebuild step is checked against the original. They then open as a plain solid
  with the exact shape, and the message on opening says how far (in %) the rebuilt shape was from the file's.
  Parts with many patterns or fillets are the most likely to hit the limit.

### Saving back as SOLIDWORKS (without SOLIDWORKS installed)
FreeCAD checks each part file it saves against the part it shows. If it can't write your edit safely, Save As refuses,
tells you why, and leaves the original file untouched.
- **Unchanged part:** written back byte for byte.
- **Saves back, one change per save:**
  - the depth of the first extrude (the base block of the part),
  - the depth of a later blind Extruded Boss or Cut,
  - the angle of a Revolve that went a full turn,
  - the radius of a Fillet or the size of a Chamfer,
  - sizes in the tested part types (listed on the SOLIDWORKS file support page, SOLIDWORKS-FILE-SUPPORT-0.5.0.md),
  - some sketch dimensions (see below).
- **Switched off by default (still in testing), outside the tested part types:**
  - shell thickness, draft angle, Hole Wizard hole size and chamfer angle,
  - pattern spacing and count, circular pattern,
  - reference plane offset,
  - a rectangle's width or height, or a circle's diameter, in the sketch under one Boss or Cut.

  They can be switched on as advanced settings (Tools > Edit parameters, then BaseApp > Preferences > Mod > FreeWorks >
  SolidWorksFiles).
- **Some edits are checked in FreeCAD only, not yet in SOLIDWORKS.** The SOLIDWORKS file support page (SOLIDWORKS-FILE-SUPPORT-0.5.0.md) marks each one.
- **Not saved back (refused with a message):**
  - adding, deleting, reordering, suppressing or renaming features,
  - new sketches, or new sketch geometry or relations in an existing sketch,
  - changing an end condition, mid-plane and two-direction extrudes, extrude draft,
  - more than one change in one save (save after each change instead),
  - value edits (depths, angles, fillet and chamfer sizes) on parts with more than one configuration; the message says
    why. Configured tube and profile parts are the exception: their edits are saved per configuration. Saving other
    configured parts comes in 0.5.1,
  - lofts, sweeps, splines and surfaces, and features built on them (outside the tested part types),
  - sketch dimensions to arcs or points (slot lengths, rounded rectangles), except in the circle-and-arc sketch parts,
    and sketches used by two or more features.

  Save as a FreeCAD file (.FCStd) to keep your editable FreeCAD history. STEP keeps only the shape, not the editable
  feature history.
- **File version:** FreeCAD writes SOLIDWORKS 2024 files, or keeps the file's own version where that version is
  supported. Saving as 2023 or 2022 is experimental and only offered for a few kinds of part. 2025 files can be
  saved back only after a Revolve angle change. 2026 files were not tested.
  **Older SOLIDWORKS versions can't open newer files:** a file FreeCAD saves as SOLIDWORKS 2024 won't open in
  SOLIDWORKS 2023 or older. Keep the original if you need it in an older version.

### Sketch dimensions in SOLIDWORKS parts
- **Adding, changing or removing dimensions works only for a few simple sketch shapes:**
  - a 3-line open profile (horizontal, vertical, aligned, angle and point-to-point distances, up to 3 dimensions),
  - a circle with or without an arc next to it (diameter and radius).

  Any other sketch is refused on save.
- **A dimension that was deleted in SOLIDWORKS:** FreeCAD can add back only the same kind, and only while the lines
  are where they were in the file.
- **These can't be written back into a SOLIDWORKS sketch yet:**
  - driven (reference) dimensions,
  - renamed dimensions or sketches,
  - new, deleted or construction geometry.
- **The arc radius can't be changed** while the circle's diameter is deleted or re-added.

## SOLIDWORKS assembly files (.SLDASM)
These limits apply when SOLIDWORKS is not installed.

### Opening
- **Comes in:**
  - parts with their positions, fixed or floating,
  - subassemblies,
  - hidden and suppressed parts,
  - the depth of a Cut-Extrude made in the assembly.
- **Mates rebuilt as FreeCAD joints:**
  - Coincident, Concentric, Parallel, Perpendicular, Tangent, Distance, Limit Distance, Angle, Lock and Width,
  - Gear, with the ratio stored in the file,
  - Hinge, as a turning joint,
  - Path, made on the path curve stored in the file.

  In the SOLIDWORKS sample assemblies we test, about 171 of 199 mates come in.
- **Not rebuilt:**
  - mates FreeCAD has no match for, such as Screw, Rack and Pinion, Slot and Cam. They stay untouched in the file,
    and the message shown when the file opens lists them.
  - component patterns,
  - assembly-level hole series and fillets.
- **Configurations:** only the active configuration opens.
- **Parts inside an assembly** show their feature tree only if the rebuilt tree is within 0.5% of the stored shape.
  A part whose tree misses some fillets or chamfers comes in as its exact stored solid instead, so that every face a
  mate names is there. Parts you open on their own are not affected.

### Saving back as SOLIDWORKS
Saving is always Save As a copy. Parts you didn't change are copied next to it unchanged. Edited sub-assemblies
are written next to it too (checked in FreeCAD only).
- **Saved:**
  - moving or turning parts,
  - changed mate values (distance, angle),
  - flipped mate alignment,
  - gear ratio,
  - assembly cut depth.
- **Not saved in RC1 (planned for 0.5.1):**
  - adding or deleting a part,
  - adding a new mate or deleting a mate,
  - renaming a part,
  - changing hide or suppress state,
  - switching configurations,
  - suppressing a mate, changing a mate's type, motion limits, offsets or second distance, or Lock rotation on a
    concentric mate,
  - scaling a part or making it into an array.

  The save stops, says what changed, and writes nothing.
- **Keep the part files with the assembly.** Saving back as SOLIDWORKS needs all the part files in the same folder
  when you open the assembly. If they are missing, Save As refuses.
- **Assemblies with mates FreeCAD can only approximate** (for example Path mates) can't be saved back as SOLIDWORKS
  assemblies, even if you changed nothing. Save them as FreeCAD files instead. The save is refused and nothing is
  lost.
- **Mates that no longer hold:** if a mate no longer holds after your change, or a fixed part would move, the save is
  refused. That way the file still opens the same in SOLIDWORKS.

## SOLIDWORKS drawing files (.SLDDRW)
- **Moving a view does not move the views projected from it,** as SOLIDWORKS does. The saved drawing opens normally in
  SOLIDWORKS, but those views are no longer lined up with their parent. Move each projected view by the same amount
  before saving to keep them aligned. The automatic fix is planned for 0.5.1.
- **Tested on small test drawings only** (one part and one small assembly), saved by SOLIDWORKS 2024. No real-world
  customer drawings and no other SOLIDWORKS versions were tested. Expect gaps on complex drawings.

### Opening
- **Opens:**
  - sheets,
  - model, projected, detail, section and alternate position views,
  - dimensions, notes, center marks and lines,
  - symbols, balloons, bill of materials and revision tables.

  Anything that can't be shown is listed in the message shown when the file opens.
- **Views are redrawn by FreeCAD**, not copied from SOLIDWORKS. Hidden lines, tangent edges, hatching and fonts follow
  FreeCAD's look, so they can look a little different.
- **A dimension FreeCAD can't attach to an edge** is shown as text in the same place.
- **Dimensions with a tolerance** (for example +0.2/-0.1, or limit values) are not shown when the drawing opens. They
  stay in the file and are kept when you save, as they were. Editing a tolerance value is refused on save.
- **Keep the part or assembly files with the drawing**, next to it or at the path the drawing names. The views need them.
- **Some section views may not open yet:** offset, aligned and half sections, and section views of assemblies.
- **GD&T frames with added text** (for example THRU) may show that text as an extra datum reference.
  Broken-out views that cut through more than one part are not supported.
- **Only drawings saved by SOLIDWORKS 2015 or newer** open.
- **Two notes with the same text** can be mixed up. Give them different text before you move, edit or delete one.

### Saving back as SOLIDWORKS
- **Saved:**
  - moving and rescaling views, including views of assembly drawings (rescaling a view that has symbols or balloons
    is not saved yet),
  - moving a view moves its surface finish symbols, datum tags, geometric tolerance frames and balloons with it,
  - changing a note's color on its own, and deleting a note's leader,
  - moving notes and dimension text,
  - editing, adding and deleting notes,
  - editing dimension text,
  - deleting dimensions, hiding dimensions and showing hidden ones again,
  - adding a reference dimension on exactly the edges that another reference dimension of the same type in that
    view already measures,
  - adding some views: Top, Bottom, Left or Right views projected from the front view, Right and Isometric model
    views, and detail views (not on a drawing that has a broken-out view),
  - adding one straight section view on simple drawings (see below),
  - deleting, hiding and turning views (their notes, leaders and dimensions turn with them),
  - renaming views and changing detail or section letters,
  - deleting a whole center mark or a center line,
  - moving or deleting surface finish symbols, datum tags, geometric tolerance frames and balloons,
  - changing a one-character balloon to another single digit (for example 1 to 7),
  - editing symbol texts: surface finish symbols, datum tags (one or two capital letters) and geometric tolerance
    frames, including the secondary datum letter,
  - editing revision table text, adding or deleting a revision row, deleting a revision table,
  - editing bill of materials header and cell text,
  - editing the part itself (the part is saved next to the drawing).
- **Drawings that have a broken-out view can't be saved as SOLIDWORKS drawings yet,** even if you changed nothing.
  SOLIDWORKS doesn't open our saves of them. The save stops with a message and writes nothing, so save as a FreeCAD
  file instead. This covers note, view, detail and section edits on those drawings.
- **Refused (Save As stops and names each change):**
  - adding any other dimension,
  - adding a section view to most SOLIDWORKS drawings (it works only on some drawings, mainly ones whose title block matches the measured layout; others are refused with a message and the file is not changed). It saves only on simple drawings that are close to the
    template (a straight cut through the middle of the front view), and never on a drawing that has a broken-out
    view. On other drawings the save is refused with a
    message, so save as a FreeCAD file instead (the general fix is planned for 0.5.1),
  - adding a detail view to a drawing that has a broken-out view (save as a FreeCAD file instead),
  - adding auxiliary, crop, break, broken-out or alternate position views,
  - adding views in other directions, or views of an assembly or of a part the drawing doesn't use yet,
  - changing a view's display style, tangent lines or caption,
  - changing the sheet scale, adding, removing, renaming or reordering sheets,
  - moving or resizing a detail circle, moving a section line,
  - changing a note's font, size, bold or italic (or its color together with one of those),
  - any other balloon text change (letters, two or more characters, empty balloons), or dragging a balloon's arrow
    off its point (moving the balloon itself is saved),
  - moving a datum tag on a slanted edge, or deleting a symbol's leader on its own,
  - a datum label of more than two letters, or a symbol text of more than one line,
  - moving or adding center marks, adding center lines or sketch lines,
  - adding or changing section hatching,
  - two revision tables on one sheet, or more than one revision row added at once,
  - editing the bill of materials quantity (QTY.) header,
  - moving a view on a drawing with balloons or symbols, when other annotations of that view would have to move with
    it,
  - emptying the last revision row's REV. text, or filling an empty REV. text (including adding a revision row with an
    empty REV.),
  - editing a table title that is shown (for example a BOM title); save as a FreeCAD file instead,
  - about 70 view, note, dimension, balloon, symbol, table, leader and sheet property edits, such as dimension
    tolerances, a dimension's number of decimal places, note wrap width and title block texts.

## With SOLIDWORKS installed
If SOLIDWORKS is installed on the same computer, FreeCAD uses it automatically to read and write SOLIDWORKS files
with their feature tree. This route has the broadest coverage, but it was not re-tested
for 0.5.0. To stop FreeCAD from using SOLIDWORKS, turn off the advanced setting UseSolidWorks (Tools > Edit parameters, then BaseApp > Preferences > Mod > FreeWorks >
SolidWorksFiles).

## Interface
- **Translations** (Japanese, French, Spanish, Chinese Simplified and Traditional, German, Italian, Brazilian
  Portuguese) have not been reviewed by native speakers. The drawing Document Properties dialog is in English only.
  Menus and the ribbon are translated, but some Options pages, the design tree rows, the status bar and the Model
  tabs stay in English.
- **In rare cases a property panel opens with FreeCAD's plain layout, or a right-click menu doesn't appear.** Close
  the panel and open it again, or right-click again. In the four-view layout (Window > Viewport > Four View),
  keyboard shortcuts and box selection may not work in one of the panes.
- **With several documents open, Undo can show a "grouped transactions" question.** Choose No to undo only the
  current document. This is FreeCAD's own behavior, and some commands trigger it, such as Hide/Show and appearance
  changes.
- **Tangent Arc** was only checked with scripted mouse moves, not by hand.

## Known test failures
A few automated tests still fail in the sketch-file and drawing test suites. None of them is a known data-loss problem.

## How to report a problem with RC1
Please report problems on the project's GitHub Issues page: https://github.com/PlasticBuild/FreeWorks/issues
- **Keep the original file.** Don't overwrite it. Attach it to the report if you can share it, or tell us which
  SOLIDWORKS version saved it.
- **Say what you did,** step by step: opened, changed, then saved as which file type.
- **Copy the message exactly** as FreeCAD showed it. Include the Report view text too (View > Panels > Report view).
- **Name your versions:** the FreeCAD version (Help > About FreeCAD), the add-on version (0.5.0 RC1) and Windows,
  Linux or macOS.
- **If SOLIDWORKS complained** when it opened a file FreeCAD saved, include SOLIDWORKS's message too.
