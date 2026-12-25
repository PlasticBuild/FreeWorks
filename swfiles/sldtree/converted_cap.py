"""2024 split cap profiles with model-edge references and stored curve backups."""
import struct

from . import converted_curves as cc
from . import legacy_markers as lm

_HEADER = struct.pack('<4I', 1, 0, 4, 512)


def _producer(raw):
    # This record layout stores the first surface producer just after two
    # equal namespace values and a zero word. Its class tags vary by file.
    if raw.count(_HEADER) != 1:
        raise ValueError('missing or ambiguous edge reference')
    pos = raw.index(_HEADER)
    ns, repeat, zero, surface, reserved, owner, scope, feature, stamp = struct.unpack_from(
        '<QQ5H2I', raw, pos + 20)
    if not ns or ns != repeat or zero or reserved or not (surface & owner & 0x8000):
        raise ValueError('unknown edge namespace or producer class')
    if not scope or not feature or not stamp:
        raise ValueError('incomplete edge identity')
    return feature, stamp, scope


def _records(payload, group):
    tags = cc.class_tags(payload)
    if len(group.curves) % 2:
        raise ValueError('partial conversion')
    count=0
    for start, end in zip(group.curves, group.curves[1:]):
        if lm._curve_fields(payload,start) is not None:
            continue
        count+=1
        identity = _producer(payload[start:end])
        curve = cc.converted_curve(payload,start,end,tags)
        if curve is None:
            raise ValueError('missing backed up geometry')
        yield identity, curve
    if count*2 != len(group.curves) or lm._curve_fields(payload,group.curves[-1]) is None:
        raise ValueError('external and local counts differ')


def _same(a,b):
    def close(u,v):
        return len(u)==len(v)==3 and all(abs(x-y)<1e-6 for x,y in zip(u,v))
    if a['kind'] != b['kind'] or a['kind'] not in ('line','arc'):
        return False
    if a['kind']=='arc' and (not close(a['center'],b['center']) or
                            abs(a['radius']-b['radius'])>=1e-6 or a['direction']!=b['direction']):
        return False
    return close(a['start'],b['start']) and close(a['end'],b['end'])


def _bind(features, profile, sk, pairs, names):
    ids = {}
    scopes = set()
    for (obj, stamp, scope), curve in pairs:
        if ids.setdefault(obj,stamp) != stamp:
            raise ValueError('conflicting producer stamps')
        scopes.add(scope)
    if len(scopes)!=1 or len(ids)!=2:
        return
    owners = []
    for obj in ids:
        name, = [n.value for n in names if n.object_id==obj]
        parent, = [f for f in features if f['name']==name]
        owners.append(parent)
    cut, = [f for f in owners if f['type']=='Cut' and f.get('end')=='through_all']
    stock, = [f for f in owners if f.get('operation')=='join']
    joins = [f for f in features if profile['name'] in f.get('parents',())]
    join, = joins
    if (join.get('operation')!='join' or join.get('end')!='blind' or
            any(f.get('suppressed') for f in (stock,cut,profile,join)) or
            not features.index(stock)<features.index(cut)<features.index(profile)<features.index(join)):
        return
    if len(join['parents'])!=2 or join['parents'][0]!=profile['name']:
        return
    base, = [f for f in features if f['name']==join['parents'][1]]
    if base!=cut and not (base.get('operation')=='join' and cut['name'] in base['parents']
                          and features.index(cut)<features.index(base)<features.index(profile)):
        return
    segments = sk['segments']
    if len(pairs)!=len(segments) or sk.get('dimensions') or sk.get('relations'):
        return
    matched = []
    for seg in segments:
        if seg.get('construction'):
            return
        index, = [i for i,(_,curve) in enumerate(pairs) if _same(curve,seg)]
        matched.append(index)
    if len(set(matched)) != len(pairs):
        return
    sk['converted_cap_source']=cut['name']
    del sk['converted_cap_issue']


