# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build a 2024 native part from two fully constrained corner profiles, a Pad and a Pocket."""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import isclose
from zipfile import ZipFile

from . import native_corner_pocket as pocket_writer
from . import native_corner_pocket_labels as naming
from .native_body_position import PARTITION, codecs, require
from .native_loft_author import TRIAL, _check_leaf, _encoders, _envelope
from .native_rectangle_constraints import inspect_rectangle_constraints
from .sldtree import read_tree


STACK = ("Sketcher::SketchObject", "PartDesign::Pad", "Sketcher::SketchObject", "PartDesign::Pocket")
RESOURCE = "origin-corner-pocket-2024.bin"
CHECKSUM = "c4cabf4448ca5ecb4920e80714e5b9658e544c7b69cfd3bb5bd4a33ae1ddc325"
_TEMPLATE_BODIES = ("Cut-Extrude1", "Two-sided stock")


def _body_names(archive, expected, names):
    from .native_mirror_body_names import rename_partition

    partition = archive.streams[PARTITION].expanded
    changed = rename_partition(partition, expected=expected, names=names)
    if changed != partition:
        return codecs()[0]["rewrite_archive"](archive, {PARTITION: changed}, relocate=True)


def name_authored_bodies(raw, names):
    """Publish the source Pocket and Pad names at their respective rollback stops."""
    if names == _TEMPLATE_BODIES:
        return raw
    archive = codecs()[0]["parse_archive"](raw)
    return _body_names(archive, _TEMPLATE_BODIES, names) or raw


def prepare_geometry_edit(raw, names):
    """Use the original checked geometry layout while editing a standalone-authored Pocket."""
    if names == _TEMPLATE_BODIES:
        return raw, None
    archive = codecs()[0]["parse_archive"](raw)
    bio = archive.streams.get("_MO_VERSION_17000/Biography")
    if not bio or "ModelStamps" in archive.streams or bio.expanded != b"\xff\xff\x01\x00\x0d\x00moBiography_c\x00\x00\x00\x00":
        return raw, None
    try:
        return _body_names(archive, names, _TEMPLATE_BODIES) or raw, names
    except ValueError:
        # Early standalone files already contain the original geometry layout.
        # Only restore named bodies when both typed fields match that layout.
        try:
            _body_names(archive, _TEMPLATE_BODIES, _TEMPLATE_BODIES)
        except ValueError:
            return raw, None
        return raw, names


def candidate(doc, body):
    return (not doc.Meta.get("FreeWorksSourceKind") and tuple(o.TypeId for o in body.Group) == STACK
            and all(sk.GeometryCount == 4 and all(g.TypeId == "Part::GeomLineSegment" for g in sk.Geometry)
                    for sk in (body.Group[0], body.Group[2]))
            and all(o.SideType == "Two sides" for o in (body.Group[1], body.Group[3])))


def _close(x, y):
    return isclose(x, y, rel_tol=0, abs_tol=1e-7)


def _point(sk, segment, end):
    return sk.getPoint(segment, end) if segment >= 0 else sk.getPoint(-1, 1)


def _profile(sk):
    require(sk.Placement.isIdentity() and not sk.ExpressionEngine and sk.FullyConstrained,
            "The corner profiles need fully driving, origin-anchored XY rectangles")
    if sk.AttachmentSupport:
        plane, subs = sk.AttachmentSupport[0]
        body = sk.getParentGeoFeatureGroup()
        require(len(sk.AttachmentSupport) == 1 and all(not name for name in subs)
                and getattr(plane, "Role", "") == "XY_Plane" and plane in body.Origin.OriginFeatures
                and sk.MapMode in ("FlatFace", "ObjectXY") and not sk.MapReversed,
                "Only the body's own XY plane can support the corner profiles")
    require(sk.AttachmentOffset.isIdentity(), "The native corner profile has an unsupported attachment offset")
    bounds = inspect_rectangle_constraints(sk)
    width, height = bounds.width.value_mm, bounds.height.value_mm
    require(all(_close(x, y) for x, y in zip((bounds.x_min, bounds.x_max, bounds.y_min, bounds.y_max),
                                              (0, width, 0, height))),
            "The driving dimensions must span an origin-anchored positive-XY rectangle")
    require(len(bounds.coincident_links) == 5 and all(c.IsActive for c in sk.Constraints),
            "The native rectangle requires four active corner joints and one origin anchor")
    for dim, ends in ((bounds.width, ((0, 0), (width, 0))),
                      (bounds.height, ((width, 0), (width, height)))):
        a, b = _point(sk, dim.first, dim.first_pos), _point(sk, dim.second, dim.second_pos)
        require(all(_close(v, t) for v, t in zip((a.x, a.y, b.x, b.y), ends[0] + ends[1])),
                "The selected native sketch dimension must retain both of its directed endpoints")
    return bounds


