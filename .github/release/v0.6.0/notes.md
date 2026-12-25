# FreeWorks 0.6.0

**Merry Christmas!** 🎄 Thank you for trying FreeWorks.

FreeWorks 0.6.0 is for FreeCAD 26.3. FreeCAD 27.1 is not out yet, and FreeWorks was only tried briefly with its weekly builds.

Work on copies of your files, and keep the originals.

## The most important changes
- **Editing an early feature** keeps the fillets, chamfers, sketches, holes and mates that were picked on it, or says which pick is missing. In 0.5.4 they broke, or went to another edge without a message.
- **Assemblies:** mates stay on their face, parts can be edited in place with nearly all features, and holes and cuts go through parts inside subassemblies.
- **Drawings:** dimensions stay on their own line when the part changes, a drawing opens with its whole sheet in sight, and PDF, DXF and DWG are complete.
- **Sketches** look and snap as in SOLIDWORKS, with automatic relations, and patterns and mirrors follow their original.
- **SOLIDWORKS files:** many more parts open with features you can edit, and drawings and assemblies open more completely. This is still not finished: see the known limits.
- **Wrong results without a message** were looked for in every tool. The ones that are left stand under Known limits, marked "Look out for these".
- **Files from 0.5.4** open as they are. Read "Parts from 0.5.4 that change" before you rebuild them.

## Updating

From 0.5.4: FreeCAD offers the new version by itself, or use **Help > Check for Updates**. From 0.5.3 or older, update once: see **UPDATING-060.md** below.

The complete list of changes is in **RELEASE-NOTES-0.6.0-full.md** below.

## Parts from 0.5.4 that change
- Nothing changes until a part is rebuilt or edited. Keep a copy of the part before you do.
- A mirrored structural member that had lost its member in 0.5.4 (error mark in the tree) follows it again, when its shape still fits. A patterned member that vanished in 0.5.4 now shows an error mark: delete it and pattern the member again.
- A boss, cut, pattern or mirror that came out empty or broken beside a fillet's rim gets its right shape at its next rebuild.
- A constant fillet beside a pocket, slot or boss that 0.5.4 made far too small gets its right shape at the next rebuild. A later feature picked on the old round may ask to be picked again.
- Thin bosses and cuts that stopped working after OK build again. The part gets its missing material or its cut back.
- Thin features, picked contours, From settings and cap ends in a moved or turned body land on their sketch. In 0.5.4 a cut could miss the part.
- Flip side to cut works again where the cut had failed, and the features after it follow.
- A large fillet at an inner corner fills the corner. In 0.5.4 it could be cut out of the wall.
- A Full Round fillet that follows such a filled inner corner gets the filled corner too, by itself.
- A chamfer, or an asymmetric, conic or curvature continuous fillet, on an edge that ends at a slanted wall now ends flush with that wall. 0.5.4 ended it square and left small extra faces, for example on one edge of a hexagonal or octagonal hole. An older part changes slightly at its next rebuild: 0.33 mm3 for a 1 mm chamfer on an octagonal hole.
- New shells get sharp corners where walls turn away from each other. Saved shells keep theirs.
- Other features that change are named with their lines above: patterns, holes, lofts, surface tools and Combine.
- A Curve Driven Pattern along a whole helix of about 8 turns or more spreads over the whole helix at the next rebuild. In 0.5.4 its copies were squeezed into the first part.
- An Extend Surface on a round or curved edge keeps its 0.5.4 shape until you open its page and click OK. Then it grows as it should.
- Older parts in which a pattern or Mirror copied only part of another pattern, or left a fillet off its copies, keep their shape and are marked yellow. Edit it and pick that pattern again to copy all of it.
- After an edit of an early feature, a fillet, chamfer, sketch or hole that 0.5.4 had moved to another edge or face without a message now either goes back to its own or asks for it. The part gets the right shape again, so its volume can change.
- Parts with Delete Face (with fill), Trim, Knit or Thicken: the first change that moves a picked edge asks for that edge once more. After that its name is right.
- A sheet metal part's DXF and flat pattern can come out with another length or with walls and holes that were missing. Check a DXF that you have already sent to be cut.
- In a part begun on the Front or Right Plane, Merge result, Hole Wizard on two faces, Library Feature, Cross Break and a few more steps turned the part onto the Top Plane in 0.5.4. New steps don't. A step that was saved turned stays as it was saved, and the Report view names it. To put it right, delete the step and insert it again.
- An Extruded Boss or Cut that ended wrong on a bore, cone or sphere gets its right shape, or a red mark, at its next rebuild.
- A Swept Boss, Cut or Surface with Specify Direction Vector gets its right shape at the next rebuild where the path starts, ends or continues along that direction. In 0.5.4 its corners stayed open there by up to 20 mm, without a message. A fillet at the far end of such a sweep can ask for its edge again. Where the shape cannot be made, the page now says so, and an older sweep keeps its shape until you edit it.
- A fillet with Overflow on Keep edge, on a plate that ends nearer than the radius, fills the inside corner with a true arc. 0.5.4 cut into the part there.
- A fillet or chamfer over the start line of a round boss that was saved with a wrong shape gets the right one at its next rebuild, or a red mark.
- A mate on a ball or a cone that was in error in an older assembly can be solved now. Its part then moves into place when the assembly opens.
- A twisted or guided sweep, and a sweep of several loops, keep the shape they were saved with until you change them. Then they get the right one. The same goes for a Move Face beside slanted faces: it changes when you edit it on its page.
- A fillet wider than a face, on a long edge picked together with the edge at its end, had a step at that end. It is now one continuous round, so the part's volume changes at the next rebuild.
- A fillet on an outside edge with a radius larger than the face beside it, with Overflow type Default or Keep edge, keeps its radius and ends on the face's far edge, as in SOLIDWORKS. For the old shape of Default choose Keep surface.
- A saved pattern that lists a cut with the Normal cut option gets that option on its copies at the next rebuild.

