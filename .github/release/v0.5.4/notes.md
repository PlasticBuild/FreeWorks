# FreeWorks 0.5.4

This release mainly fixes Fillets, Chamfers, mates and drawing dimensions that could quietly jump to the wrong edge,
and FreeWorks no longer resets settings you changed yourself. It also fixes crashes and quit problems, adds updates
from inside FreeCAD, makes sketching and feature pages behave more like SOLIDWORKS, and makes FreeCAD faster and
lighter over a long session.

Most new behaviour has its own setting under Tools > FreeCAD > Tools > Edit Parameters (BaseApp > Preferences >
Mod > FreeWorks or Mod > Sketcher). Turning a setting off gives you the 0.5.3 behaviour.

## Coming from 0.5.3 or older? Update once

Versions up to and including 0.5.3 can't update themselves, so update once with one of these.
- **Windows:** download `FreeWorks-Upgrader.exe` from this release and run it. Close FreeCAD, then click **Upgrade**.
  Windows may say "Windows protected your PC" because the program isn't signed: click **More info**, then
  **Run anyway**. Your old version is kept, and **Go Back...** puts it back.
- **Any system:** download `FreeWorks-Update.FCMacro`, open it in FreeCAD with **File > Open**, press the green
  **Run** button, click **Install Update**, then **Restart Now**.
- Or update by hand, as below.

Files you added yourself inside the FreeWorks folder stay in the backup folder; copy them back if you need them.
After that, FreeCAD offers new versions by itself (Help > Check for Updates).

### Updating by hand

**Where the add-on is:** in FreeCAD, open View > Panels > Python console, type `FreeCAD.getUserAppDataDir()` and press
Enter. The add-on is in `Mod/FreeWorks` inside the folder it prints. Usually:
- Windows: `%APPDATA%\FreeCAD\v26-3\Mod\FreeWorks`
- Linux (FreeCAD 1.1): `~/.local/share/FreeCAD/v1-1/Mod/FreeWorks` (coming from FreeCAD 1.0 without a `v1-1`
  folder yet: `~/.local/share/FreeCAD/Mod/FreeWorks`)

**What to keep:** your documents and FreeCAD's settings are not in that folder, so they stay. If you put your own files
into `Mod/FreeWorks` (macros, icons), copy them out first: the new version replaces the folder.

1. Close FreeCAD.
2. Download `FreeWorks-0.5.4.zip` and `FreeWorks-0.5.4.zip.sha256` from this page.
3. Check the download (in the folder you downloaded to): on Windows run `certutil -hashfile FreeWorks-0.5.4.zip SHA256`, on Linux
   `sha256sum -c FreeWorks-0.5.4.zip.sha256`. The checksum must match the one in the `.sha256` file.
4. Unzip it, then either:
   - Windows: in the unzipped `FreeWorks` folder, right-click `install-freeworks.ps1` and choose **Run with
     PowerShell** (or, in a PowerShell window in that folder:
     `powershell -ExecutionPolicy Bypass -File .\install-freeworks.ps1`). Double-clicking it only opens it in Notepad.
     It finds FreeCAD's Mod folder and moves your old copy to `<FreeCAD user data>/FreeWorks-backups/` first, or
   - by hand (Windows or Linux): move your old `Mod/FreeWorks` folder somewhere outside `Mod` (keep it until 0.5.4
     works for you), then move the unzipped `FreeWorks` folder into `Mod`.
5. Start FreeCAD. **Help > Check for Updates** is now in the Help menu and shows 0.5.4.

If you installed with the Addon Manager using git (the folder has a `.git` folder), use Tools > Add-Ins...,
click Addon Manager..., pick FreeWorks and click Update instead. To go back to 0.5.3, close FreeCAD and put your old folder back in place of the new one.

## Fixed: picks that jumped to the wrong edge

- **Deleting a hole** no longer moves a Fillet or Chamfer to another edge. If the edge it used is gone, the feature
  shows a missing reference and a warning in the Report view. Edit it and pick the edge again. This includes the
  multi-radius Fillet and the Offset Chamfer, and the "needs a new pick" mark is kept when you save.
- **Moving or swapping holes:** a Fillet or Chamfer stays on its own hole. Moving a hole a long way is no longer
  refused by mistake, and swapping two holes no longer moves the pick to the other hole.
