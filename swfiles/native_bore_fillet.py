# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the bore-rim fillet of a tapered Loft and Cut editable in both CADs."""

from hashlib import sha256
from struct import error as StructError
from zlib import error as CompressionError

import Part

from . import native_bore_fillet_records as records, native_bored_loft as model
from . import native_loft_save as common
from .native_bored_loft_records import LABELS
from .native_loft_records import near
from .native_loft_save import require_new_destination
from .sldtree import read_tree


MARKER = "FreeWorksNativeBoreRimFilletSourcePin"
SIDE = "FreeWorksNativeBoreRimFilletSide"
RECIPE = "native_bore_rim_fillet"
TYPES = (*model.TYPES, "PartDesign::Fillet")
FILLET_LABELS = ("Fillet1", "Fillet")


def is_candidate(tree):
    if not tree:
        return False
    rows = [row for row in tree["features"] if row["name"] not in model.ORIGIN_PLANES]
    return ([row["name"] for row in rows] == [*LABELS, "Fillet1"]
            and rows[-1].get("kind") == "fillet" and not rows[-1].get("suppressed")
            and rows[-1].get("parents") == ["Cut-Extrude1"])


def _values(tree):
    common._require(is_candidate(tree), "Expected an active bore-rim Fillet after the Loft and Cut")
    *upstream, fillet = tree["features"]
    prefix = {**tree, "features": upstream}
    size, opening = model._values(prefix)
    radius = fillet["radius"] / 1000
    return (size, opening, radius), model._signatures(prefix)


def annotate(tree, path):
    if not is_candidate(tree):
        return
    try:
        (size, bore, radius), _ = _values(tree)
        payload = common._source(path)
        upper = records.qualify(payload, size, bore, radius)
    except (ValueError, OSError, KeyError, AttributeError, StructError, CompressionError):
        return
    tree["features"][-1][RECIPE] = (sha256(payload).hexdigest(), upper)


def upper_edge(shape, sketch, height):
    profile, = sketch.Geometry
    matches = []
    for index, edge in enumerate(shape.Edges, 1):
        curve = edge.Curve
        if (isinstance(curve, Part.Circle) and edge.isClosed() and abs(curve.Axis.z) > 1. - 1e-8
                and abs(curve.Radius - profile.Radius) < 1e-6 and abs(curve.Center.z - height) < 1e-6
                and abs(curve.Center.x - profile.Center.x) < 1e-6 and abs(curve.Center.y - profile.Center.y) < 1e-6):
            matches.append(f"Edge{index}")
    common._require(len(matches) == 1, "The circular Cut edge is ambiguous")
    return matches[0]


def measure(doc, body, expected):
    features = model.operations(body)
    common._require(tuple(obj.TypeId for obj in features) == TYPES
                    and tuple(obj.Label for obj in features[:-1]) == LABELS
                    and features[-1].Label in FILLET_LABELS,
                    "Expected the original Loft and Cut followed by a single Fillet")
    common._check_restored_constraints(body, expected)
    datum = features[1]
    sketch, cut, fillet = features[-3:]
    height = datum.D1.Value
    size, bore = model.measure_stack(doc, body, features[:-1], height, tip=fillet)
    radius, upper = measure_radius(body, sketch, cut, fillet, size, bore)
    return size, bore, radius, upper


def measure_radius(body, sketch, cut, fillet, size, bore):
    selected = list(fillet.Base[1])
    common._require(fillet.Base[0] == cut and len(selected) == 1 and not fillet.ExpressionEngine
                    and fillet.Placement.isIdentity() and fillet.Refine and not fillet.Suppressed
                    and not getattr(fillet, "UseAllEdges", False),
                    "Select exactly one circular Cut edge for this native fillet")
    edge, = selected
    upper = edge == upper_edge(cut.Shape, sketch, size.height * 1000)
    common._require(upper or edge == upper_edge(cut.Shape, sketch, 0.),
                    "Select an upper or lower circular bore edge for this native fillet")
    radius = fillet.Radius.Value / 1000
    records.check_fit(size, bore, radius, upper=upper)
    shape = body.Shape
    reference = cut.Shape.makeFillet(radius * 1000, [cut.Shape.getElement(edge)])
    common._require(shape.isValid() and shape.isClosed() and len(shape.Solids) == 1 and len(shape.Faces) == 5
                    and shape.cut(reference).Volume + reference.cut(shape).Volume < 1e-5,
                    "The live part differs from its constant-radius bore-rim fillet")
    return radius, upper


def _same(left, right):
    return model._same(left[:2], right[:2]) and near(left[2], right[2])


def remember(doc, body, path, tree):
    if not is_candidate(tree):
        return
    recipe = tree["features"][-1].get(RECIPE)
    if not recipe:
        return
    pin, upper = recipe
    try:
        original, signature = _values(tree)
        live = measure(doc, body, signature)
        if live[3] != upper or not _same(original, live[:3]) or sha256(common._source(path)).hexdigest() != pin:
            return
    except (ValueError, OSError, KeyError, AttributeError, Part.OCCError):
        return
    doc.Meta = {**doc.Meta, MARKER: pin, SIDE: "upper" if upper else "lower"}


def verify_staged(body, staged, proposed, expected):
    from .part import exact_bodies, reference_shape

    rebuilt, signature = _values(read_tree(str(staged)))
    common._require(_same(rebuilt, proposed) and signature == expected,
                    "The saved native Loft, Cut and Fillet dimensions differ from the editable tree")
    shape = reference_shape(exact_bodies(str(staged), use_bridge=False))
    common._require(shape and shape.isValid() and shape.isClosed() and len(shape.Solids) == 1
                    and len(shape.Faces) == 5 and shape.cut(body.Shape).Volume + body.Shape.cut(shape).Volume < 1e-5,
                    "The saved native fillet geometry differs from the FreeCAD body")


def write(doc, body, source, staged):
    payload = common._source(source)
    common._require(sha256(payload).hexdigest() == doc.Meta.get(MARKER), "The filleted source changed after Open")
    (size, bore, radius), signature = _values(read_tree(str(source)))
    live, opening, revised_radius, upper = measure(doc, body, signature)
    if upper == (doc.Meta.get(SIDE, "upper") == "upper"):
        data = records.rewrite(payload, size, live, bore, opening, radius, revised_radius, upper=upper)
    else:
        from .native_bore_fillet_author import retarget

        data = retarget(payload, staged.name, (size, bore, radius), (live, opening, revised_radius, upper), signature)
    staged.write_bytes(data)
    verify_staged(body, staged, (live, opening, revised_radius), signature)
    common._require(common._source(source) == payload, "The filleted source changed during Save As")
