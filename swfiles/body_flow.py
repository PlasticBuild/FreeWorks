# SPDX-License-Identifier: LGPL-2.1-or-later
"""Multi-body steps in the middle of a rebuilt SOLIDWORKS feature tree (clamp: a boss that starts a new body,
a Move/Copy Body placed by mates, then Combine, with features after them).

All three are PartDesign::FeaturePython features in the one PartDesign Body (AllowCompound on). Their shape
is a compound of the bodies at that point of the tree, so the features after them work on it as usual.
Bodies are picked by a point inside them (BodyPoints / MainPoint), not by solid index: a solid's index
changes when an earlier feature is edited, a point inside it mostly does not."""

import FreeCAD as App
import Part

OPERATIONS = ["Add", "Subtract", "Common"]


def solids_of(shape):
    if shape is None or shape.isNull():
        return []
    return list(shape.Solids)


def inner_point(solid):
    """A point inside the solid: its centre of mass when that is inside, else the middle of the longest
    chord through it along X, Y or Z from a sample of its bounding box."""
    c = solid.CenterOfMass
    if solid.isInside(c, 1e-7, False):
        return c
    bb = solid.BoundBox
    best = None
    for i in range(1, 8):
        for j in range(1, 8):
            for axis in range(3):
                lo = [bb.XMin, bb.YMin, bb.ZMin]
                hi = [bb.XMax, bb.YMax, bb.ZMax]
                a, b = [k for k in range(3) if k != axis]
                p = [0.0, 0.0, 0.0]
                p[a] = lo[a] + (hi[a] - lo[a]) * i / 8.0
                p[b] = lo[b] + (hi[b] - lo[b]) * j / 8.0
                p[axis] = (lo[axis] + hi[axis]) / 2.0
                q = App.Vector(*p)
                if solid.isInside(q, 1e-7, False):
                    return q
                if best is None:
                    best = q
    return best if best is not None else c


def pick(solids, points):
    """Indices of the solids that hold one of points (all of them when points is empty)."""
    if not points:
        return list(range(len(solids)))
    return [i for i, s in enumerate(solids) if any(s.isInside(p, 1e-6, True) for p in points)]


def matrix_of(rotation, translation_mm):
    m = App.Matrix()
    r = [float(x) for x in rotation]
    m.A11, m.A12, m.A13, m.A14 = r[0], r[1], r[2], float(translation_mm[0])
    m.A21, m.A22, m.A23, m.A24 = r[3], r[4], r[5], float(translation_mm[1])
    m.A31, m.A32, m.A33, m.A34 = r[6], r[7], r[8], float(translation_mm[2])
    return m


def moved(shape, matrix):
    return shape.copy().transformShape(matrix, True, True)


def _hide(feature, *names):
    for n in names:
        try:
            feature.setEditorMode(n, 1)
        except Exception:
            pass


def new_body_tool(feature):
    """The new body's own solid from a boss built on the tree (its AddSubShape), in model space."""
    tool = getattr(feature, "AddSubShape", None)
    if tool is None or tool.isNull() or not tool.Solids:
        raise ValueError("The boss that starts a new body has no solid of its own")
    tool = tool.copy()
    whole = feature.Shape
    try:
        inside = abs(tool.common(whole).Volume)
    except Exception:
        inside = 0.0
    if inside < 0.999 * abs(tool.Volume):
        # some features keep AddSubShape in their own placement
        other = tool.copy()
        other.Placement = feature.Placement.multiply(other.Placement)
        try:
            if abs(other.common(whole).Volume) > inside:
                tool = other
        except Exception:
            pass
    return tool


def boss_of(feature):
    """The boss a new body is made from: its BaseFeature, or what that stands on. After an edit FreeWorks puts a hidden
    "Merge result" step (swstyle.multibody) behind a boss that follows overlapping bodies, and that step is then the
    BaseFeature."""
    boss, seen = feature.BaseFeature, set()
    while boss is not None and not hasattr(boss, "AddSubShape") and boss.Name not in seen:
        seen.add(boss.Name)
        boss = getattr(boss, "BaseFeature", None)
    return boss


class AddBody:
    """SOLIDWORKS 'Merge result' off: the bodies before the boss plus the boss as a body of its own.
    BaseFeature is the boss (built on the tree as usual, so up-to-next ends still find their faces);
    Previous is the feature before it, whose bodies are kept as they were."""

    def __init__(self, feature, boss, previous):
        feature.addProperty("App::PropertyLink", "Previous", "Bodies", "The bodies before the new one")
        feature.Previous = previous
        feature.BaseFeature = boss
        _hide(feature, "Previous")
        feature.Proxy = self

    def execute(self, feature):
        boss, previous = boss_of(feature), feature.Previous
        if boss is None:
            feature.Shape = Part.Shape()
            raise ValueError("New body: the boss is missing")
        bodies = solids_of(previous.Shape) if previous is not None else []
        bodies += solids_of(new_body_tool(boss))
        feature.Shape = Part.makeCompound(bodies)

    def dumps(self):
        return None

    def loads(self, _state):
        pass