- **Pattern copies:** when you change a pattern, Fillets, Chamfers, sketch picks, assembly mates and drawing
  dimensions on a copy no longer jump to another copy. They stay on their copy, or show a missing reference to fix
  (see Known limits for changes in the number of copies). This also covers bosses made from a sketch on a plate,
  separate solids, mirrored copies, and copies of a patterned body made with Shape Binder, Clone or Part Mirror.
  Edges that a later edit splits in two work the same way.
- **Other features** that used to re-pick quietly now tell you instead: features rebuilt after an error, features you
  reorder or suppress and bring back, assembly mates, drawing dimensions and decals.
- **Drawing diameter (Ø) dimensions** stay on their hole when the part changes size and the view is centred again,
  and when a hole is replaced by an equal one in the same edit.
- **Reopening a file** that has a missing reference shows the error straight away, instead of showing the feature as
  fine until the next rebuild.

## Fixed: settings you changed and pattern copies

- **FreeWorks no longer resets your own settings at start.** It sets its values the first time, and later only the ones you never changed. This covers:
  - keyboard shortcuts you set in FreeCAD's Tools > Customize > Keyboard, with a macro, or before you installed FreeWorks;
  - FreeCAD Preferences: undo steps, recent files, navigation cube, axis cross, corner coordinate system, task watcher, model tree spacing, eye icon and check boxes, units on sketch dimensions, and the sketch's on-view parameters. A setting you change back to FreeCAD's own value, such as turning the navigation cube on again, is kept too;
  - on FreeCAD 26.3, the view's lights and shading (ambient light colour, light intensities, colours and direction).
  A setting that an earlier version already reset needs setting once more after updating.
