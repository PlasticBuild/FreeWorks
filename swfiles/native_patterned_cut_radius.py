# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the original driving cut radius of the verified patterned-fillet part."""

from hashlib import sha256
from pathlib import Path

from .native_patterned_cut_layout import Layout

MARKER = "FreeWorksNativePatternedCutRadius"
ROSTER = ("Sketch1", "Boss-Extrude1", "Sketch2", "Cut-Extrude1", "LPattern1", "Mirror1", "Fillet1")


def remember(doc, path, tree):
    features = [item for item in tree["features"] if item.get("kind") != "plane"]
    if tuple(item["name"] for item in features) != ROSTER:
        return
    dimensions = features[2].get("dimensions", ())
    if len(dimensions) != 1 or dimensions[0].get("name") != "D1@Sketch2" or dimensions[0].get("driving") is not True:
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(Path(path).read_bytes()).hexdigest()}


def write(doc, body, source, target, dimensions, same_solid, author, *, instances=2):
    from .native_patterned_cut_radius_author import authored_variant
    from .native_patterned_cut_radius_records import rewrite

    source_data = source.read_bytes()
    if sha256(source_data).hexdigest() != doc.Meta.get(MARKER):
        raise ValueError("The original patterned-filleted part changed after it was opened")
    variant = authored_variant(source_data)
    if variant:
        author(body, target, reference_ready=variant == "linked")
    else:
        outer, depth, x, y, radius, pitch, fillet = dimensions(body, driving_cut=True, instances=instances)
        layout = Layout(*(value / 1000 for value in (outer, depth, x, y, pitch, fillet)))
        target.write_bytes(rewrite(source_data, radius, layout, instances=instances))
        if not same_solid(body, target):
            raise ValueError("The native solid did not reproduce the edited cut, pattern, mirror and fillet")
    if source.read_bytes() != source_data:
        raise ValueError("The source changed during Save As")


def write_earlier(doc, body, source, target, dimensions, same_solid, *, release):
    from .native_export import _model_operations, _require
    from .native_patterned_cut_earlier import rewrite

    source_data = source.read_bytes()
    if sha256(source_data).hexdigest() != doc.Meta.get(MARKER):
        raise ValueError("The original patterned-filleted part changed after it was opened")
    features = _model_operations(body)
    _require(len(features) == 7 and features[4].TypeId == "PartDesign::LinearPattern", "Expected the original linear pattern.")
    count = int(features[4].Occurrences)
    outer, depth, x, y, radius, pitch, fillet = dimensions(body, driving_cut=True, instances=count)
    layout = Layout(*(value / 1000 for value in (outer, depth, x, y, pitch, fillet)))
    with target.open("xb") as staged:
        staged.write(rewrite(source_data, radius, layout, release=release, count=count))
    if not same_solid(body, target):
        raise ValueError("The earlier-format solid differs from the edited cut, pattern, mirror and fillet")
    if source.read_bytes() != source_data:
        raise ValueError("The source changed during Save As")