def _check_feature(feature, sketch, *, permitted_properties=None):
    if feature.TypeId == "PartDesign::Pad":
        body = feature.getParentGeoFeatureGroup()
        origin_objects = (body, body.Origin, *body.Origin.OriginFeatures)
        require(all(not obj.ExpressionEngine for obj in origin_objects),
                "The native corner layout cannot preserve expressions on the Body or its origin")
        for obj in (*origin_objects, *body.Group):
            # FreeCAD exposes its internal PropDynamic status as integer 21. Transient
            # properties are excluded from FCStd persistence as well.
            extra = (permitted_properties or {}).get(obj.Name, ())
            custom = [p for p in obj.PropertiesList if p not in extra and 21 in obj.getPropertyStatus(p)
                      and "Transient" not in obj.getTypeOfProperty(p)]
            require(not custom, f"Unsupported custom properties on {obj.Label}: {', '.join(custom)}")
    linked, subs = feature.Profile
    require(linked == sketch and not subs and feature.Type == feature.Type2 == "Length"
            and not feature.Reversed and feature.Placement.isIdentity()
            and not feature.UseCustomVector and feature.AlongSketchNormal and not feature.ExpressionEngine
            and all(getattr(feature, k).Value == 0 for k in ("TaperAngle", "TaperAngle2", "Offset", "Offset2")),
            "Unsupported direction, profile link, taper or expression on the native corner feature")


@lru_cache(maxsize=1)
def _records():
    data = (TRIAL / RESOURCE).read_bytes()
    require(sha256(data).hexdigest() == CHECKSUM, "The bundled native corner records changed")
    with ZipFile(BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def write(doc, body, staged, same_solid, *, through_pocket=None):
    _check_leaf(staged.name)
    group = list(body.Group)
    if through_pocket is not None:
        require(len(group) == 5 and group[-2] == through_pocket and group[-1] == body.Tip
                and body.Tip.TypeId == "PartDesign::Mirrored" and body.Tip.BaseFeature == through_pocket,
                "The original Pocket must immediately precede its Mirror")
        group = group[:-1]
    stock, pad, outline, pocket = group
    require(list(doc.RootObjects) == [body] and (through_pocket is not None or body.Tip == pocket) and body.Placement.isIdentity()
            and pocket.BaseFeature == pad and pad.BaseFeature is None, "Expected one complete native corner feature stack")
    _check_feature(pad, stock)
    _check_feature(pocket, outline)
    pad_depths = (pad.Length.Value, pad.Length2.Value)
    stock_dims, cut_dims = _profile(stock), _profile(outline)
    labels = dict(zip(naming.FEATURES, [o.Label for o in group], strict=True))
    dimensions = {27: stock_dims.width.name or "D1", 28: stock_dims.height.name or "D2",
                  36: cut_dims.width.name or "D1", 37: cut_dims.height.name or "D2"}
    codec = _encoders()
    streams = dict(_records())
    naming.apply_labels(streams, labels, dimensions, codec["index"]["xml_stream"])
    streams["Header2"] = streams[naming.MODEL_HEADER]
    streams["swXmlContents/Features"] = codec["index"]["generate_index"](staged.name, configuration_reference="Part1")
    streams.update(_envelope(codec))
    native = codec["build"](dict(sorted(streams.items())))
    depths = (pocket.Length.Value, pocket.Length2.Value)
    definition = {"name": labels[44], "both_directions": True, "reverse": False}
    if pad_depths != (15., 15.):
        from .native_corner_stock_depth import resize_with_cut
        data = resize_with_cut(native, pocket={**definition, "depth": 5., "depth2": 12.},
                               before_stock_mm=(15., 15.), after_stock_mm=pad_depths,
                               after_cut_mm=depths, sketch_sizes_mm=(40., 40., 10., 10.))
    else:
        data = pocket_writer._rewrite(native, definition, *depths)
    sizes = (stock_dims.width.value_mm, stock_dims.height.value_mm, cut_dims.width.value_mm, cut_dims.height.value_mm)
    if sizes != (40., 40., 10., 10.):
        from .native_corner_pocket_resize import resize_archive
        data = resize_archive(data, before_mm=(40., 40., 10., 10.), after_mm=sizes, cut_depths_mm=depths,
                              stock_depths_mm=pad_depths)
    data = name_authored_bodies(data, (labels[44], labels[34]))
    with staged.open("xb") as stream:
        stream.write(data)
    tree = read_tree(str(staged))
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    cut = pocket_writer._candidate(tree)
    require(cut and [f["name"] for f in features] == list(labels.values())
            and _close(features[1]["depth"], pad_depths[0]) and _close(features[1]["depth2"], pad_depths[1])
            and _close(cut["depth"], depths[0]) and _close(cut["depth2"], depths[1])
            and same_solid(pocket if through_pocket is not None else body, staged),
            "The staged native feature tree or solid differs from the FreeCAD model")