- Pattern copies:
  - **Picks on pattern copies follow their copy, as in SOLIDWORKS.** A Fillet, Chamfer, sketch on a face, datum, hole position, sketch edge, assembly mate or drawing dimension on a pattern copy keeps its copy number (in each direction of a 2-direction pattern). When you change the number of copies, it follows that copy to its new place. It shows as missing only when that copy no longer exists, and it never moves to another copy. Assemblies and drawings saved with this version also follow when the pattern changed while they were closed.
  - A mate on a copy that showed as lost comes back when the same copy returns.
  - A sketch edge taken from a pattern copy that is gone shows as missing, with a message to select it again, instead of quietly moving to another copy.
  - Part workbench Chamfer or Fillet, and Shape Binders, on a copy made by a pattern, a Draft array (any kind, fused or not), a Shape Binder, a Clone or a Part Mirror follow their copy when you change the number of copies, as in SOLIDWORKS. They show as missing (red, What's Wrong) only when that copy no longer exists; Undo or setting the count back brings them back.
  - A Fillet, Chamfer or Draft on several pattern copies keeps building on the copies that are still there when one copy is removed, as in SOLIDWORKS. The pick on the removed copy shows as missing and comes back with its copy.
  - A Shape Binder whose face goes away shows an error in What's Wrong instead of quietly copying the whole part.

## Fixed: damaged files

- A file that is missing some of its saved shape data now opens **read-only**, with a notice that names the missing
  parts. Before, it opened as if nothing was wrong, and saving could write the loss over the file.
- A good file that holds an attached file with `&` or an accented letter in its name no longer opens read-only as
  "damaged".

## Fixed: equations

- Deleting a dimension that an equation uses no longer makes the feature fail. The equation is set aside, the
  dimension keeps its last value and the part rebuilds. Undo, or adding the dimension back, brings
  the equation back.
- The Equations dialog opens again in a part that has a global variable.

## Fixed: closing assemblies

- **An open assembly's window closes again, and File > Exit works while an assembly is open.** Before, only a status
  bar message showed ("Finish or cancel the active edit, then close again."). It still waits while a PropertyManager is
  open, a part is being edited in the assembly, or Move with Triad is running.
- **Parts changed through the assembly are listed in the Save prompt** when the assembly closes, as in SOLIDWORKS'
  Save Modified Documents, and Save All saves them (parts first). Before, a part loaded only for the assembly closed
  with it and its changes were lost.
- A part that also has its own window stays open when the assembly closes. Closing a part's window while an open
  assembly still uses it asks nothing; the change is saved with the assembly.

## Fixed: drawings

- **Open Part** on a drawing view opens the part in its own window again. Before, it did nothing when the part
  was loaded only for the drawing, which is the usual case (this was already so in 0.5.3).

## Fixed: crashes

- FreeCAD could close by itself just after the Welcome window was closed, or at start-up. Both are fixed.
- FreeCAD could close by itself after File > New when it started on FreeCAD's own Start page. Fixed.
- Opening and closing some windows many times in a row (the Shortcut bar, Recent documents, Add-Ins, Check Sketch,
  Customize and others) could crash FreeCAD. Fixed.
- A normal quit now always clears the updater's start marker, so it is never counted as a failed start.
- Quitting FreeCAD while the add-on still had small delayed jobs waiting could crash it on the way out. Those jobs
  now stop as soon as you quit.
- Quitting FreeCAD could crash it on the way out in a few rarer ways (while windows, menus or add-on panels were
  closing, or while the Welcome window was still loading its news). These are fixed. If you cancel a quit (for
  example at a "save changes?" question), FreeCAD and the add-on carry on normally.
- On FreeCAD 26.3, FreeCAD could close by itself when a new part's first feature was closed right after it was
  made. Fixed. Undo or Cancel of a part's first Pad also no longer removes the part's Material entry.
- Fewer crashes when you close feature pages or quit FreeCAD. Closing or cancelling a feature (Pad, Extruded Cut, sheet-metal cut and others) now waits until FreeCAD is idle before tidying up.
- FreeCAD no longer crashes when it is ended while FreeWorks is loaded (for example by closing its terminal).
- Fewer rare crashes in the status bar and feature pages on FreeCAD 26.3: FreeWorks no longer reads Qt layout items that FreeCAD may have deleted.
- Removing an open drawing sheet from a macro or the Python console no longer crashes FreeCAD or asks to save halfway through.
- On FreeCAD 26.3, closing a document with a drawing, or deleting a drawing view, right after its model changed no longer crashes FreeCAD (a FreeCAD 26.3 bug: the drawing was still being worked out in the background).
- Long sessions use less memory: FreeWorks releases its links to menus and windows that FreeCAD has already deleted, and on FreeCAD 26.3 the task panels of closed documents are freed.
- A rare error message at start-up from the status-bar mouse-button label is gone.

## Fixed: PropertyManager

- On FreeCAD 26.3, Tab from the last box of a PropertyManager goes back to its first box again, and Shift+Tab from the
  first goes to the last. This had stopped working after you had opened a few panels.

## Fixed: units

- In metre units (MKS) and the other unit systems, numbers now show the document's unit and decimals everywhere:
  dimensions, the status bar, pointer and point coordinates, Smart Dimension previews and values, drag-handle and
  3D dimension labels, 3D sketch values, Entity Properties, sketch dimension values in the Equations box, and scan
  import.
- Rounding matches the dimensions everywhere. Very small values no longer show as exponents (such as 1e-05m), and a
  pointer near zero shows 0 instead of a tiny number.

## New: updates from inside FreeCAD

- A few seconds after FreeCAD starts, the add-on checks GitHub for a newer stable release in the background. FreeCAD
  never waits for it, and nothing is shown if you are offline.
- If there is a newer version, a box offers **Install Update** or **Later**. You can also tick *Don't remind me about
  this version*. **Nothing is installed unless you click Install Update.**
- The download is checked against the release's SHA-256 checksums and its version before anything changes. It is put
  in place the next time FreeCAD starts, which takes a second or two. **Restart Now** asks you to save changed
  documents first.
- **Help > Check for Updates** shows your version and the latest one, and lets you install, cancel a downloaded
  update, or **Go Back** to the version you had before.
- If FreeCAD fails to start twice in a row after an update, the previous version is put back automatically.
- Your documents, files and FreeCAD settings are not touched. Anything you added inside `Mod/FreeWorks` by hand is
  replaced by an update.
- If you installed with the Addon Manager using git, the box offers **Open Addon Manager** instead. The updater never
  overwrites a git copy.
- To turn the check off: untick it in Help > Check for Updates or in Options > General > Software updates, or set the
  environment variable `FREEWORKS_NO_UPDATE_CHECK=1`.

Full details: the updating guide on this release page (UPDATING-054.md).

## New: show FreeWorks in the Addon Manager (optional)

FreeCAD's Addon Manager doesn't list add-ons that were installed by copying a folder, so FreeWorks wasn't listed there.
If you want it listed (to update or uninstall it from there), go to **Tools > Add-Ins** and click
**Show in Addon Manager...**. It asks first, and Cancel is the default. It adds only one entry, and keeps any you
already have. **Remove from Addon Manager...** in the same place takes out exactly that entry and nothing else.
Nothing changes unless you choose it. This works when the add-on is installed in `<FreeCAD user data>/Mod/FreeWorks`.
Update in the Addon Manager installs the newest version from the main branch. Help > Check for Updates installs
released versions.

## Sketching

- With nothing selected, Sketch asks you to select a plane and shows the planes as blue outlines with their names.
- Prompts say "Select ..." instead of "Pick ...". Rectangle and Slot values stay grey until your first click, and the Edit Sketch title has no icon.
- A point you place on the sketch's X or Y axis shows the level or plumb sign, and the first line of a chain shows its angle (0° level, 90° plumb).
- A level or plumb line leaving a circle at its top, bottom or side shows the Tangent sign while you place it.
- New readouts: Centerpoint Arc shows its angle, 3 Point Corner Rectangle shows its width, and the Polygon preview is yellow with a radius line, length and angle.
- Clicking a sketch line, circle or point shows Construction Geometry on the pop-up bar and in Sketch Tools again, and Zoom to Selection zooms to what you picked instead of the whole sketch.
- Select Chain picks the whole closed chain again, and Select Midpoint picks the line's midpoint.
- Polygon with "Inscribed circle": the second click is now a corner of the polygon (before, the middle of a side). Polygons already drawn don't change.
- Slots and sketch fillets look cleaner: the relations they need for their own shape are kept but no longer drawn, and the Straight Slot preview shows its centreline.
- Four automatic relations are now on by default: slot centreline alignment, ellipse axis end on the curve, closing a line chain keeps the Line tool, and Sketch Fillet on a chain adds Equal radius.
- On FreeCAD 26.3, a sketch tool's page (Circle, Arc, Rectangle and others) is no longer replaced by FreeCAD's Sketch Edit panel.
- Snapping to a line's midpoint shows a dotted line and small squares while you place the point.
- 3 Point Corner Rectangle and 3 Point Center Rectangle add Parallel and two Perpendicular relations, so the rectangle keeps its shape.
- Deleting a sketch line that has a dimension, or is used outside the sketch, asks first again ("Confirm Delete").
- While you type a value in the Modify box, a **Units >** row appears under it. Pick a unit there to add it ("25mm"). A unit you type yourself turns the text olive with a green check, as in SOLIDWORKS.
- In PropertyManager length and angle boxes (Extrude Depth and others), emptying the box lists your recently used values, then **Functions >** and **File Properties >**. Typing digits narrows the list.
- Move, Copy, Rotate and Stretch Entities stay open after the green check, ready for the next one. Each result is its own Undo step.
- While a line snaps perpendicular to the line it leaves, the pointer shows only its length.
- Right-click > Quick Snaps lists SOLIDWORKS' nine snaps.
- Hovering the middle of a line before the first click shows it orange with the Midpoint tile, the Tangent Arc tool shows no extra sign by the pointer, and the pick bar on a sketch line has two rows, as in SOLIDWORKS.
- Polygon with its centre clicked on a circle's centre no longer adds a Coincident relation to that circle, as in SOLIDWORKS. A centre on the sketch origin still gets one.
- 3D sketch Line: the plane handle no longer follows the pointer before the first click, and after it the handle stays at the line's start.

## Parts and assemblies

- Select Loop and Select Partial Loop on an edge pick the whole loop again, Normal To on an edge turns to the face, and choosing an edge while hovering a face picks the edge, not the face.
- After a quick mate, a small bar next to the pointer offers Flip Mate Alignment, and Lock Rotation for a concentric mate. It goes away when you click elsewhere, undo the mate or switch documents.
- The Mates folder's right-click menu ends with Rename, Hide/Show and Collapse.
- Select Midpoint while the Mate page is open now adds the midpoint to Mate Selections (before, the edge dropped out).
- Drawings: closing the last sheet window closes the drawing, with the usual save question. It is refused while a TechDraw task is open.
- Drawings: changes to a part are no longer lost when a drawing that shows it closes: the Save prompt lists the part too.

## Drawings

- Drawing windows are named like SOLIDWORKS ("Draw1 - Sheet1 *"), and the Window menu has SOLIDWORKS' order.
- **Window > New Window** on a drawing sheet opens a second window of it, with its own zoom, view toolbar and sheet tabs.
- The sheet tab's right-click menu has SOLIDWORKS' rows and order, including **Edit Sheet Format**.
- Document Properties gain SOLIDWORKS' rows for the chamfer text format (1 X 1, 1 X 45°, 45° X 1, C1), the next datum label, a Punch table page, hiding dangling dimensions and the view break gap. The tools that use them follow these settings.
- **Insert > Annotations > Location Label** makes SOLIDWORKS' split-circle label under a section or detail view (sheet number above, zone below), with its own Document Properties page.
- Weld tables have SOLIDWORKS' "Set the quantity of 'Both Sides' weld bead as 1" option (off by default).
- Notes, balloons and leaders in opened SOLIDWORKS drawings use the drawing's font and size (Century Gothic 3.5 mm) and thin leaders, as in SOLIDWORKS.
- Opened SOLIDWORKS drawings follow the ISO standard as SOLIDWORKS draws it: dimension text above the line, diameters and radii on a straight leader, balloons with SOLIDWORKS' circle size, and thin table borders.
- Model View: Cosmetic Thread Display on the first page now sets the view's thread display (before, the first page's choice did nothing).
- Opened SOLIDWORKS drawings show their dimensions in the drawing's own units (inches: 4.72, ⌀0.39, R0.20, with tolerances like -0.00) on First angle sheets, as SOLIDWORKS shows them.