class JoinBody(AddBody):
    """A boss on several bodies that touch each other: it joins the bodies it stands on, and the others stay as they
    were. PartDesign's own fuse makes one solid of everything that touches."""

    def execute(self, feature):
        boss, previous = boss_of(feature), feature.Previous
        if boss is None or previous is None:
            feature.Shape = Part.Shape()
            raise ValueError("Join bodies: the boss or the feature before it is missing")
        tool = joined = new_body_tool(boss)
        others = []
        for body in solids_of(previous.Shape):
            if body.distToShape(tool)[0] < 1e-6:
                both = joined.fuse(body)
                if len(both.Solids) <= len(joined.Solids):
                    joined = self._faces_merged(both)
                    continue
            others.append(body)
        feature.Shape = Part.makeCompound(others + solids_of(joined))

    @staticmethod
    def _faces_merged(both):
        """The joined body with the faces that run on merged into one, or as it is when FreeCAD can't: merging two
        pieces of one cylinder can fail, or leave a corner 0.7 mm wide."""
        try:
            merged = both.copy().removeSplitter()
            wide = max(0.01, 10 * both.getTolerance(1, Part.Vertex))
            good = len(merged.Solids) == len(both.Solids) and merged.getTolerance(1, Part.Vertex) <= wide
        except Exception:
            return both
        return merged if good else both


class PatternBodies(AddBody):
    """A pattern of features that work on one of several bodies: that body has the copies, and the others stay as they were.
    PartDesign's pattern makes one solid of everything that touches (Limitador de torque: a fillet of the hub is copied, and
    five bodies of the clutch melt)."""

    def execute(self, feature):
        pattern, previous = feature.BaseFeature, feature.Previous
        if pattern is None or previous is None:
            feature.Shape = Part.Shape()
            raise ValueError("Pattern bodies: the pattern or the feature before it is missing")
        steps = [(solids_of(seed.BaseFeature.Shape), solids_of(seed.Shape))
                 for seed in seeds_of(pattern) if getattr(seed, "BaseFeature", None) is not None]
        bodies = solids_of(previous.Shape)
        others = [body for body in bodies if steps and all(_twin(body, a) and _twin(body, b) for a, b in steps)]
        whole = pattern.Shape
        if len(bodies) != len(others) + 1 or not others:
            raise ValueError("Pattern bodies: the pattern works on more than one body")
        for body in others:
            if abs(body.cut(whole).Volume) > 1e-6 * body.Volume:
                raise ValueError("Pattern bodies: the pattern reaches into another body")
        rest = whole.cut(others)
        if not rest.Solids or abs(rest.Volume + sum(body.Volume for body in others) - whole.Volume) > 1e-6 * whole.Volume:
            raise ValueError("Pattern bodies: the bodies can't be told apart")
        feature.Shape = Part.makeCompound(solids_of(JoinBody._faces_merged(rest)) + others)


def seeds_of(pattern):
    """The features that a pattern copies. OK on the pattern's page can put FreeWorks' own pattern in the place of FreeCAD's,
    and that one keeps them in Features."""
    return list(getattr(pattern, "Originals", None) or getattr(pattern, "Features", None) or [])


def _twin(body, bodies):
    """True when the same solid is among bodies."""
    return any(abs(body.Volume - other.Volume) < 1e-7 * body.Volume and len(body.Faces) == len(other.Faces)
               and (body.CenterOfMass - other.CenterOfMass).Length < 1e-6 for other in bodies)


def feature_piece(feature):
    """The material a feature added to the tree: its shape less the shape before it (all of it for the first
    feature). Empty for a cut."""
    shape = feature.Shape
    base = getattr(feature, "BaseFeature", None)
    if base is None or base.Shape.isNull():
        return shape.copy()
    return shape.cut(base.Shape).removeSplitter()


def split_piece(whole, piece_of, matrix, keep_original):
    """r53: SOLIDWORKS moves one of several bodies, but here they are one solid. The part of the solid that
    piece_of added (later cuts taken off) is that body: it is moved, and the rest stays. Returns the two
    bodies [rest, moved piece], the moved piece less what overlaps the rest, so the volume is the union's
    (the Combine after it fuses them anyway)."""
    piece = feature_piece(piece_of).common(whole).removeSplitter()
    if piece.isNull() or not piece.Solids or abs(piece.Volume) < 1e-9 * max(abs(whole.Volume), 1e-9):
        raise ValueError("Move/Copy Body: %s adds nothing to the solid here" % piece_of.Label)
    if abs(piece.Volume) > (1 - 1e-6) * abs(whole.Volume):
        raise ValueError("Move/Copy Body: %s is the whole solid" % piece_of.Label)
    rest = whole if keep_original else whole.cut(piece).removeSplitter()
    new = moved(piece, matrix)
    try:
        new = new.cut(rest).removeSplitter()
    except Exception:
        pass
    return solids_of(rest) + solids_of(new)


