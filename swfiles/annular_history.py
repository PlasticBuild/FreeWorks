"""Resolve two successive rounds of one proven annular pattern boss."""
import math


def require(condition):
    if not condition:
        raise ValueError("Unverified annular fillet history")


def _surfaces(graph, keys):
    from .fwedges import _key
    found = {}
    for node in graph.nodes.values():
        if node.name != "ATTRIBUTE":
            continue
        identifier = graph[node["definition"]]["identifier"]
        if graph[identifier]["string"] != "FACE_ID_2001":
            continue
        field = next(x for x in node["fields"] if x)
        key = (_key(tuple(graph[field]["values"])) or (None,))[0]     # (source, stamp, local id), class of the name
        if key in keys:
            require(key not in found)
            found[key] = graph[graph[node["owner"]]["surface"]]
    require(set(found) == keys)
    return found


def resolve(paths, graph, proof):
    require(len(paths) == 2 and len({c[:2] for p in paths for c in p}) == 1)
    keys = {c for p in paths for c in p}
    require(len(keys) == 3)
    faces = _surfaces(graph, keys)
    x, y, _ = proof[2]
    expected = sorted((proof[3], proof[5] / 2))
    result = []
    for path in paths:
        a, b, c, d = path
        require(b == c == d)
        plane, cylinder = sorted((faces[a], faces[b]), key=lambda s: s.name, reverse=True)
        require(plane.name == "PLANE" and cylinder.name == "CYLINDER")
        require(abs(abs(cylinder["axis"][2]) - 1) < 1e-8)
        require(abs(abs(plane["normal"][2]) - 1) < 1e-8)
        z = plane["pvec"][2] * 1000
        radius = cylinder["radius"] * 1000
        require(math.isfinite(z) and math.isfinite(radius) and radius > 0)
        require(all(abs(v * 1000 - q) < 1e-6 for v, q in zip(cylinder["pvec"][:2], (x, y))))
        result.append((x, y, z, radius))
    require(abs(result[0][2] - result[1][2]) < 1e-6)
    require(all(abs(r - q) < 1e-6 for r, q in zip(sorted(t[3] for t in result), expected)))
    return result


def annotate(tree, streams):
    pair = [f for f in tree["features"] if "rim_round_path" in f]
    if not pair:
        return
    from .sw2fc import partition, xt
    tree["rim_history_unresolved"] = True
    try:
        proof, = [s["sketch"]["rim_proof"] for s in tree["features"]
                  if (s.get("sketch") or {}).get("rim_proof") and s["sketch"]["rim_proof"][4] == "annulus"]
        part, = [row for row in partition.candidates(streams)
                 if row[0].endswith("-Partition") and row[2] == "partition"]
        geometry = resolve([f["rim_round_path"] for f in pair], xt.parse(part[3], binary=True), proof)
        for f, circle in zip(pair, geometry):
            f["rim_round_circle"] = circle
        del tree["rim_history_unresolved"]
    except (KeyError, IndexError, StopIteration, ValueError, TypeError, AttributeError):
        return


def select(shape, circle):
    import Part
    x, y, z, radius = circle
    matches = []
    for i, edge in enumerate(shape.Edges, 1):
        curve = edge.Curve
        if not isinstance(curve, Part.Circle) or not edge.isClosed():
            continue
        if (abs(abs(curve.Axis.z)-1) < 1e-8 and abs(curve.Radius-radius) < 1e-6
                and all(abs(u-v) < 1e-6 for u,v in zip((curve.Center.x, curve.Center.y, curve.Center.z), (x,y,z)))):
            matches.append("Edge%d" % i)
    edge, = matches
    return edge


def verify(tree, builder):
    rows = [f for f in tree["features"] if "rim_round_path" in f]
    if not rows:
        return
    require(len(rows) == 2)
    previous = builder.made[rows[0]["parents"][0]]
    for row in rows:
        feature = builder.made[row["name"]]
        require(feature.TypeId == "PartDesign::Fillet" and feature.Base[0] == previous)
        require(list(feature.Base[1]) == [select(previous.Shape, row["rim_round_circle"])])
        require(abs(feature.Radius.Value - row["radius"]) < 1e-9)
        previous = feature
    require(builder.body.Tip == previous)
