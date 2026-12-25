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
- Changing a part of the assembly, also one inside a subassembly, or adding a plane, axis, sketch or solid to the assembly
  itself. The message names it. Save as a FreeCAD file to keep it.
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
FreeCAD writes only those changes that SOLIDWORKS has been seen to open. With any other change Save As writes nothing and
names the change. An unchanged drawing is saved as an exact copy of the original.

| Change made in FreeCAD | Saved when |
|---|---|
| Moving a view, with its notes, symbols and balloons | it is a model or projected view without dimensions |
| Changing a view's scale | nothing is made from the view and nothing is attached to it |
| Turning a view | it is an isometric model view |
| Hiding or showing a view | it is a model view close to the ones checked |
| Deleting a view | it is a model view with nothing attached to it |
| Adding a view | Right or Isometric model view; on third angle sheets also below or right of the front view; a detail view; one straight section through the middle of the front view on simple drawings |
| Adding, moving, editing or deleting a note | |
| Changing a note's color on its own, or deleting a note's leader | |
| Deleting, hiding or showing a dimension, or changing its text | |
| Deleting a whole center mark, a center line or a revision table | |
| Deleting a balloon, or changing it to another single digit | |
| Moving a surface finish symbol | |
| Editing the text of a surface finish symbol, a datum tag (one or two capital letters) or a geometric tolerance frame (the tolerance and the second datum) | |
| Changing text in a revision table under its headings, adding a revision row, changing a heading of the bill of materials | not the REV. letter of an existing row |

Many of these are saved only on drawings that hold nothing else than what was checked. On other drawings Save As says so.

### What is stopped
- Any change to a drawing with a broken-out view, or with objects FreeCAD can show but not write. Most real drawings hold
  such objects. Unchanged, they are saved as an exact copy.
- Changing a part the drawing shows. Undo the change, or save the drawing as a FreeCAD file.
- Moving a view that has dimensions, or a dimension's text.
- Renaming a view, or changing the letter of a section or detail.
- Moving, turning, hiding or deleting detail and section views, and deleting projected views.
- Deleting surface finish symbols, datum tags and tolerance frames, and moving datum tags, tolerance frames and balloons.
- Adding first angle projected views, auxiliary, crop, break or broken-out views, dimensions, center marks or lines.
- Changing the sheet, a view's display style or caption, a dimension's tolerance or decimals, a note's font or size.
- Two notes with the same text: give them different text before moving, editing or deleting one.

Saving as a FreeCAD file keeps all of these.

## Before you rely on it
- Keep your original SOLIDWORKS file until you have opened the saved one in SOLIDWORKS once.
- When a Save As is refused, saving as a FreeCAD file keeps your FreeCAD edits.
