# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editing a mate's picks, or turning it into a kind FreeCAD holds in another way: the Mate page makes the
new mate beside the edited one (asmpm.MatePanel._swap), and at OK the edited one becomes it here. Its row,
its name and its folder stay, and with the name what configurations, motion studies and equations keep of it."""
import FreeCAD as App

from . import asmcam
from . import asmcore as ac
from . import asmcoupler
from . import asmhold
from . import asmmisalign
from . import asmpath
from . import asmpose
from . import asmtrail

OWN_WAY = ac.VIRTUAL + ("Width", "Symmetric")       # kinds with their own picks or joints: not changed in place
OWN_PICKS = ("Width", "Symmetric", "Path Mate")      # not two entities: their own selection boxes

# what says how a mate holds: nothing of it stays from the old one (the rest is the user's: friction, suppression...)
HOLDS = ("FwAsmCutPicks",
         ac.SLOT_PROP, ac.SYMMETRIC_PROP, ac.LIMIT_PROP, ac.WIDTH_PROP, ac.LOCK_PROP, ac.REVERSE_PROP, ac.VALUE_PROP,
         ac.ERROR_PROP, ac.REDUNDANT_PROP, ac.MISALIGNED_PROP, ac.TANGENT_FRAME, ac.DIST_SIDE_PROP, ac.ANGLE_FLIP_PROP,
         ac.ANGLE_REF_PROP, ac.SCREW_STATE_PROP, ac.RANGE_SIDE_PROP, ac.JOINT_POINT_PROP, ac.HINGE_ANGLE_PROP,
         ac.HINGE_PICKS_PROP,
         asmcam.PATH_PROP, asmcoupler.DATA_PROP, asmcoupler.REF_PROP, asmpath.PATH_PROP, asmpath.UP_PROP,
         asmpose.DIST_KIND_PROP, asmpose.FACE_PROP, asmpose.TILT_PROP, asmmisalign.LINKED_PROP, asmmisalign.ALIGN_PROP,
         asmmisalign.MAXIMUM_PROP, asmmisalign.SHIFT_PROP, asmhold.POSE, asmhold.SIGN, asmhold.START,
         asmtrail.PROP, "FwCopyCounts", "FwCopyRanks", "FwCopyDigits")
STAY = ("Label", "Label2", "Proxy", "ExpressionEngine", "Visibility")
FIRST = ("JointType", "Reference1", "Reference2")       # the rest is measured from these
LAST = ("Offset1", "Offset2", "Placement1", "Placement2")


def in_place(joint, kind):
    """True when the mate opened for editing takes the kind as it is (asmcore.change_mate)."""
    was = ac.mate_type(joint)
    return kind == was or kind not in OWN_WAY and was not in OWN_WAY


def set_aside(asm, joint):
    """The edited mate holds nothing while its picks are chosen again."""
    if getattr(joint, ac.ERROR_PROP, False):
        setattr(joint, ac.ERROR_PROP, False)        # or the next solve would try it again
    pair = asmmisalign.pair(asm, joint)[0] is not None
    asmmisalign.part(asm, joint)
    joint.Suppressed = True
    ac.sync_parts(asm)
    ac.sync_limits(asm)
    if pair:
        ac.solve(asm)       # the other one is exact again: the new mate is measured from there


def take_over(asm, joint, new):
    """The edited mate becomes the one made beside it, which goes. Returns the mate that stays."""
    doc = asm.Document
    from . import asmmenu
    kind, was, label = ac.mate_type(new), ac.mate_type(joint), joint.Label
    before = ac._save_placements(asm)
    for part in ac._part_for(asm, joint):
        doc.removeObject(part.Name)
    with ac._no_creation_solve():
        if hasattr(joint, "JointType") != hasattr(new, "JointType"):
            joint = _again(asm, joint, new)
        if kind != was:
            ac.drop_equations(joint)
        _copy(new, joint)
    for part in ac._part_for(asm, new):
        setattr(part, ac.PART_OF_PROP, joint.Name)
    doc.removeObject(new.Name)
    joint.Label = label if kind == was or not ac.default_name(label) else ac._next_mate_name(asm, kind)
    ac._restore_placements(asm, before)
    ac._quiet(joint)
    if asmmenu.suppressed(joint):
        joint.Suppressed = True
    return joint


def _add(target, source, prop):
    target.addProperty(source.getTypeIdOfProperty(prop), prop, source.getGroupOfProperty(prop),
                       source.getDocumentationOfProperty(prop))
    if "Hidden" in source.getPropertyStatus(prop):
        target.setPropertyStatus(prop, "Hidden")


def _copy(source, target):
    have = source.PropertiesList
    for prop in HOLDS:
        if prop in target.PropertiesList and prop not in have:
            target.removeProperty(prop)
    middle = [p for p in have if p not in FIRST + LAST + STAY]
    for prop in [p for p in FIRST if p in have] + middle + [p for p in LAST if p in have]:
        if prop not in target.PropertiesList:
            _add(target, source, prop)
        value = getattr(source, prop)
        if getattr(target, prop) != value:
            setattr(target, prop, value)


def _again(asm, joint, new):
    """FreeCAD's joint cannot be taken off an object, nor a row of FreeWorks' own turned into one: the edited
    mate is made again under its name, in its place in the tree and its folder."""
    from . import asmfolder
    doc, group, name = asm.Document, ac.joint_group(asm), joint.Name
    order = [o.Name for o in group.Group]
    folders = [(f, [m.Name for m in asmfolder.members(f)]) for f in asmfolder.folders(asm) if joint in asmfolder.members(f)]
    mine = [p for p in joint.PropertiesList if p.startswith("Fw") and p not in HOLDS and p != ac.MATE_PROP]
    values = {p: (joint.getTypeIdOfProperty(p), joint.getGroupOfProperty(p), joint.getDocumentationOfProperty(p),
                  "Hidden" in joint.getPropertyStatus(p), getattr(joint, p)) for p in mine}
    doc.removeObject(name)
    joint = group.newObject("App::FeaturePython", name)
    if hasattr(new, "JointType"):
        JO = ac._ja()
        ac._joint_proxy(JO, joint, JO.JointTypes.index(new.JointType))
        if App.GuiUp:
            JO.ViewProviderJoint(joint.ViewObject)
    elif App.GuiUp and joint.ViewObject is not None:
        joint.ViewObject.Proxy = 0
    for prop, (kind, section, note, hidden, value) in values.items():
        joint.addProperty(kind, prop, section, note)
        if hidden:
            joint.setPropertyStatus(prop, "Hidden")
        setattr(joint, prop, value)
    rows = {o.Name: o for o in group.Group}
    rows[name] = joint
    group.Group = [rows.pop(n) for n in order if n in rows] + list(rows.values())
    for folder, names in folders:
        setattr(folder, asmfolder.LIST_PROP, [m for m in (doc.getObject(n) for n in names) if m is not None])
    return joint
