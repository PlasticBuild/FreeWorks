"""Narrow reader for an inline pattern-surface record on a terminal sketch."""
import struct
from . import legacy_markers as lm, converted_curves as cc

TAG=b'moLPatternSurfIdRep_c'
HEADER=struct.pack('<4I',1,0,4,512)

def require(ok):
    if not ok:raise ValueError("unverified reference")

def decode(data,names,header):
    require(data.count(TAG)==1 and data.count(HEADER)==1)
    start=data.index(HEADER)+20
    a,b,z,magic,one,size=struct.unpack_from('<QQ4H',data,start)
    require(a==b!=0 and not z and (magic,one,size)==(65535,1,len(TAG)) and data.index(TAG)==start+24)
    pos=start+24+len(TAG)
    zero,owner,scope,pattern,stamp=struct.unpack_from('<3HII',data,pos)
    cls,pad,own2,scope2,seed,seed_stamp=struct.unpack_from('<4HII',data,pos+14)
    require(not zero and not pad and owner==own2 and owner&0x8000 and cls&0x8000)
    require(scope==scope2!=0 and stamp and seed_stamp and seed!=pattern)
    # Compare both saved feature stamps to independent owner records.
    # The record trailer changes on suppression or loss of an instance.
    for oid, expected in ((pattern, stamp), (seed, seed_stamp)):
        key = bytes.fromhex('0000000068420000') + struct.pack('<I', oid)
        require(header.count(key) == 1)
        recorded, = struct.unpack_from('<I', header, header.index(key) + len(key))
        require(recorded == expected)
    # Only this exact saved layout is supported. Do not interpret other trailers.
    a,b,c,instance,e=struct.unpack_from('<5I',data,pos+30)
    require((a,b,c,e)==(1,0xffffffff,0,0) and instance in (1,2,3))
    def name(num):
        record,=[n.value for n in names if n.object_id==num]
        return record
    return name(pattern),name(seed),instance