## Save As, Open and Export

- On Windows, Save As (Ctrl+Shift+S) and Open (Ctrl+O) use the Windows file box, with the SOLIDWORKS rows: Description, and Save as / Save as copy and continue / Save as copy and open.
- File types have short names, as in SOLIDWORKS (for example "STL (*.stl)" and "STEP AP214 (*.step;*.stp)").
- Picking an export type (STL, STEP, IFC...) hides the Save as rows and shows Options... and Output Coordinate System, as in SOLIDWORKS. IFC exports offer Units and BREP options.
- Export writes the whole part to STL without picking a body first. An assembly gives one STL file per component by default, as in SOLIDWORKS; "Save all components of an assembly in a single file" in Options writes one file.
- Saving an assembly as a part writes a copy: the window stays on the assembly.
- Print3D prints every visible solid, not only the active body, and also finds bodies that another document links to.
- A part with a solid made in the Part workbench next to its own empty Body now exports that solid, instead of saying there is no body to export.

## SOLIDWORKS files

Opening and saving SOLIDWORKS files (.SLDPRT, .SLDASM, .SLDDRW) is still a struggle: not every file comes across perfectly yet. It gets better with every release, and this one is no exception.

- Drawings (.SLDDRW): opening a SOLIDWORKS drawing in the FreeCAD window now places its dimensions as real dimensions tied to the view edges, and draws its center marks, the same as a headless open. Tolerances read from the file are kept, and center marks follow their circle when the part changed size since the drawing was saved. A drawing of an assembly with missing parts opens much faster. A dimension text change made right after the drawing opens (for example from a macro) is now kept when you save.
- Drawings (.SLDDRW): new save safety checks are on. A save that could damage the drawing is refused, with a message saying why, and nothing is written.
- Assemblies (.SLDASM): mates that FreeCAD refused because a Tangent would move a component are tried again, so they no longer come and go between opens. The Mates folder stays in the file's order.
- Assemblies saved with this version keep a little more about pattern copies in a hidden property, so mates on copies can find their way back. Older versions ignore it and open these files normally.
- Assemblies (.SLDASM): no Save As box pops up while an assembly opens, and the "not everything came across" warning no longer shows when every mate came across (details go to the Report view).
- Parts (.SLDPRT): on FreeCAD 26.3, more parts rebuild with their feature tree, because the features FreeWorks makes use the same small-gap setting as FreeCAD 1.1.
- Drawings (.SLDDRW): more drawings open cleanly, including dimensions with a tolerance or extra text, and geometric tolerance symbols. Deleting or hiding a dimension with a tolerance is refused for now, so the saved drawing stays correct.
- Drawings (.SLDDRW): limit dimensions (an upper and a lower value) show stacked, as in SOLIDWORKS. Editing them is refused for now, so the saved drawing stays correct.
- Opening several SOLIDWORKS files at once (several selected in File > Open, dropped on the window, or sent from a second FreeCAD) opens them one after another, each with its right name. A dropped .SLDDRW opens as with File > Open.
- Assemblies (.SLDASM): mates on the assembly's own Front, Top and Right planes come across.
- Parts (.SLDPRT): more parts open with their feature tree and the right shape, including sketches placed on their own planes, converted sketches, Up To bosses and bodies moved or copied part way down the tree.