def _annotate(tree,payload,names,*,verified_stock=False):
    features=tree['features']
    if (tree.get('errors') and not verified_stock) or b'moCompEdge_c' not in payload or b'moEdgeRef_c' not in payload:
        return
    groups=lm._record_lists(payload)
    offsets=sorted(n.offset for n in names if any(f['name']==n.value for f in features))
    for f in features:
        if f.get('type')!='ProfileFeature' or not f.get('sketch'):
            continue
        sk=f['sketch']
        try:
            start, = [n.offset for n in names if n.value==f['name']]
            end=min(i for i in offsets if i>start)
            group, = [g for g in groups if start<g.first<end]
            if not any(_HEADER in payload[a:b] for a,b in zip(group.curves,group.curves[1:])):
                continue
            sk['converted_cap_issue']='unresolved converted edges'
            _bind(features,f,sk,list(_records(payload,group)),names)
        except (IndexError,KeyError,ValueError,TypeError,struct.error):
            continue

def _stock_rectangle(profile, errors):
    """Accept only the two observed point-zero warnings on a complete centered rectangle."""
    import re
    if errors:
        if len(errors) != 2 or any(e.get('where') != profile['name'] for e in errors):
            return False
        warnings = [re.fullmatch(r'framed-line at ([0-9]+): start point record 0 at ([0-9]+) is unread',
                                 e.get('error', '')) for e in errors]
        if not all(warnings) or warnings[0][2] != warnings[1][2] or warnings[0][1] == warnings[1][1]:
            return False
    sk = profile['sketch']
    if profile['parents'] != ['Front Plane'] or sk['to_model'] != {
            'origin':[0,0,0], 'rotation':[1,0,0,0,1,0,0,0,1], 'scale':1}:
        return False
    dims = sk['dimensions']
    if len(dims) != 4 or len(sk['segments']) != 4:
        return False
    values = {row['name']: row['system_value'] * 1000 for row in dims}
    width, height, x, y = [values['D%d@%s' % (i, profile['name'])] for i in range(1,5)]
    if not (x>0 and y>0 and abs(2*x-width)<1e-7 and abs(2*y-height)<1e-7):
        return False
    corners = [(a,b,0) for a in (-x,x) for b in (-y,y)]
    expected = {frozenset((p,q)) for p in corners for q in corners
                if p != q and (p[0]==q[0] or p[1]==q[1])}
    actual = {frozenset((tuple(s['start']),tuple(s['end']))) for s in sk['segments']
              if s['kind']=='line' and not s.get('construction')}
    return actual == expected


def _slot_edges(pairs, stock_sk, stock, slot, profile, stock_id, cut_id):
    """Prove all four sides of one raised rectangle, including the slot-facing wall."""
    import math

    proof = slot['sketch']['slot_driver']
    cx, width = proof['value'], proof['width']
    w, height, right, down = proof['dimensions']
    points = [edge['start'] for edge in stock_sk['sketch']['segments']]
    x, y = abs(points[0][0]), abs(points[0][1])
    depth = stock['depth']
    if not all(math.isfinite(v) for v in (cx, width, w, height, right, down, x, y, depth)):
        return False
    if width <= 0 or abs(width - w) > 1e-7 or abs(right - cx - width / 2) > 1e-7:
        return False
    left = right - width
    if not (-x < left < right < x and down > y and height - down > y and depth > 0):
        return False
    if profile['sketch']['to_model'] != {
            'rotation': [1,0,0,0,1,0,0,0,1], 'origin': [0,0,depth], 'scale': 1}:
        return False

    def same_point(a, b):
        return len(a) == 3 and all(abs(u - v) < 1e-6 for u, v in zip(a, b))

    def matches(outer, wall):
        lower, upper = (wall, -y, 0), (wall, y, 0)
        far_lower, far_upper = (outer, -y, 0), (outer, y, 0)
        expected = [(cut_id, lower, upper), (stock_id, far_lower, far_upper),
                    (stock_id, lower, far_lower), (stock_id, upper, far_upper)]
        seen = set()
        for identity, curve in pairs:
            a, b = curve['start'], curve['end']
            hits = [i for i, (owner, p, q) in enumerate(expected)
                    if identity[0] == owner and
                    ((same_point(a, p) and same_point(b, q)) or
                     (same_point(a, q) and same_point(b, p)))]
            if len(hits) != 1 or hits[0] in seen:
                return False
            seen.add(hits[0])
        return len(seen) == 4

    return matches(-x, left) != matches(x, right)


