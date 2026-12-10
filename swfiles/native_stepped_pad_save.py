# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the two original circle dimensions and two blind Pad lengths of a native stepped part."""
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path

from .native_body_position import HISTORY, PARTITION, codecs, read_source, require
from .native_grid_restored_rows import restored_display_rows
from .native_obround_origin_view import append_signature
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree

MARKER = "FreeWorksNativeConcentricPads"
STATE = MARKER + "State"


def definition(tree):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    require(len(features) == 4 and not tree.get("errors"), "Expected two qualified native sketch and Pad pairs")
    lower, pad, upper, cap = features
    require(lower.get("sketch", {}).get("native_circle_center_on_origin")
            and upper.get("sketch", {}).get("native_pad_top_support") == pad["name"]
            and "native_concentric_rim_radius" in upper["sketch"]
            and cap["parents"] == [upper["name"], pad["name"]], "Unrecognized stepped part history")
    datums = tuple((f["name"], f["native_coincident_plane"]) for f in tree["features"] if "native_coincident_plane" in f)
    require(len(datums) == 2, "Missing the two qualified coincident reference planes")
    dims = (lower["sketch"]["native_circle_drivers"][0][3], pad["depth"],
            upper["sketch"]["native_circle_drivers"][0][3], cap["depth"])
    return tuple(f["name"] for f in features), datums, dims


def _normalized_float(element, key, value):
    require(element is not None and isclose(float(element.attrib[key]), value, rel_tol=1e-12, abs_tol=1e-8),
            "A serialized sketch value disagrees with its driving dimension or attachment")
    element.set(key, "0")


def _sketch_projection(diameter, support=None):
    def normalize(root):
        circle, = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/Circle")
        _normalized_float(circle, "Radius", diameter / 2)
        dim, = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain[@Name='D1']")
        _normalized_float(dim, "Value", diameter)
        if support is not None:
            external, = root.findall(".//Property[@name='ExternalGeo']/GeometryList/Geometry/Circle")
            _normalized_float(external, "Radius", support[0] / 2)
            placement = root.find(".//Property[@name='Placement']/PropertyPlacement")
            _normalized_float(placement, "Pz", support[1])
    return normalize


def fingerprint(doc, body, labels, expected=None):
    (lower,), (pad,), (upper,), (cap,) = [doc.getObjectsByLabel(label) for label in labels]
    require(body.Tip == cap and pad.TypeId == cap.TypeId == "PartDesign::Pad"
            and cap.BaseFeature == pad and pad.Profile[0] == lower and cap.Profile[0] == upper,
            "The original stepped feature sequence changed")
    diameters = []
    for sk in (lower, upper):
        (i, driver), = [(i,c) for i,c in enumerate(sk.Constraints) if c.Name]
        require(driver.Type == "Diameter" and driver.Name == "D1" and sk.getDriving(i) and sk.FullyConstrained
                and sk.GeometryCount == 1, "The original circle diameter or geometric constraints changed")
        diameters.append(sk.getDatum(i).Value)
    dims = (diameters[0], pad.Length.Value, diameters[1], cap.Length.Value)
    require(all(isfinite(n) and n > 0 for n in dims) and dims[0] > dims[2],
            "The stepped Pads need positive lengths and a top radius smaller than the stock")
    omit = (*_default_tree_rows(doc,body), *restored_display_rows(doc,body))
    allowed = {body.Name: {"Shape"}, lower.Name: {"Shape"}, upper.Name: {"Shape"},
               pad.Name: {"Shape", "AddSubShape", "Length"}, cap.Name: {"Shape", "AddSubShape", "Length"}}
    allowed.update((p.Name, {"Shape"}) for p in body.Group if p.TypeId == "PartDesign::Plane")
    normalizers = {o.Name: _origin_axis for o in body.Origin.OriginFeatures if o.TypeId == "App::Line"}
    normalizers.update({body.Name:_body_touched, lower.Name:_sketch_projection(dims[0]),
                       upper.Name:_sketch_projection(dims[2], dims[:2])})
    options = dict(editable_properties=allowed, property_normalizers=normalizers, omitted_objects=omit,
                   stable_body_link=True, stable_planar_attacher=True)
    return append_signature(doc, body, _model_state, options, expected), dims


def remember(doc, body, path, tree):
    try:
        labels, _, dims = definition(tree)
        digest, live = fingerprint(doc, body, labels)
        require(_same_dimensions(dims, live), "The imported stepped dimensions differ from the source")
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
        return
    doc.Meta = {**doc.Meta, MARKER:sha256(read_source(path)).hexdigest(), STATE:digest}


def _same_dimensions(a,b):
    return len(a) == len(b) and all(isclose(x,y,abs_tol=1e-8,rel_tol=0) for x,y in zip(a,b))


def rewrite(raw, tree, before_mm, after_mm, version, leaf):
    from .native_archive_cache import omit_display
    from .native_obround_thumbnails import omit_stale_thumbnails
    from .native_stepped_pad_annotations import rewrite_annotations
    from .native_stepped_pad_caches import rewrite_caches, rewrite_datum_views
    from .native_stepped_pad_geometry import rewrite_partition
    from .native_stepped_pad_history import rewrite_driving_records
    from .native_stepped_pad_identity import localize_title
    from .sldtree.archive import read_names, read_scalars

    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    require(version in (9000,17000) and format_from_streams(streams) == version,
            "Save the stepped part in its original SOLIDWORKS year")
    require({k for k in streams if k.startswith("Contents/Config-") and k.endswith(("-Partition","-ResolvedFeatures"))}
            == {HISTORY, PARTITION}, "Additional configurations are present in the stepped part")
    dimensions_changed = not _same_dimensions(before_mm, after_mm)
    updated = {}
    if dimensions_changed:
        history = streams[HISTORY]
        names = read_names(history)
        scalars = read_scalars(history, names, sw_version=version)
        core = rewrite_driving_records(history, tree, version, before_mm, after_mm)
        updated = rewrite_caches(streams, before_mm=before_mm, after_mm=after_mm)
        annotated = rewrite_annotations(history, names, scalars, version, before_mm, after_mm, output=core)
        updated[HISTORY] = rewrite_datum_views(history, names, version, before_mm, after_mm, output=annotated)
        updated[PARTITION] = rewrite_partition(streams[PARTITION], before_mm, after_mm)
    updated.update(localize_title({**streams, **updated}, leaf, edited=dimensions_changed))
    if not updated:
        return raw
    data = codec["rewrite_archive"](archive, updated, relocate=True)
    if not dimensions_changed:
        return data
    data = omit_display(codec, codec["parse_archive"](data))
    dib_size = (1428,655) if version == 9000 else (2130,1166)
    return omit_stale_thumbnails(codec, codec["parse_archive"](data), dib_size=dib_size)


def write(doc, body, source, target, year, same_solid):
    source = Path(source)
    raw = read_source(source)
    require(sha256(raw).hexdigest() == doc.Meta[MARKER], "The original stepped part changed since import")
    tree = read_tree(str(source))
    labels, datums, original = definition(tree)
    expected = doc.Meta[STATE]
    stamp, live = fingerprint(doc, body, labels, expected)
    require(stamp == expected, "The stepped part has edits beyond its four original dimensions")
    data = rewrite(raw, tree, original, live, year, target.name)
    with target.open("xb") as handle:
        handle.write(data)
    restored, supports, dimensions = definition(read_tree(str(target)))
    require(restored == labels and supports == datums and _same_dimensions(live,dimensions)
            and same_solid(body,target), "The exported stepped feature tree or exact solid differs from the edit")
    return sha256(data).hexdigest()