## Going back to 0.5.4, or to FreeCAD without the add-on
- Files saved in 0.6.0 open in 0.5.4 and in FreeCAD without the add-on with the same shapes. Keep a copy before you edit them there.
- 0.5.4 does not know options that are new in 0.6.0. The next rebuild there leaves them out without a message, and the shape can change: a Face Face chamfer set by Chord Width gets another size.
- In 0.5.4, mirrored or patterned structural members that a later cut or chamfer changed no longer follow the frame, without a message.
- Without the add-on, its features keep their last shape and do not follow edits. Solids that the add-on hides, such as the uncut structural members, show too.

## Known limits

In each part, the limits that can give a wrong result without a message, or close FreeCAD, come first.

### Features

**Look out for these: wrong without a message, or FreeCAD closes**

- A thin Loft without a connector between two open profiles with different outlines can cross itself and come out almost empty, without a message. Look at the result, and check its volume.
- Swept Surface: when the twist follows an equation or a linked value, changing Twist control from Degrees to Radians or Turns keeps the number and not the twist. Correct the equation as well.
- An edge of another body as Direction of extrusion or Axis of Revolution can be read without that body's own position, so the direction is wrong. Draw a line in a sketch of the same body and pick that.
- When a boss changes its direction (one side, two sides, symmetric) while an edit has taken an edge away for a time, a sketch tied to that edge can come back on the opposite end. Check such sketches after the change.
- Edit Feature of a Linear or Circular Pattern that was made with FreeCAD's own tool can send all copies to the other side when its direction is a flat face or an edge. Look at the preview arrow and reverse the direction if needed.
- A thin Loft between open profiles with a connector comes out a little too large, about 0.7 % in the test: its ends can stand past the sketch planes. Check the volume, or leave the connector out.
- When a click on a reference plane does nothing, pick the plane in the tree or click its other half. This happens on the Sketch page and in From and Up To of Base Flange.
- Don't pick a plane that sits on the boss you are editing as its own start or end; use Undo if you did.
- Two tapered pipe taps in one feature that overlap can, rarely, leave a damaged solid without a red mark. Keep them apart.
- On most Edit Feature pages (holes, threads, patterns, sheet metal, weldments, surfaces and others) and on the Mate page, a new number typed for a size that follows an equation or a linked value is gone after OK, without a message; the equation sets the old number again. Change the equation or the global variable instead, or remove the equation first. On Extrude, Cut and Revolve the depth and angle fields don't take the number at all.
- A reference plane or axis made from an origin plane or axis of another body that stands elsewhere can lie in the wrong place. Pick a face or an edge of that body instead.
- Offset Surface of several faces that meet at a slanted or twisted corner can leave that corner open, without a message. Check the corner, or offset the faces one at a time.
- Sketches tied to a part's outside edge: the edge can still end up on the wrong side if a cut or boss is moved by exactly its own size and then back by the dimension, or if the file is closed while a cut's side lies exactly on the plate's side.
- A thin loft that starts at the rim of a hole, and Radiate Surface round a hole, can go to the wrong side, so the size is wrong. Check it after making it.
- A Shell from an older file that FreeCAD can't make stays solid. Only the Report view says so.
- A Shell with a fillet that runs smoothly into the open face can, rarely, come out closed without a message. Look at the result.
- Shell refuses a wall thinner than the fillets when all edges around the open face are rounded. Make the Shell first and the fillets after it, or a wall at least as thick as the fillets.
- A Thread as long as its through hole appears after a full rebuild (Ctrl+Q). Opening an older file or a plain rebuild still shows the saved shape without it.
- A boss or cut whose round wall almost touches a round wall of the part along a line can come out slightly wrong without a message (seen on one opened SOLIDWORKS part). Compare the volume, or move one wall a little.
- Equations from an older version that read a part's volume, area, mass, center of mass or moments of inertia keep their old numbers until you open the Equations box and press OK. Those can be off where an outline or a face is a spline through many points.

