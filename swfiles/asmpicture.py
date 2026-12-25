# SPDX-License-Identifier: LGPL-2.1-or-later
"""A component whose part file is missing, shown from the picture stored in the assembly (sldasm/storedmesh.py).

It is an App::Part with the triangles as meshes, one per colour, and the outlines of the faces as lines: something to look at, to
move and to hide. It has no faces a mate or a feature could stand on.
"""
import FreeCAD as App

SWITCH = "MissingPartsFromPicture"      # Mod/FreeWorks/SolidWorksFiles, on
PROP = "FwStoredPicture"
LINES = """#Inventor V2.1 ascii
Separator {
  LightModel { model BASE_COLOR }
  DepthBuffer { function LEQUAL range 0 0.9995 }
  BaseColor { rgb 0.098 0.098 0.098 }
  DrawStyle { lineWidth 1 }
  Coordinate3 { point [ %s ] }
  LineSet { numVertices [ %s ] }
}
"""
REASON = ("Cannot export %s as a SOLIDWORKS assembly. These parts are only shown from the picture stored in it, because their "
          "files are missing: %s.\n\nPut the files beside the assembly and open it again, or save it as a FreeCAD file (.FCStd).")
NO_EDIT = ("The part file of %s is missing. The part is shown from the picture stored in the assembly and can't be edited. "
           "Put the file beside the assembly and open it again.")
LEFT_OUT = ("%s was exported without these parts. They are only shown from the picture stored in the assembly, because their files "
            "are missing: %s.\n\nPut the files beside the assembly and open it again to export them.")


def on():
    from . import params
    return params().GetBool(SWITCH, True)


def is_picture(obj):
    """obj, or what it links to, stands for a missing part."""
    if obj is None:
        return False
    target = obj.getLinkedObject(True) or obj
    return target.TypeId == "App::Part" and bool(getattr(target, PROP, False))


def shown(doc):
    """The names of the missing parts doc shows, also in the documents its subassemblies are in."""
    found, seen, waiting = set(), set(), [doc]
    while waiting:
        at = waiting.pop()
        if at.Name in seen:
            continue
        seen.add(at.Name)
        found.update(o.Label for o in at.Objects if o.TypeId == "App::Part" and is_picture(o))
        for link in at.findObjects("Assembly::AssemblyLink"):
            if link.LinkedObject is not None:
                waiting.append(link.LinkedObject.Document)
    return sorted(found)


def tell_left_out(doc):
    """After an export of doc: the file has no geometry of the parts shown from a picture."""
    names = shown(doc)
    if names:
        from . import tell
        tell(LEFT_OUT % (doc.Label, ", ".join(names)), title="Save As", icon="warning")


def outlines(faces, digits=4):
    """The polylines around the faces. A side two triangles of one face share is inside it; so is the seam of a round face."""
    drawn, out = set(), []
    for face in faces:
        sides = {}
        for tri in face:
            keys = [tuple(round(v, digits) for v in p) for p in tri]
            for i in range(3):
                a, b = keys[i], keys[(i + 1) % 3]
                if a != b:
                    key = (a, b) if a < b else (b, a)
                    sides[key] = sides.get(key, 0) + 1
        near = {}
        for a, b in (k for k, n in sides.items() if n % 2 and k not in drawn):
            near.setdefault(a, []).append(b)
            near.setdefault(b, []).append(a)
        while near:
            at = next((p for p, to in near.items() if len(to) != 2), None) or next(iter(near))
            line = [at]
            while at in near:
                to = near[at].pop()
                if not near[at]:
                    del near[at]
                near[to].remove(at)
                if not near[to]:
                    del near[to]
                drawn.add((at, to) if at < to else (to, at))
                line.append(to)
                at = to
            out.append(line)
    return out


def make(doc, label, pieces):
    """pieces: [(faces, colour or None, matrix)] -> the App::Part."""
    import Mesh
    from . import djb_import
    holder = doc.addObject("App::Part", "Picture")
    holder.Label = label
    holder.addProperty("App::PropertyBool", PROP, "FreeWorks", "Shown from the picture stored in the assembly; the part file is missing")
    setattr(holder, PROP, True)
    holder.setEditorMode(PROP, 1)
    by_colour, points, counts = {}, [], []
    for faces, colour, matrix in pieces:
        mesh = Mesh.Mesh([p for face in faces for tri in face for p in tri])
        mesh.transform(matrix)
        by_colour.setdefault(colour or djb_import._PLAIN, []).append(mesh)
        for line in outlines(faces):
            points += ["%.4f %.4f %.4f" % tuple(matrix.multVec(App.Vector(*p))) for p in line]
            counts.append(str(len(line)))
    for colour, meshes in by_colour.items():
        for other in meshes[1:]:
            meshes[0].addMesh(other)
        shown = doc.addObject("Mesh::Feature", "Triangles")
        shown.Label = "Stored picture"
        shown.Mesh = meshes[0]
        holder.addObject(shown)
        if App.GuiUp:
            shown.ViewObject.ShapeAppearance = [djb_import._look(shown.ViewObject, colour, 0.0)]
            shown.ViewObject.CreaseAngle = 30.0     # round faces look round
    if points:
        # not a shape: exports, drawings and mates would take pieces of a polyline for the edges of the part
        lines = doc.addObject("App::InventorObject", "Outlines")
        lines.Label = "Stored outlines"
        lines.Buffer = LINES % (", ".join(points), ", ".join(counts))
        holder.addObject(lines)
    return holder