def annotate(tree,raw,names):
    if TAG not in raw or not tree.get('features'):return
    f=tree['features'][-1]
    # A terminal fillet must explicitly name the joined boss.
    # Never use the previous feature or a nearby circular edge as its owner.
    tail = f if f.get('type') == 'Fillet' else None
    from .archive import read_names
    from .selections import read_dressup_references
    raw_names = read_names(raw)
    records = [n for n in raw_names if n.object_id]
    tagged = set()
    for i, record in enumerate(records):
        end = records[i+1].offset if i+1 < len(records) else len(raw)
        if TAG in raw[record.offset:end]:
            tagged.add(record.value)

    # Count native references independently of the normalized feature list.
    # A filtered list can otherwise make a pair look like a single fillet.
    try:
        saved = read_dressup_references({}, raw_names, [], resolved=("pattern", raw))
    except (KeyError, ValueError, TypeError, IndexError, struct.error):
        saved = None
    after_tag = min((n.offset for n in records if n.value in tagged), default=len(raw))
    saved_rounds = [n for n in records if n.offset > after_tag
                    and (saved or {}).get(n.offset, {}).get("kind") == "fillet"]
    if tail or saved_rounds or saved is None:
        for row in tree['features']:
            if row.get('type') != 'ProfileFeature' or row.get('name') not in tagged:
                continue
            if isinstance(row.get('sketch'), dict):
                row['sketch'].pop('rim_proof', None)
                row['sketch']['rim_issue'] = True
        if not tail or not saved_rounds:
            return
        parents = tail.get('parents') or []
        owners = [o for o in tree['features'] if o.get('name') in parents]
        if len(parents) != 1 or len(owners) != 1:
            return
        f = owners[0]
        if f.get('type') != 'Extrusion' or f.get('operation') != 'join':
            return
    consumer=None
    if f.get('type')=='Extrusion' and f.get('operation')=='join':
        consumer=f
        profiles=[o for o in tree['features'] if o['name'] in f['parents'] and o.get('type')=='ProfileFeature']
        if len(profiles)!=1:return
        f=profiles[0]
    sk=f.get('sketch')
    if not sk or f.get('type')!='ProfileFeature':return
    try:
        # A filtered or duplicated caller table cannot establish ownership.
        # Inspect the raw name interval first so unrelated earlier tags stay local.
        owners=[n for n in raw_names if n.value==f['name'] and n.object_id]
        if len(owners)==1:
            target=owners[0]
            start=target.offset
            end=min((n.offset for n in raw_names if n.object_id and n.offset>start),default=len(raw))
            if TAG not in raw[start:end]:return
        sk.pop('rim_proof',None)
        sk['rim_issue']=True
        if tail:
            require(not tail.get('suppressed') and not consumer.get('suppressed'))
            require(sum(o['name']==tail['name'] for o in tree['features'])==1)
            # The two rounds can be separate siblings in the native tree.
            # A valid terminal parent cannot certify an earlier edge owner.
            rows = tree['features']
            after = rows[rows.index(consumer)+1:]
            rounds = [row for row in after if row.get('type') == 'Fillet']
            require(rounds and rounds[-1] is tail)
            require([row['name'] for row in rounds] == [n.value for n in saved_rounds])
            boss, = [n for n in records if n.value == consumer['name']]
            require([n.offset for n in records if n.offset > boss.offset]
                    == [n.offset for n in saved_rounds])
            for record in saved_rounds:
                refs = saved[record.offset]['references']
                require(refs and all(ref.get('owner_offset') == boss.offset
                                     and ref.get('producer_offsets') == [boss.offset]
                                     for ref in refs))
            if len(rounds) > 1:
                require(len(rounds) == 2)
                previous = -1
                for row in [consumer, *rounds]:
                    name = row['name']
                    require(not row.get('suppressed'))
                    require(sum(x['name'] == name for x in rows) == 1)
                    record, = [n for n in raw_names if n.object_id and n.value == name]
                    require(record.offset > previous)
                    previous = record.offset
                    require([n for n in names if n.value == name] == [record])
                    require(sum(n.object_id == record.object_id for n in raw_names) == 1)
                    require([n for n in names if n.object_id == record.object_id] == [record])
                    if row is not consumer:
                        require(row.get('parents') == [consumer['name']])
        require(len(owners)==1)
        supplied,=[n for n in names if n.value==f['name']]
        require(supplied==target)
        require(sum(n.object_id==target.object_id for n in raw_names)==1)
        require(sum(n.object_id==target.object_id for n in names)==1)
        require(sum(x['name']==f['name'] for x in tree['features'])==1)
        group,=[g for g in lm._record_lists(raw) if start<g.first<end]
        a,b,*extra=group.curves
        require(len(extra)==int(consumer is not None))
        require(a<b<end and lm._curve_fields(raw,a) is None and lm._curve_fields(raw,b) is not None)
        pattern,cut,instance=decode(raw[a:b],names,raw[:start])
        def owner(name):
            row,=[item for item in tree['features'] if item['name']==name]
            require(not row.get('suppressed'))
            return row
        pat=owner(pattern)
        require(pat['type']=='LPattern' and owner(cut)['type']=='Cut' and cut in pat['parents'])
        count=pat['D1TotalInstances']
        require(count in (4,5) and pat['D2TotalInstances']==1)
        pitch=pat['D1Spacing']
        require(0<pitch<1e6)
        circle=cc.converted_curve(raw,a,b,cc.class_tags(raw))
        if consumer:
            actual,outer=sk['segments']
            require(consumer['parents']==[f['name'],pattern] and not consumer.get('suppressed'))
            require(not f.get('suppressed') and consumer['end']=='blind' and not consumer['reverse'])
            require(count==4 and instance in (1,2) and not sk.get('relations'))
            diameter=annulus(raw,start,end,group,actual,outer,sk,f)
        else:
            actual,=sk['segments']
            require(not sk.get('dimensions') and not sk.get('relations'))
        require(not actual['construction'])
        require(circle['full_circle'] and actual['full_circle'] and circle['radius']>0)
        require(abs(actual['radius']-circle['radius'])<1e-7 and
                all(abs(x-y)<1e-7 for x,y in zip(actual['center'],circle['center'],strict=True)))
        # Establish direction from the explicitly owned cut profile. The
        # pitch is unsigned in the decoded pattern. Admit parallel XY sketches
        # in the same XY frame only, then cross-check the measured instance.
        seed_name,=owner(cut)['parents']
        seed=owner(seed_name)
        require(seed['type']=='ProfileFeature')
        profile=seed['sketch']
        hole,=profile['segments']
        require(hole['full_circle'] and not hole['construction'])
        require(abs(hole['radius']-circle['radius'])<1e-7)
        for sketch in (profile,sk):
            frame=sketch['to_model']
            require(frame['scale']==1 and list(frame['rotation'])==[1,0,0,0,1,0,0,0,1])
            require(list(frame['origin'][:2])==[0,0])
        x,y,z=hole['center']
        cx,cy,cz=circle['center']
        require(abs(z)<1e-7 and abs(cz)<1e-7)
        if count==4 and abs(y-cy)<1e-7:
            require(abs(y-cy)<1e-7 and abs(abs(cx-x)-instance*pitch)<1e-7)
            if cx<x:pitch=-pitch
            layout=()
            if consumer:
                if instance==1:
                    # Only reverse X is evidenced for second-instance bosses.
                    require(pitch<0)
                    layout=('annulus-reverse-second',diameter)
                else:
                    layout=('annulus',diameter)
        elif consumer:
            require(count==4 and instance==2 and abs(x-cx)<1e-7)
            require(abs(abs(cy-y)-instance*pitch)<1e-7)
            if cy<y:
                pitch=-pitch
                layout=('annulus-negative-y-third',diameter)
            else:
                layout=('annulus-positive-y-third',diameter)
        else:
            require(instance==3 and abs(x-cx)<1e-7 and abs(cy-y-instance*pitch)<1e-7)
            require(not consumer)
            # Include a schema label for newly proven Y rows. An old marker
            # with a silently edited count must not turn into a valid import.
            layout=('Y',count,'fourth-rim')
        if tail and len(rounds) == 2:
            paths = []
            for record in saved_rounds:
                ref, = saved[record.offset]['references']
                path, = ref['paths']
                require(len(path) == 4 and all(c['source'] == boss.object_id for c in path))
                paths.append([(c['source'], c['identity'], c['local_id']) for c in path])
            for row, path in zip(rounds, paths):
                row['rim_round_path'] = path
        sk['rim_proof']=(pattern,cut,list(circle['center']),circle['radius'],*layout,pitch,instance)
        del sk['rim_issue']
    except (KeyError,ValueError,IndexError,TypeError,struct.error):
        return


