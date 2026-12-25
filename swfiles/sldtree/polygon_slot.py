"""Limited support for a saved XY four-sided or right-corner clipped stock with two horizontal spans."""
import math


def _same(p, q):
    return len(p) == len(q) == 3 and math.dist(p, q) < 1e-7


def _matches(edges, expected):
    remaining = list(expected)
    for owner, edge in edges:
        if edge['kind'] != 'line':
            return False
        hits = [item for item in remaining if owner == item[0] and any(
            _same(edge['start'], p) and _same(edge['end'], q)
            for p, q in (item[1:], item[:0:-1]))]
        if len(hits) != 1:
            return False
        remaining.remove(hits[0])
    return not remaining


def _perimeter(points):
    return [(None, p, q) for p, q in zip(points, points[1:] + points[:1])]


def _profile(sketch, corners):
    return (not sketch['relations'] and not any(s['construction'] for s in sketch['segments'])
            and _matches([(None, s) for s in sketch['segments']], _perimeter(corners)))


def _prism(points, height):
    edges = _perimeter(points)
    cross = [p[0]*q[1] - p[1]*q[0] for _, p, q in edges]
    area = sum(cross) / 2
    if not 0 < area < math.inf:
        raise ValueError('Invalid polygon area')
    center = [sum((p[i] + q[i])*k for (_, p, q), k in zip(edges, cross))/(6*area)
              for i in (0, 1)]
    return (points, height, area*height, (*center, height/2))


def verified_roster(payload, names, sketch, stock, errors):
    """Require both point-zero diagnostics and a separately decoded closed loop."""
    from . import legacy_markers as lm

    start, = [n.offset for n in names if n.value == sketch['name']]
    end, = [n.offset for n in names if n.value == stock['name']]
    group, = [g for g in lm._record_lists(payload) if start < g.first < end]
    if len(group.points) != 7 or len(group.curves) != 5 or group.curves[-1] >= end:
        return False
    expected = [
        dict(where=sketch['name'],
             error=f'framed-line at {off}: {role} point record 0 at {group.points[0]} is unread')
        for off, role in ((group.curves[0], 'start'), (group.curves[-1], 'end'))]
    if errors != expected:
        return False
    points = [lm._point_coordinates(payload, pos) for pos in group.points[:5]]
    if any(p is None for p in points) or not _profile(sketch['sketch'], points):
        return False
    for i, off in enumerate(group.curves):
        fields = lm._curve_fields(payload, off)
        if fields is None or (lm._u16(payload, fields), lm._u16(payload, fields+2)) != (i, (i+1)%5):
            return False
        line, warning = lm._emit_curve(payload, off, points)
        if warning or not line or line['kind'] != 'line' or line['construction']:
            return False
    return True


def prove(features, pairs, ids, *, clipped=False):
    """Use independently dimensioned spans. Do not assume matching side slopes."""
    a, stock, b, cut, cap, pad = features
    if any(f['type'] != 'ProfileFeature' for f in (a, b, cap)):
        return
    if any(f['type'] != 'Extrusion' or f['operation'] != 'join' or f['end'] != 'blind'
           or f['reverse'] or not 0 < f['depth'] < math.inf for f in (stock, pad)):
        return
    if (cut['type'] != 'Cut' or cut['operation'] != 'cut' or cut['end'] != 'through_all'
            or not cut['reverse'] or cap['parents'] or pad['parents'] != [cap['name'], cut['name']]
            or a['parents'] != ['Front Plane'] or b['parents'] != ['Front Plane']):
        return
    for f, z in ((a, 0), (b, 0), (cap, stock['depth'])):
        if f['sketch']['to_model'] != dict(origin=[0,0,z], rotation=[1,0,0,0,1,0,0,0,1], scale=1):
            return
    dims = a['sketch']['dimensions']
    if len(dims) != 6 or any(d['type'] != 2 for d in dims):
        return
    values = {d['name']: d['system_value']*1000 for d in dims}
    spans = [values['D%d@%s' % (i, a['name'])] for i in range(1,7)]
    if not all(math.isfinite(v) and v > 0 for v in spans):
        return
    if clipped:
        bottom, rise, top, height, x0, y0 = spans
        if not (height - rise > 1e-7 and abs(top - bottom) > 1e-7):
            return
        x1 = x0
    else:
        bottom, top, height, x0, y0, x1 = spans
    y, Y = -y0, height-y0
    bl, br = (-x0,y,0), (bottom-x0,y,0)
    tl, tr = (-x1,Y,0), (top-x1,Y,0)
    outside = [br, tr]
    if clipped:
        # D2 measures the surviving vertical segment on the longer span.
        # The saved stock loop and converted perimeter must agree independently.
        corner = (br[0], y+rise, 0) if bottom > top else (tr[0], Y-rise, 0)
        outside.insert(1, corner)
    if not _profile(a['sketch'], [bl, *outside, tl]):
        return
    slot = b['sketch']
    driver = slot['slot_driver']
    w, h, right, down = driver['dimensions']
    left = right-w
    if not (driver['name']=='Cx' and b['name']=='Sketch2' and abs(w-driver['width'])<1e-7
            and abs(right-driver['value']-w/2)<1e-7 and -down<y<0<Y<h-down
            and max(bl[0],tl[0])<left<0<right<min(br[0],tr[0])):
        return
    by_name = {'D%d@%s' % (i,b['name']): v for i,v in enumerate(driver['dimensions'],1)}
    if (len(slot['dimensions']) != 4 or {d['name'] for d in slot['dimensions']} != set(by_name)
            or not all(abs(float(d['text'])-by_name[d['name']])<1e-7 for d in slot['dimensions'])):
        return
    if not _profile(slot, [(left,-down,0),(right,-down,0),(right,h-down,0),(left,h-down,0)]):
        return
    stock_id, cut_id = ids
    if any(not g['construction'] for _,g in pairs):
        return
    edges = [(owner,g) for (owner,_,_),g in pairs]
    profiles = [[bl,(left,y,0),(left,Y,0),tl], [(right,y,0),*outside,(right,Y,0)]]
    candidates = []
    for i,points in enumerate(profiles):
        wall = 1 if i == 0 else len(points)-1
        expected = [(cut_id if j==wall else stock_id,p,q)
                    for j,(_,p,q) in enumerate(_perimeter(points))]
        if _matches(edges,expected) and _profile(cap['sketch'],points):
            candidates.append(i)
    if len(candidates) != 1:
        return
    return [_prism(points, stock['depth'] + (pad['depth'] if i==candidates[0] else 0))
            for i,points in enumerate(profiles)]


def require_shape(shape, expected):
    """Volume and a bounding box cannot distinguish a reflected sloping side."""
    solids = sorted(shape.Solids, key=lambda s: s.CenterOfMass.x)
    if len(solids)!=2 or len(expected)!=2 or len(shape.Faces)!=sum(len(s.Faces) for s in solids):
        raise ValueError('Expected exactly two polygon solids')
    for s,(points,height,volume,center) in zip(solids,expected):
        if (not s.isValid() or not abs(s.Volume-volume)<1e-6
                or not math.dist(tuple(s.CenterOfMass),center)<1e-6):
            raise ValueError('Polygon volume or centroid mismatch')
        vertices = [(p[0],p[1],z) for p in points for z in (0,height)]
        for vertex in s.Vertexes:
            hits = [v for v in vertices if _same(tuple(vertex.Point),v)]
            if len(hits)!=1:
                raise ValueError('Polygon slope or vertex mismatch')
            vertices.remove(hits[0])
        if vertices:
            raise ValueError('Incomplete polygon')