def _slot_identities(payload, names, features, pairs, repeats_by_owner=(9,3)):
    # Only the observed two-variable slot layout is supported. The repeated
    # stamps inside an edge group alone cannot identify the source document.
    def entry(feature):
        item, = [n for n in names if n.value == feature['name']]
        return item

    stock_sk, stock, slot, cut, profile = map(entry, features)
    positions = [n.offset for n in (stock_sk, stock, slot, cut, profile)]
    if positions != sorted(set(positions)):
        return False
    header = payload[:stock_sk.offset]
    for producer, following, repeats in ((stock, slot, repeats_by_owner[0]), (cut, profile, repeats_by_owner[1])):
        oid = producer.object_id
        stamp_scope, = {(stamp, scope) for (owner, stamp, scope), _ in pairs if owner == oid}
        stamp, scope = stamp_scope
        key = bytes.fromhex('0000000068420000') + struct.pack('<I', oid)
        if header.count(key) != 1:
            return False
        pos = header.index(key) + len(key)
        recorded, tag, reserved, flag = struct.unpack_from('<IHHI', header, pos)
        if recorded != stamp or not tag & 0x8000 or reserved or flag != 1:
            return False
        # Independently require the scoped references in the producer's own
        # record before the converted sketch. Reject partial or conflicting sets.
        block = payload[producer.offset:following.offset]
        scoped = struct.pack('<HI', scope, oid)
        identity = scoped + struct.pack('<I', stamp)
        if block.count(scoped) != repeats or block.count(identity) != repeats:
            return False
    return True


def _curved_slot(stock_sk, stock, slot, cut, profile, pad, pairs, ids):
    """Single circular stock, through-slot and one converted circular segment."""
    import math

    def frame(z):
        return dict(origin=[0, 0, z], rotation=[1,0,0,0,1,0,0,0,1], scale=1)

    def near(p, q):
        return len(p) == len(q) == 3 and math.dist(p, q) < 1e-7

    if any(f['type'] != 'ProfileFeature' for f in (stock_sk, slot, profile)):
        return False
    if any(f['parents'] != ['Front Plane'] or f['sketch']['to_model'] != frame(0)
           for f in (stock_sk, slot)):
        return False
    if any(f['type'] != 'Extrusion' or f['operation'] != 'join' or f['end'] != 'blind'
           or f['reverse'] or not 0 < f['depth'] < math.inf for f in (stock, pad)):
        return False
    if (cut['type'] != 'Cut' or cut['end'] != 'through_all' or not cut['reverse']
            or cut['operation'] != 'cut' or profile['parents']
            or profile['sketch']['to_model'] != frame(stock['depth'])
            or pad['parents'] != [profile['name'], cut['name']]):
        return False
    circle, = stock_sk['sketch']['segments']
    dim, = stock_sk['sketch']['dimensions']
    r = circle['radius']
    if (circle['kind'] != 'arc' or circle['construction'] or not circle['full_circle']
            or not near(circle['center'], [0,0,0]) or not 0 < r < math.inf
            or dim['name'] != 'D1@' + stock_sk['name'] or dim['type'] != 2
            or not abs(dim['system_value'] * 1000 - 2*r) < 1e-7):
        return False
    sk = slot['sketch']
    driver = sk['slot_driver']
    width, height, right, down = driver['dimensions']
    left = right - width
    if (driver['name'] != 'Cx' or slot['name'] != 'Sketch2'
            or not abs(width - driver['width']) < 1e-7
            or not abs(driver['value'] + width/2 - right) < 1e-7
            or not -r < left < right < r or not (down > r and height-down > r)
            or sk['relations'] or stock_sk['sketch']['relations']):
        return False
    expected = {'D%d@%s' % (k,slot['name']): v for k,v in enumerate(driver['dimensions'],1)}
    if len(sk['dimensions']) != 4 or {d['name'] for d in sk['dimensions']} != set(expected):
        return False
    if not all(abs(float(d['text']) - expected[d['name']]) < 1e-7 for d in sk['dimensions']):
        return False
    corners = [(x,y,0) for x in (left,right) for y in (-down,height-down)]
    sides = [(a,b) for i,a in enumerate(corners) for b in corners[i+1:] if a[0]==b[0] or a[1]==b[1]]
    for edge in sk['segments']:
        if edge['kind'] != 'line' or edge['construction']:
            return False
        side, = [s for s in sides if any(near(edge['start'],a) and near(edge['end'],b)
                                       for a,b in (s,s[::-1]))]
        sides.remove(side)
    if sides:
        return False
    (wall_id,line),(rim_id,arc) = pairs
    if ([rim_id[0],wall_id[0]] != ids or rim_id[2] != wall_id[2]
            or line['kind'] != 'line' or arc['kind'] != 'arc'
            or arc['full_circle'] or arc['direction'] != 1
            or not near(arc['center'], [0,0,0]) or not abs(arc['radius']-r)<1e-7):
        return False
    # The chord can cross the diameter. Use the oriented arc, not the sign of X.
    right_side = arc['start'][1] < 0
    x = right if right_side else left
    y = math.sqrt(r*r-x*x)
    start = [x, -y if right_side else y, 0]
    end = [x, -start[1], 0]
    if not near(arc['start'],start) or not near(arc['end'],end):
        return False
    if not any(near(line['start'],a) and near(line['end'],b) for a,b in ((start,end),(end,start))):
        return False
    local = profile['sketch']['segments']
    return (len(local)==2 and not any(g.get('full_circle') for g in local)
            and all(g['construction'] and sum(_same(g,s) for s in local)==1 for _,g in pairs))