**Other limits**

- In From of Extrude and Cut, a plane that is clicked in the tree is ignored. Show the plane and click it in the view.
- With Show Feature Dimensions on, the dimensions of a hidden body stay in the view. Turn Show Feature Dimensions off, or show the body.
- In a sketch, a long slot that is held near its center swings round quickly when you drag its end close to that center, and dragging a point of a very flat slot can now and then put it back where it was.
- A hole of an imported surface asks for its chamfer's edge again when it is moved further than its own width, or when it gets another size.
- A Split Line on a full round wall (a rod) keeps FreeCAD from drafting that wall; FreeCAD says so. Draft the wall first, then make the Split Line. When only the round wall is drafted and not the flat walls that touch it, a slanted or curved Split Line on it is lost. A Split Line in a part saved with 0.5.4 still goes with the features that were already after it.
- An older chamfer or wide fillet that meets a corner too tight for it keeps its shape and has a yellow mark that says so.
- Corner Relief on the flat pattern uses one bend value for the whole part. Where the bends have different values, its outline can be a few hundredths of a millimeter off.
- A Loft with connectors along an edge that is opened in an older version of FreeWorks is joined at the start of that profile there, without a message.

### Weldments and sheet metal

**Look out for these: wrong without a message, or FreeCAD closes**

- A Lofted Bend whose side leans a lot can have a gap at a corner, without a message. Look at the corners after making it.
- After changing a weldment feature's size in the property list, use Force Rebuild (Ctrl+Q) when another weldment feature stands on the same member. Otherwise the member can keep the size before, without a message. Changing it on the feature's page is right.
- Lofted Bend, Bent: with a bend radius of about the sheet's thickness or more, the bends can stay sharp without a message.
- A size per configuration that is changed on the page of Convert to Sheet Metal, Break Corner, Cross Break, Lofted Bend or Swept Flange is the old one again after OK.
- A weldment Chamfer that no longer fits after a change of the member's size, or whose edge is gone, can leave the member without its chamfer. Look at the result.
- Structural Member doesn't trim a corner where an arc meets another segment at an angle; the page says so. Trim one at the other with Trim/Extend, End Trim.
- Lofted Bend: a profile with a sharp corner that goes to an arc still has an outer corner that sticks out, and Formed sheets are up to 12 % thinner beside it.
- Forming tools: a tool made of rounded shapes that run into each other can close FreeCAD when the sheet is thick. Save before you use such a tool.
- A boss with Up To Next that starts partly inside a structural member, or ends where two members meet at a mitre, can end inside the member without a message. Check the end, or use Up To Surface.

**Other limits**

- Switching a Secondary Member's distance to Length Ratio and back rounds it, by up to 0.3 mm on a 6 m member. Type the distance again.
- In a Subtract that has a solid body, a structural member can't be the Main Body. Use Cavity or Extruded Cut.

### Assemblies

**Look out for these: wrong without a message, or FreeCAD closes**

- FreeCAD can close after a change of configuration, Edit Component, and then several Undo and Redo steps. Save after changing the configuration.
- An envelope inside a subassembly is weighed in Mass Properties, counted as a clash in Interference Detection and listed in a drawing's Bill of Materials. Suppress it before you use these.
- "Propagate feature to parts" and Hole Series can leave out a part that is made of several bodies or is an imported solid: the assembly shows the cut, the part's own file, its drawing and its export don't. Make the cut in that part.
- A Fillet in an assembly on a free or slanted boss or pocket at a wall can come out broken without a message. Use Check after it, or make the fillet in the part.
- A Bill of Materials made in the assembly, Indented and with two or more configurations ticked, can show a wrong quantity for a part that is in the assembly itself and also inside a subassembly: both rows get the same number. Tick one configuration at a time, or use Parts only.
- In Pattern Driven components with two parts to pattern, a deleted copy comes back after Edit Feature.