## Faster

- Fillet and Chamfer open and pick edges much faster on big parts (on an 800-face plate: opening from about 9 s to under 3 s, each pick from about 9 s to about 1 s).
- **Sketch to Extrude or Cut:** the Extrude panel opens noticeably quicker.
- **Leaving a sketch or switching workbenches** is quicker. The add-on now uses one shared
  listener for mouse and keyboard events instead of several, and keeps the same order, so typed values, drags and
  Smart Dimension behave as before.
- **The PropertyManager** no longer redraws itself all the time while you work.
- **Quick rebuilds** no longer flash a "Rebuilding" message in the status bar. Slow ones still show it.
- **Thin Feature and Contours** sections are built the first time you open them. Thin settings are remembered if you
  turn Thin off and on again.
- **Start-up** does less repeated work, because some results are kept between sessions, and the add-on's many
  small delayed start-up jobs now share one timer.
- **Closing a sketch you didn't change** no longer rebuilds the whole part again.
- **Opening a part** is a little quicker: edge widths are no longer re-checked for every object at 100 % screen
  scale, and the damaged-file check reads less.
- **Less background work:** a menu check that ran every second now takes almost no time. Python's memory clean-up,
  which could cause a pause of a tenth of a second or more at any moment, now does its big pass while FreeCAD is
  idle.