def annotate(tree,payload,names):
    features = tree['features']
    drivers = [f for f in features if 'width' in (f.get('sketch') or {}).get('slot_driver', {})]
    if not drivers:
        return _annotate(tree,payload,names)
    # The new two-variable layout requires an explicit cut and verified stock
    # edge producers. Never discard diagnostics or guess from face positions.
    for driver in drivers:
        driver['sketch']['slot_driver'].pop('verified_cap',None)
        driver['sketch']['slot_driver'].pop('polygon_prisms',None)
    try:
        driver, = drivers
        stock_sk, stock, slot, cut, profile, pad = [f for f in features if f['type']!='RefPlane']
        if slot is not driver or any(f.get('suppressed') for f in features):
            return
        if stock['parents'] != [stock_sk['name']] or cut['parents'] != [slot['name']]:
            return
        curved = len(stock_sk['sketch']['segments']) == 1
        polygon = not curved and len(stock_sk['sketch'].get('dimensions', ())) == 6
        clipped = polygon and len(stock_sk['sketch']['segments']) == 5
        if clipped:
            from .polygon_slot import verified_roster
            if not verified_roster(payload, names, stock_sk, stock, tree.get('errors')):
                return
        elif (curved or polygon) and tree.get('errors'):
            return
        if not (curved or polygon) and not _stock_rectangle(stock_sk,tree.get('errors')):
            return
        sk = profile['sketch']
        if sk.get('converted_cap_source') or sk.get('converted_cap_issue'):
            return
        start, = [n.offset for n in names if n.value==profile['name']]
        end, = [n.offset for n in names if n.value==pad['name']]
        group, = [g for g in lm._record_lists(payload) if start<g.first<end]
        pairs = list(_records(payload,group))
        producers = [identity[0] for identity,curve in pairs]
        producer_ids = []
        if clipped:
            if len(pairs) not in (4, 5):
                return
            stock_edges = len(pairs) - 1
        else:
            stock_edges = 1 if curved else 3
        for feature,count in ((stock,stock_edges),(cut,1)):
            oid, = [n.object_id for n in names if n.value==feature['name']]
            producer_ids.append(oid)
            if not oid or producers.count(oid)!=count:
                return
        if curved:
            if not _curved_slot(stock_sk,stock,slot,cut,profile,pad,pairs,producer_ids):
                return
        elif len(pairs)!=stock_edges+1 or any(curve['kind']!='line' for identity,curve in pairs):
            return
        repeats = (11,3) if clipped else ((3,5) if curved else (9,3))
        if not _slot_identities(payload, names, (stock_sk, stock, slot, cut, profile), pairs, repeats):
            return
        if polygon:
            from .polygon_slot import prove
            prisms = prove((stock_sk,stock,slot,cut,profile,pad),pairs,producer_ids,clipped=clipped)
            if prisms is None:
                return
        elif not curved and not _slot_edges(pairs, stock_sk, stock, slot, profile, *producer_ids):
            return
        _annotate(tree,payload,names,verified_stock=True)
        if sk.get('converted_cap_source')==cut['name'] and not sk.get('converted_cap_issue'):
            if polygon:
                driver['sketch']['slot_driver']['polygon_prisms'] = prisms
            driver['sketch']['slot_driver']['verified_cap']=True
    except (IndexError,KeyError,ValueError,TypeError,OverflowError,struct.error):
        return