**Other limits**

- Insert Components with "Make virtual" ticked puts a part in without the mate of its Mate Reference. Make the mate by hand, or make the component virtual afterwards.
- Undo can get stuck after a subassembly was deleted in its own file and the assembly above was rebuilt. Save before you delete it.
- A component pattern whose first part went into a subassembly can't be extended with Edit Feature. Make a new pattern.
- A Hole Series made in an earlier version still passes parts inside a subassembly. What's Wrong names the part; Edit Feature and OK makes the hole there.

### Drawings

**Look out for these: wrong without a message, or FreeCAD closes**

- A Bill of Materials with two or more configurations ticked doesn't follow a component that is suppressed in the other configuration while the drawing is open. Use Update Table.
- A column title typed by hand into a Hole, Bend, Punch, Weld or Cut List table goes back to the first one at the next update. A quantity typed under it in a Bill of Materials with quantities by configuration is lost too.
- An open drawing's Bill of Materials can keep old rows and quantities after a component is excluded from it or made an envelope, or after a part inside a subassembly gets another description or part number. Update the table, and check it before you print or export.
- The balloon of a component that the parts list leaves out can show another part's number, and so can the balloon of a component in a configuration of its own. Compare such balloons with the list.
- Hide Component in a broken-out or mirrored assembly view can empty the whole view. Undo it, and hide the component in another view.
- A table that is pasted on the same drawing shares its cells with the first one, and a sheet pasted into another drawing has empty tables. Make the table again on the second sheet.
- In a broken-out or mirrored assembly view, the balloon of a deleted component can take another part's number. Delete the balloon.
- The parts list of a drawing view that shows another assembly configuration counts what the assembly shows now. Tick the view's configuration in the table's Configurations box.
- A component that is hidden (not suppressed) inside a subassembly is still drawn in the drawing of the assembly above it. Use Hide / Show Components in that drawing view.
- The first view of an assembly with hundreds of components can take a minute in a drawing.
- After a size change in the part, a hole's center mark can stay at its old place in a drawing that is open, and in a PDF saved then. Press Ctrl+Q in the drawing before you print or export.

**Other limits**

- A drawing that you open again can ask "save changes?" when you close it, though nothing changed. Its sizes are correct and saved.
- A table that gets wider or longer grows from its middle and can run over the sheet's border. Move it back.
- General Table, Punch Table and Weldment Cut List: OK without a click on the sheet makes no table. Click the sheet to place it.
- A drawing with a Bill of Materials asks to be saved each time it is opened, though nothing has changed.
- A drawing view that leaves out a gusset or end cap doesn't take in structural members that are added later. Use Select Bodies or Show All Bodies.
- Some aligned sections with a sharp angle can't be drawn. The page says so and what helps.
- A drawing saved before 0.6.0 that shows only a solid of the part's body doesn't show the structural members by itself. Right-click the view, Show/Hide, Show All Bodies adds them.

### Files

**Look out for these: wrong without a message, or FreeCAD closes**

- A feature that was deleted in an earlier version: a new one with the same name still takes the old one's sizes in the other configurations. Give it another name.
- If a macro saves a document over the file of another open one, that one stays open as a document that is not saved yet. What was in the file before is gone.

**Other limits**

- In some opened SOLIDWORKS parts, a fillet after a feature made from several picked sketch areas rounds fewer edges than in SOLIDWORKS. A message tells you when that happens.
- Where a feature's own copy of a sketch's areas can't follow its sketch (a thin wall, or areas that can't be traced), the message on opening names it, and lines you add to the sketch later are not added to the areas.
- A Thread feature of a SOLIDWORKS part that ends at a face or has an end offset is left out, and the message names it.
- Save As .slddrw refuses an opened SOLIDWORKS drawing with a detail or section view that you added. Export it as PDF or DXF, or save it as a FreeCAD file.
- Changes to a part inside an opened SOLIDWORKS assembly can't be saved to the .sldasm file. The save stops and says so. Save such an assembly as a FreeCAD file.
- After a size is changed, a fillet or chamfer in an opened SOLIDWORKS part may ask for its edges again. A sketch that is tied to edges of the part in SOLIDWORKS is not always tied to them here, so check the later features after you change an early one.