- **Less memory over a long session:** old menus that FreeCAD rebuilds each time you open or close a sketch, and
  closed Extrude and Cut panels, are now freed. Each Extrude or Cut panel also no longer leaves a small helper behind
  that kept running for the rest of the session.

- FreeWorks uses almost no processor time while you are not working, close to stock FreeCAD.
- Extrude and Cut pages open sooner after Exit Sketch, close to stock FreeCAD speed.
- Closing a sketch is quicker, and FreeWorks' own work after Exit Sketch takes about half as long.
- Edge widths and clean-up are set faster when parts open.
- Fewer separate timers at start-up and in the menus and updater.
- Fillet and Chamfer previews are quicker, especially on big parts: work the preview doesn't need waits for OK, and repeated checks on the same pick are remembered. OK still builds the feature in full.
- **Opening SOLIDWORKS files** is faster: a part opens quicker the first time, an assembly reuses parts it has already read, and drawings place their views and dimensions with less waiting.

## Look and feel

- On FreeCAD 26.3, lighting follows the camera like in other CAD programs, in the Light and Dark themes. Coloured
  parts are no longer nearly black on their shaded side, and Extrude previews match the new light.
- On FreeCAD 26.3, the Cut-Extrude preview shows the material it removes as a see-through yellow volume, with the
  part behind it. The colours and see-through amount are settings (CutPreview* under Mod > FreeWorks).
- Parts saved with FreeCAD's default blue-grey get the new shading when you open them. The file is not marked as
  changed.
- To keep the old lights fixed to the model, set `LightsLockedToModel` to true under
  Tools > FreeCAD > Tools > Edit Parameters, then BaseApp > Preferences > Mod > FreeWorks.