class MoveBodies:
    """Move/Copy Body anywhere in the tree with its stored transform (SOLIDWORKS stores the final
    placement of a mate-placed Move/Copy): the bodies holding one of BodyPoints (all when empty) are
    transformed by Matrix; with KeepOriginal the originals stay too. With PieceOf (r53) the moved body is
    the part of the one solid that the PieceOf feature added (see split_piece)."""

    def __init__(self, feature, matrix, keep_original, points=(), piece_of=None):
        feature.addProperty("App::PropertyMatrix", "Matrix", "Body transformation",
                            "Stored transform of the moved bodies (model mm)")
        feature.addProperty("App::PropertyBool", "KeepOriginal", "Body transformation",
                            "Keep the source bodies alongside the moved copies")
        feature.addProperty("App::PropertyVectorList", "BodyPoints", "Body transformation",
                            "A point inside each moved body (empty: every body)")
        feature.Matrix = matrix
        feature.KeepOriginal = keep_original
        feature.BodyPoints = [App.Vector(p) for p in points]
        _hide(feature, "BodyPoints")
        if piece_of is not None:
            feature.addProperty("App::PropertyLink", "PieceOf", "Body transformation",
                                "The feature whose material is the moved body (the bodies are one solid here)")
            feature.PieceOf = piece_of
            _hide(feature, "PieceOf")
        feature.Proxy = self

    def execute(self, feature):
        base = feature.BaseFeature
        bodies = solids_of(base.Shape) if base is not None else []
        if not bodies:
            feature.Shape = Part.Shape()
            raise ValueError("Move/Copy Body: no body to move")
        piece_of = getattr(feature, "PieceOf", None)
        if piece_of is not None:
            whole = bodies[0] if len(bodies) == 1 else base.Shape
            try:
                out = split_piece(whole, piece_of, feature.Matrix, feature.KeepOriginal)
            except Exception:
                feature.Shape = Part.Shape()
                raise
            feature.Shape = Part.makeCompound(out)
            return
        chosen = pick(bodies, list(feature.BodyPoints))
        if not chosen:
            feature.Shape = Part.Shape()
            raise ValueError("Move/Copy Body: the selected body is gone")
        out = []
        for i, s in enumerate(bodies):
            if i in chosen:
                if feature.KeepOriginal:
                    out.append(s)
                out.append(moved(s, feature.Matrix))
            else:
                out.append(s)
        feature.Shape = Part.makeCompound(out)

    def dumps(self):
        return None

    def loads(self, _state):
        pass


class CombineBodies:
    """SOLIDWORKS Combine over the bodies of the tree: Add fuses the selected bodies (all when BodyPoints is
    empty); Subtract takes them from the main body (the one holding MainPoint); Common keeps what the main
    body shares with them. Bodies not selected are kept as they are."""

    def __init__(self, feature, operation, main=None, points=()):
        feature.addProperty("App::PropertyEnumeration", "Operation", "Combine", "Boolean operation")
        feature.addProperty("App::PropertyVector", "MainPoint", "Combine", "A point inside the main body")
        feature.addProperty("App::PropertyBool", "HasMain", "Combine", "MainPoint is set")
        feature.addProperty("App::PropertyVectorList", "BodyPoints", "Combine",
                            "A point inside each combined body (empty: every body)")
        feature.Operation = OPERATIONS
        feature.Operation = operation
        feature.HasMain = main is not None
        if main is not None:
            feature.MainPoint = App.Vector(main)
        feature.BodyPoints = [App.Vector(p) for p in points]
        _hide(feature, "MainPoint", "HasMain", "BodyPoints")
        feature.Proxy = self

    def execute(self, feature):
        base = feature.BaseFeature
        bodies = solids_of(base.Shape) if base is not None else []
        chosen = pick(bodies, list(feature.BodyPoints))
        main = None
        if feature.HasMain:
            hits = pick(bodies, [feature.MainPoint])
            main = hits[0] if hits else None
        op = str(feature.Operation)
        if op != "Add" and main is None:
            feature.Shape = Part.Shape()
            raise ValueError("Combine: the main body is gone")
        if main is not None and main not in chosen:
            chosen = [main] + chosen
        if len(chosen) < 2:
            feature.Shape = Part.Shape()
            raise ValueError("Combine needs two bodies")
        rest = [bodies[i] for i in range(len(bodies)) if i not in chosen]
        if op == "Add":
            first, *others = [bodies[i] for i in chosen]
            result = first.fuse(others) if others else first
        else:
            tools = [bodies[i] for i in chosen if i != main]
            result = bodies[main]
            for t in tools:
                result = result.cut(t) if op == "Subtract" else result.common(t)
        result = result.removeSplitter()
        if not result.Solids:
            feature.Shape = Part.Shape()
            raise ValueError("Combine left no solid")
        feature.Shape = Part.makeCompound(rest + list(result.Solids)) if rest or len(result.Solids) > 1 \
            else result.Solids[0]

    def dumps(self):
        return None

    def loads(self, _state):
        pass
