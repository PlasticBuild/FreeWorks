# FreeWorks 0.5.2 release candidate 3

Local evaluation build for FreeCAD 26.3 on Windows. Keep original files and use a separate profile for testing.

## Sketching and dimensions

- Type a line length or circle diameter in the left panel. Include a unit to override the document unit. In an inch document, entering `63.43 mm` gives about 2.49724409 in. In a metric document, `1.375 in` gives 34.925 mm. The number of digits shown depends on display precision.
- When you switch document units while typing, the field identifies the original unit. Replacing the entire entry uses the new document unit.
- In continuous creation mode, pressing Enter commits a typed circle diameter without dismissing the panel. The green check completes the tool. Rectangle has paired step arrows. Smart Dimension, number entry, and editing existing dimensions have additional fixes.

## Modeling and appearance

- Improved edge and face selection, adjacent edge handling, and recovery from unsuccessful fillet or chamfer previews. Complex geometry can still exceed the modeling kernel's limits.
- Updated sketch-to-feature transitions, Cut and Extrude preview handling, Hole Wizard controls, tree selection, status bar layout, and shading.
- Model edges follow the screen scale when FreeCAD creates its main window late. The recent document list skips macros while retaining the underlying file history.
- Fresh profiles use **Recolored FreeCAD**. Select **Icons V2 — classic** under the icon color setting in Options to use the previous drawings. Existing explicit pack choices are respected.
- Reduced repeated work during sketch dimension edits and manual rebuilds. Results vary with the model. Automatic rebuild remains available.

## Drawings and file support

- Corrected startup registration for optional bill of materials equations and symbol editing. Revision lettering now updates while typing.
- Pin and plate components in the same linked subassembly keep separate bill of materials rows. Repeated copies keep their quantities. Drawing refreshes queued before a document closes now check its identity before updating.
- Part import now compares the absolute volume difference with the allowed rebuild error. If the rebuilt model exceeds that limit, FreeWorks can open the stored body instead. This preserves the stored geometry at the cost of feature editing. Matching volume alone cannot establish an accurate rebuild.
- Native .SLDPRT, .SLDASM and .SLDDRW support remains experimental. Imported features can be absent, drawing dimensions and tolerances can be missing or misplaced, and assemblies can have unresolved references. Check a copy in the target application. Keep an editable FCStd copy and retain the source and its referenced files.
- Export of newly added reference dimensions through the native drawing save commands is disabled in this build. Two diameter labels could overlap in a reopened drawing. Save local edits as FCStd. This restriction applies to native drawing export, not sketch dimensions.
- No claim of complete round-trip support or identical appearance on all systems. This candidate excludes separate experimental import and export work.