- On FreeCAD 26.3, every cut previews as a see-through yellow volume of the material it removes: Hole, Revolved Cut, swept, lofted and helical cuts, and cut primitives. The part shows uncut under the preview.
- Boss and Revolve previews have yellow-green edges that stay visible on top of the part.
- In a pick list (Fillet, Chamfer, Shell...), the item you picked last is a blue row with white text.
- Shell: the face you pick to remove is cyan, and the thickness arrow shows only while Show preview is ticked.
- On FreeCAD 26.3, feature pages open with the less-used boxes folded (for example Bodies, Instances to Skip and Instances to Vary in the patterns), and a box you fold or open stays that way next time. Repeated pages no longer leave extra headers behind.
- The depth dimension of a box shown on a picked face now sits outside the part, and its text is never mirrored.
- Shaded standard-view icons (Front, Top, Isometric...). You can switch back to the old icons in Tools > Options.
- The status bar keeps its items in fixed places, so they no longer jump about when a document opens or the window is maximized. Items other add-ons put there are kept.
- The rollback bar's right-click menu also offers Document Properties, Hide/Show Tree Items, Collapse Items and Customize Menu.
- New Tools > Options rows: "Display navigation cube" and "Show task watcher".
- On FreeCAD 26.3, a feature or body picked as a whole (for example in the tree) is shaded light blue in a way that keeps the part's shape, with its edges and hidden edges drawn in light blue. Single faces and edges look as before.
- Hole Wizard, Positions tab: the page is titled "Hole Positions" and its instructions sit in the yellow message box, with the Existing 2D Sketch button inside the box, before the 3D Sketch button.
- On FreeCAD 26.3, the Reference Plane preview is light blue and see-through, slightly larger than the picked face, with the face filled blue and a dark-blue arrow.
- Measure shows a single result in a white two-part box ("Length: | 50.00mm") with a dark leader.
- Draft (Manual): the face to draft is light pink with a thin blue rim, and "Neutral Plane" and "Draft Face" sit in white label boxes on thin leaders that stay in place as you zoom or turn the view. With Show preview off there's no angle arrow on the face.
- Mass Properties: "Include hidden bodies/components" starts ticked (your own saved choice still wins), and "Show weld bead mass" is always listed.
- On FreeCAD 26.3, the Instant3D arrow is orange and turns teal under the pointer. A face clicked in the view shows a small X/Y triad at the click, with the depth arrow beside it. The Move/Copy Body triad is orange with X/Y/Z letters, and the Hole Wizard position preview is an olive see-through disc with a thin yellow rim.

## Known limits

- **Some pattern-copy picks still show as missing instead of following.** In an assembly last saved by stock FreeCAD or by FreeWorks 0.5.3 or older, a mate on a copy of a Linear pattern that uses (or once used) a second direction, or of a MultiTransform, shows as missing if the pattern changed while the assembly was closed. A drawing dimension on a pattern copy shows as missing if both the spacing and the size of the copies changed while the drawing was closed. Copies made from several originals in one pattern, or only by fusing copies together, keep the old rule. In all of these, nothing moves to another copy: select the face or edge again.
- **Overlapping fused Draft array copies:** when copies of a fused Draft array overlap so their top faces fuse into one face, a Shape Binder on one copy's face shows as missing. Select it again.
- **Fillet and Chamfer OK can take several seconds on bigger parts.** Opening the panel and picking edges are now quick, but the OK on a large part still rebuilds it (about 8 s on an 800-face plate in our FreeCAD 26.3 tests).
- **SOLIDWORKS drawings whose model file is missing:** dimensions and center marks of a view whose model file is not found beside the drawing are shown as text notes (the notes box lists them).
- **Esc during a new Extrude or Cut on small parts:** on parts up to about 400 faces, Esc can't stop the first two rebuilds of a new Extrude, Cut, Revolve or Groove while the quick-open setting is on. These rebuilds are short. To get Esc back, set QuickFeatureRebuild to false.
- **Assembly save checks are off by default:** the new save safety checks for .SLDASM assemblies are still off while they are tested on more files. You can turn them on with NativeReview053Assemblies. When on, components the checks can't place are left out at open, and a message names them.
- **Some SOLIDWORKS 2025 parts open without their feature tree:** a part saved in SOLIDWORKS 2025 with more than one configuration can open as a single solid without its features. The shape is correct, but the features can't be edited.
- **SOLIDWORKS drawings made to ANSI:** opened drawings are always shown in the ISO style (the drawing's own standard isn't read yet), so an ANSI drawing shows its dimension text above the line.
- **Inch drawings next to an mm document:** FreeCAD shows dimensions in the active document's units, so an opened inch drawing printed or exported while an mm part is the active window, or shown side by side with it, shows mm until you click into the drawing.
- Tested on FreeCAD 26.3 (Windows).macOS has not been tested.

Problems? Please report them at https://github.com/PlasticBuild/FreeWorks/issues.

