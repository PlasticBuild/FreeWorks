# FreeWorks 0.5.3 release candidate 2, revision 1093

This local candidate targets FreeCAD 26.3. Use a separate profile and disposable copies. Independent acceptance is pending. [How to disable FreeWorks](docs/INSTALL.md#disable-freeworks).

## Changes since RC2 revision 1089

- If a hole disappears and its edge number moves to a separate hole on the same face, supported Fillet and Chamfer features now ask you to select the edge again. They also retain the last valid picks when saving an older part after a failed rebuild. Review cuts after major changes. Overlapping holes or changes that leave the same number of holes may still need manual repair.

## Changes since RC2 revision 1085

- When a short panel takes longer to lay out after Enter, Line and Circle wait for the rows to settle before scrolling the converted measurement into view.

## Changes since RC2 revision 1076

- Smart Dimension checks that the dimension being edited still exists before applying a value. It also follows rapid placements more closely and skips distant arcs during hover selection.
- Chamfer and Fillet report missing picks instead of silently leaving gaps. If a selected inner edge becomes an outside edge with the same number after a hole disappears, remove the missing pick and select again. Check the result after major geometry edits, especially where similar holes remain.
- A fallback fillet now keeps the selected edge on touching solids and reuses edge lists on large selections. Overlapping preview requests no longer clear the active preview.

## Changes since RC2 revision 1067

- Save now checks if another file replaced an open model at the same path, even when its size and modification time stayed the same. If it changes again while you are deciding whether to overwrite it, Save stops so you can review the new file. This requires a file system that reports distinct file IDs.

## Changes since RC2 revision 1059

- After you enter a length and press Enter, Line Properties keeps the converted length visible. In short panels, the length, radius or diameter scrolls into view after entry.
- Save reminders stop when their window closes. A pending save or snooze no longer transfers a reminder to another document that reuses a name.

## Changes since RC2 revision 1055

- The unsaved document notification now uses the same Save and Save All checks as the File menu. It checks for read-only files, changes on disk and edits made during saving. A stale notification cannot save a replacement document or silently follow a renamed file.

## Changes since RC2 revision 1050

- Save now asks you to review the document if properties such as custom units, material or authorship change after writing. Save Selected also keeps unchecked documents open if their properties change during the prompt or another file's save.

## Changes since RC2 revision 1046

- Length and other numeric fields now reject incompatible compound units, such as adding an area to a length, before calculation. Typed unit exponents are limited to a single digit, with an optional sign. Correct the entry to continue. Ordinary millimetre and inch conversions are unchanged.

## Changes since RC2 revision 1042

- When you click an Instant3D sketch dimension, numbers without a suffix now follow the sketch document's units. Typing 1.5 in an inch document sets 38.1 mm. You can still enter an explicit length in another unit.
- Invalid handle entries stay selected for correction. Escape cancels the edit. Additional angle and configuration fields reject incompatible sums before native calculation.

## Changes since RC2 revision 1031

- Length fields reject sums and differences with incompatible units before sending them to FreeCAD. For example, adding kilograms to millimeters could close the test process. In Sketch Line and Circle you can correct the entry without creating an extra dimension. You can still enter millimeters in an inch document or combine inches and millimeters.

## Changes since RC2 revision 1029

- Before copying an unchanged .SLDPRT, FreeWorks checks that the source bytes still match the file opened originally. If the file changed or its fingerprint is missing, reopen the original or save as FCStd. This applies to whole-document and selected-object copies, including parts without solids.

## Changes since RC2 revision 1027

- Disabling the add-on now disconnects the drawing menu and context toolbar from window changes. Re-enabling it restores a single set of click handlers.

## Changes since RC2 revision 1023

- Close now pauses if an unchecked file changes while another document is being saved. Check the open file and save your latest changes before closing.

## Changes since RC2 revision 1020

- Creating a drawing's saved view images no longer interrupts Save As. When a real edit interrupts the first write, the drawing keeps its recovery information. Save to a fresh path and check the linked views.
- Toggling off the active sketch command immediately returns its panel to the model tree.

## Changes since RC2 revision 1018

- When an existing model changes while Save As is writing, FreeWorks keeps the edit pending and asks you to review it. The saved file can contain the earlier value. Check the open model and save again before closing.

## Changes since RC2 revision 1013

- Smart Dimension keeps the preview value on the same side as the pointer crosses the midpoint. Short dimensions keep the text outside crowded arrows. High-DPI scaling is applied once.
- Opening or cancelling the STL preview leaves an unchanged model clean. Edits during preview still trigger a save prompt on close.

## Changes since RC2 revision 1012

- Smart Dimension can now pick a line behind existing dimension text after you select a point.
- Switching between Line and Centerline mid-chain updates the active command and keeps the last endpoint.
- A delayed sketch panel checks that its tool is still active before opening. This prevents a Line panel from appearing after a switch to Smart Dimension.

## Changes since RC2 revision 1010

- If FreeCAD refuses the second write while saving a new drawing's links, FreeWorks keeps the drawing open for recovery. Keep the original files. Use File > Save As with a new name and check the drawing views after reopening.

## Changes since RC2 revision 1006

- When a new assembly or drawing changes while its file is being written, FreeWorks can stop the save before closing the document. Keep the original files. An incomplete drawing can lack references. Use File > Save As with a new name and check the views and component paths after reopening.

## Changes since RC2 revision 1000

- If an object changes while FreeCAD writes a model, Close with Save can pause for review. The file on disk may contain the earlier version. Check your latest changes in the open model and save again.
- This check covers ordinary existing saves and a new model’s first native save. Check linked files after reopening and keep your original files until the references are confirmed.

## Changes since RC2 revision 985

- Close All and Exit now pause for an unfinished feature. Finish or cancel it explicitly, then close again. This protects a pending feature when Cancel is unavailable and avoids cancelling a different task. An active assembly edit may also need to be exited first.
- Closing a sketch checks that the same model and sketch are still being edited after the save question. If a different editor appears, closing pauses for review.

## Changes since RC1 revision 914

- A mouse button beside document units opens FreeCAD’s navigation choices. It follows the active 3D view, distinguishes shared and per-view settings, and restores the status bar when switching the interface off and on. Recolored FreeCAD remains the default. Icons V2 classic stays optional.
- Smart Dimension waits for a second selection after you pick one point. Pick the origin explicitly to measure from it. Horizontal and Vertical Dimension keep their own shortcuts. The linear preview moves text away from the pointer, highlights geometry through a covering label and makes room for short dimensions at different zoom levels. The value may sit beyond an arrow on short spans.
- The active 2D sketch command uses the pressed button appearance. It should stay pressed while the tool is running, including during continuous drawing. Ending the tool releases it.
- The bug reporting instructions and field guide use the GitHub form order. Enter your FreeCAD version alone in the first field. The issue form is maintained on GitHub.
- Save, Save All and Close recheck the document, destination, changes made after early saves and unfinished reference repairs. Split exports, Save Bodies and assembly exports add checks for conflicting filenames, overwritten outputs and missing source components.
- Assembly Hole and Variable Pattern check that working documents remain private before reuse or cleanup. Other changes cover first-use hole sizing, shared geometry previews, empty sketch exit, Hole Wizard cancellation, recovery ownership and delayed interface callbacks.
- The PR #20 changes from RC1 remain included. The native format work remains experimental.

## Testing limits

Use saved copies of models and separate output folders. Review links and geometry after reopening. A declined or incomplete write can leave partial outputs. Avoid unrelated edits while a sketch pattern panel is open. The broader pattern transaction changes remain under review. The reported Linux idle crash has no confirmed cause. Repeated interface switching, startup, large sketch performance and recovery still need independent checks.

## Renaming a moved assembly and handling incomplete saves

When you rename an assembly in the same folder after moving it, FreeWorks keeps track of the original component locations. A later Save that writes the assembly but fails to update the links should warn you and keep the document open for review.

If Save As cannot finish including referenced components, keep the assembly open. Use Save As again and review the component locations. A regular Save does not repeat the choices from Include all referenced components. Check the saved assembly by reopening it and reviewing its links before relying on it. Keep earlier files until that review is complete.

## Moving assemblies and including components

When you use Save As to move an assembly to another folder, check that each link opens the intended part. With Include all referenced components off, the assembly should still point to the parts in their existing locations. With it on, FreeWorks prepares copies of the components before writing the assembly. An edit that arrives after the main write should keep the assembly open for review.

If the first save writes the assembly but cannot finish connecting the components, keep the assembly open. Correct the cause of the failure and try Save again. Check every referenced file before closing. A retry can create additional files with numbered names. Keep the earlier files until the assembly reopens with all parts present.

## Saving new drawings and assemblies

On the first save of an assembly, FreeWorks copies new components from its temporary folder before writing the parent. Existing external components should keep their original locations. FreeWorks also checks the relative paths when saving the same assembly again during the session.

If a save stops partway through, the destination can contain component copies or an incomplete assembly. Keep the originals and check the links before closing the model or saving again.

File > Save As now remembers which document was active when you chose the command. If the document or its path changes before the dialog opens, select the document and choose Save As again.

For a new assembly or drawing in a temporary working file, Save As now follows the same first-save steps as Save. When you save a copy, its description belongs to that copy. The original still needs its own permanent save.

A new drawing or assembly can use a temporary working file until you select its permanent name. If you cancel the first save, make a copy or export to another format, the original still needs an editable save. Close and Save All check for the working file even when no asterisk is visible.

Save and Insert now checks that the source has an editable file before adding a view or component. A drawing or assembly saved for the first time can depend on several other files. Keep the originals and confirm the links after reopening. An interrupted save may leave some new files in place.

Temporary copies and backups can remain after an interrupted save. Keep them until you have checked your work.

When Reload opens a linked part, FreeWorks tries to return to the assembly or other document you were using if it is still open.

## Reloading assembly components

If you change a linked part and recompute it, the component Reload command now checks for unsaved changes before closing it. Save the part to keep the changes. If the file is missing, unreadable, in an edit, or changes during the operation, stop and review the assembly links. The checks cannot guarantee a successful reopen.

Opening or editing a partially loaded component now requires the complete linked model to load. Keep an independent copy of the assembly and all its parts. The native FreeCAD Revert command and third-party macros are outside these changes.

## When the main file has already been saved

If saving referenced components fails after the main file was written, the message now identifies the saved file. Check its links and the other outputs before retrying. If a copy was written but could not be opened, the message identifies the copy so you can try opening it directly.

## Keeping document descriptions on canceled saves

Save As waits for your answers about referenced files before changing the document description. If the destination changes during these questions, check the folder and try again. If you and another operation both changed the description, review the newer text before saving.

When the main write fails, FreeWorks tries to restore the original description on the same open document. It leaves a newer edit alone. The document may still show an unsaved indicator. Check any changes before closing it. A later failure saving a referenced component can leave the main file already saved.

## Confirming the final filename

If Save As adds a file extension after you choose a name, FreeWorks checks whether the resulting file already exists. Choosing DXF instead of DWG when no converter is available also checks the DXF filename. You can decline the replacement and keep the existing file.

When choosing referenced components, FreeWorks checks the main destination again after the replacement questions. If the file has changed, review the destination and reopen Save As.

For multi-sheet and multi-view exports, use a fresh folder. Additional sheet or view files and later changes while an export panel is open are outside this check.

## Editable copies

- Read-only access set for the current session should no longer travel with an editable FCStd made using Save As. Restrictions already present on individual properties stay in place.
- Save as copy checks whether the target is locked and whether the source is fully loaded. Copies of referenced components use the same checks. A reference left at its original location stays linked there.
- Pack and Go omits temporary property restrictions when it writes an open model. Saving several files can still leave a partial set if one write fails. Check each linked part after reopening.

These changes apply when creating new copies. They do not repair files that were saved earlier. Keep the original and independent backups until you have confirmed that the copy's dimensions can be edited and its references are correct.

## Saving and closing

- Choosing Save for a read-only document now stops closing after the warning. Use Save As to keep the edits in a writable FCStd file.
- If a new part still has no editable file after a canceled or failed save, a copy or an export, FreeWorks keeps it open. Save it as an FCStd file before closing.
- Save and export no longer schedule delayed resets that could hide newer edits. An extra save prompt can occur after an export or a linked assembly update.
- Close All asks separately about documents that became modified while leaving an edit. Cancel keeps the documents open.
- Save As checks the destination before writing an editable model. It rejects a protected original, an alias of that file, another open document and a conflicting file lock. Use a fresh filename in a writable folder.
- Switching off session read-only mode should preserve property restrictions that already existed. Protection applied to an incomplete or newer file requires a separate editable copy.
- Saving a partially loaded model is restricted. Preserve any edits and open a fully loaded copy before saving.

## Other changes requiring evaluation

This package also changes recovery snapshots, backup retention, reference loading, Pack and Go, file locks, Reload and collaboration commands. Older recovery copies can remain on disk. Test with disposable data and a dedicated recovery folder. Confirm assembly links and saved geometry after reopening. A warning or an extra save prompt after export may require attention. Drawings and assemblies using temporary holding files still need separate first-save checks.

## Document safety

- Calculating assembly Hole Wizard dimensions could remove objects from a document named `SWAsmHoleScratch`. FreeWorks now keeps a reference to the temporary document it created and uses it only while that specific document is open.
- Variable Pattern could add geometry to, or close, another document named `FreeWorksVariablePattern`. It now creates and closes only its own temporary document, even if an existing document has the expected name.
- Both tools match temporary units to the active document before creating geometry. Chamfer and Fillet also preserve the units on first preview. This prevents a plain value such as `0.125` in an inch document from being treated as millimeters in those paths.
- Sketch Pattern and Delete Face now align temporary document units before adding geometry.
- Forming tools leave existing parts in their original location and skip an unusable library part instead of rebuilding over it.
- A custom Auto-recover folder now uses a private directory for each snapshot. Previously, a folder matching the document name could be claimed and removed on close. Dismissing an entry from a custom recovery folder after a crash leaves the recovered files on disk. Keep independent backups.

## Modeling, assemblies and speed

- Repeated assembly hole dimension requests reuse results for the same hole specification. Different sizes, end conditions and countersink choices retain their own results.
- Selection through a solid uses fewer repeated geometry queries. Hover and selection handling better distinguish the picked feature and its owner.
- Mate corrections cover placement inside parent containers, Profile Center after geometry changes, and distinguishing slots from neighboring bores. Assembly command icons and menu registration have also changed.
- Sketch input and Quick Snaps handle more cancel, continuation and reopen cases. Additional changes address delayed callbacks when documents and studies close, feature tree filtering and the width of unit labels.

## First startup and drawings

- The support message waits for Welcome and other dialogs to close. It opens without blocking the main window and defaults to Close. The note still waits while you edit a part or type in a field.
- The Welcome window grows to at most 860 logical pixels or 85% of the available screen height. Its Home page scrolls to show additional settings.
- New profiles start with matching built-in light or dark theme tokens. An existing theme selection is preserved. Startup diagnostics have been reduced.
- This build keeps the existing deferred drawing extensions for revision symbols, hole and slot tables, child components and equation columns. Their optional settings remain unchanged.

## Interface

- Recolored FreeCAD remains the default for fresh profiles. Icons V2 — classic remains available in Options.
- Tools > Add-Ins shows the active interface and offers a switch to stock FreeCAD on restart. FreeCAD’s own Addon Manager remains a separate window. Manually installed packages may be absent from its catalog.
- Unit suggestions can be hidden while still allowing explicit units. Toolbar customization includes additional icon sizes and docking choices.

## Limitations

- The reported Lubuntu idle crash remains under investigation. No Linux stability claim is made.
- The startup, forming-tool, custom recovery and unit-preservation changes require independent acceptance in this revision. Use a dedicated empty recovery folder for evaluation.
- Exact silhouette clicks can still select a face at some display scales. Some assembly and sketch workflows need more desktop testing.
- Native file compatibility remains experimental, with the same safeguards as 0.5.2. Some parts may open as stored solids, assemblies may have unresolved references and drawings may lose information. Added reference dimensions remain blocked on native drawing export. Keep FCStd copies for editable work.