def annulus(raw,start,end,group,inner,outer,sk,feature):
    from . import stored_relations as sr
    # The external arc precedes two drawn arcs. Relations use zero-based
    # handles for this record list, including its external entry.
    records,_,lines,arcs=sr._sketch_records(raw,start,end)
    require(not lines and tuple(arcs)==group.curves)
    require([struct.unpack_from('<i',raw,p-4)[0] for p in arcs]==[1,2,3])
    relations=list(sr._HEADER.finditer(raw,start,end))
    require([(m[1][0],m[2][0]) for m in relations]==[(32,2),(10,2)])
    use,concentric=[sr._entities(raw,m.end(),2) for m in relations]
    tag=use[0][0]
    require(tag & 0x8000 and use==[(tag,0),(tag,1)])
    # Concentric is symmetric. EDIT28 records outer first and EDIT63 inner first.
    # Keep the directed converted-edge pair and exact two drawn handles.
    require(concentric in ([(tag,2),(tag,1)], [(tag,1),(tag,2)]))
    require(inner['index']==0 and outer['index']==1 and outer['full_circle'] and not outer['construction'])
    require(all(abs(x-y)<1e-7 for x,y in zip(inner['center'],outer['center'],strict=True)))
    dim,=sk['dimensions']
    require(feature['dimensions']==[dim] and dim['name'].endswith('@'+feature['name']))
    require(dim['type']==2 and dim['text'].startswith('<MOD-DIAM>'))
    diameter=dim['system_value']*1000
    require(outer['radius']>inner['radius'] and abs(2*outer['radius']-diameter)<1e-7)
    return diameter
