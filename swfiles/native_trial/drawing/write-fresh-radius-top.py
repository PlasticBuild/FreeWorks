# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a fresh native A4 Front and Top drawing of a linked cylinder."""

from argparse import ArgumentParser
from dataclasses import replace
from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


HERE = Path(__file__).resolve().parent
DEFAULT_GENERATOR = HERE.parent/'cylinder_core/drawing-native-records/front-top/write-cylinder-top-control.py'
DEFINITION = 'Contents/Definition'
DISPLAY = 'Contents/DisplayLists'
HEADER = 'Header2'
MARK = b'moDisplayCenterMarkSym_c'
FRONT_AXIS = '*Front'.encode('utf-16-le')
FRONT = 'Fresh Front'
SHEET = 'Fresh A4'
CORNER = (.1605,.1055)
MARGIN = .0042
VIEW_SHIFT = .015
SOURCE_RADIUS = .010
SOURCE_DEPTH = .015


def near(a,b):
    return isclose(a,b,abs_tol=2e-13,rel_tol=0)


def require(condition,reason):
    if not condition:
        raise ValueError(reason)


def guarded(data,at,previous,updated):
    values = unpack_from(f'<{len(previous)}d',data,at)
    require(all(near(a,b) for a,b in zip(values,previous,strict=True)),
            f'Unexpected fresh linked geometry at byte {at}: {values}')
    pack_into(f'<{len(updated)}d',data,at,*updated)


def bbox(radius,depth):
    return depth/2,radius,radius,depth,-radius,-radius,0.,hypot(radius,radius,depth/2)


def front_bounds(radius,margin):
    x,y = CORNER
    span = 2*radius+margin
    return x-span,y-span,x+span,y+span


def top_bounds(radius,depth,top_y,margin):
    x = CORNER[0]
    span = 2*radius+margin
    upper = top_y+VIEW_SHIFT
    return x-span,upper-2*depth-margin,x+span,upper+margin


def union_bounds(radius,depth,top_y):
    foreground = front_bounds(radius,MARGIN)
    top = top_bounds(radius,depth,top_y,MARGIN)
    x0,y0,x1,y1 = min(foreground[0],top[0]),min(foreground[1],top[1]),max(foreground[2],top[2]),max(foreground[3],top[3])
    return (x1+x0)/2,(y1+y0)/2,x1,y1,x0,y0,hypot(x1-x0,y1-y0)/2


def retarget_mark(definition,mark,front,radius,depth):
    sketch_type = b'moFromSktEntSurfIdRep_c'
    require(definition.count(sketch_type,mark,front)==1,'Expected the center mark to bind its native sketch surface')
    # The model path is counted inside moFR before this reference. Later
    # operands move with the sketch-surface class, not with the display head.
    shift = definition.index(sketch_type,mark,front)-(mark+991)
    require(abs(shift)<2048 and shift%2==0,'Unrecognized native center mark owner displacement')
    local = unpack_from('<2d',definition,mark+238)
    require(near(hypot(*local),SOURCE_RADIUS) and all(point<0 for point in local),
            'The fresh center mark must refer to the qualified cylinder rim')
    updated_local = tuple(value*radius/SOURCE_RADIUS for value in local)
    paper = tuple(point+2*value for point,value in zip(CORNER,local,strict=True))
    updated_paper = tuple(point+2*value for point,value in zip(CORNER,updated_local,strict=True))
    for at in (238,1359+shift,1508+shift):
        guarded(definition,mark+at,(*local,SOURCE_DEPTH),(*updated_local,depth))
    for at in (262,1452+shift,1484+shift):
        guarded(definition,mark+at,(*paper,2*SOURCE_DEPTH-VIEW_SHIFT),(*updated_paper,2*depth-VIEW_SHIFT))
    for at in (1263,1287,1957):
        guarded(definition,mark+at+shift,(SOURCE_RADIUS,),(radius,))
    for at,sign in ((3988,1),(4130,-1),(4264,-1),(4406,1)):
        guarded(definition,mark+at+shift,(sign*(SOURCE_RADIUS+.0025),),(sign*(radius+.0025),))
    for at in (1351,1949):
        guarded(definition,mark+at+shift,(SOURCE_DEPTH/2,),(depth/2,))


def retarget_streams(streams,fmt,radius,depth,top_y,front=FRONT):
    require(all(map(isfinite,(radius,depth,top_y))) and .009<=radius<=.0125 and .012<=depth<=.018
            and CORNER[1]<top_y<=.210-VIEW_SHIFT-MARGIN,
            'Expected a measured Front/Top cylinder and an aligned Top view inside A4')
    definition,display,header = (bytearray(streams[key]) for key in (DEFINITION,DISPLAY,HEADER))
    mark = fmt['unique'](definition,MARK)
    axis = fmt['unique'](definition,FRONT_AXIS)
    node = fmt['unique'](definition,b'moNodeName_c')
    child, = fmt['read'](definition,[front,'FreeWorks-Top01']).values()
    top_start = child.label_at-27
    paper = unpack_from('<2d',definition,top_start+1454)
    projected = fmt['view_display'](display,child,paper_center=paper)
    require(definition.count(b'moDisplayRadialDim_c')==0 and mark<axis<top_start
            and axis+22==top_start and child.mode==fmt['TOP'] and child.parent==183
            and child.kind_tag==(7,1) and child.transform_at==top_start+3665
            and child.bounds_at==top_start+4606 and near(child.transform.scale,2)
            and near(paper[0],CORNER[0]) and near(paper[1],top_y)
            and near(child.transform.origin[1],top_y+VIEW_SHIFT),
            'Unexpected Front view, center mark, or parent-aligned Top record layout')
    front_display = projected.center_at-701
    guarded(display,front_display,CORNER,CORNER)
    retarget_mark(definition,mark,axis,radius,depth)

    for at in (mark-427,axis-394,top_start+702,top_start+4286):
        guarded(definition,at,bbox(SOURCE_RADIUS,SOURCE_DEPTH),bbox(radius,depth))
    for at in (front_display+151,projected.center_at+151):
        guarded(display,at,bbox(SOURCE_RADIUS,SOURCE_DEPTH),bbox(radius,depth))
    for margin,sites in ((MARGIN,(axis-656,)),(0.,(axis-624,axis-74))):
        previous,updated = front_bounds(SOURCE_RADIUS,margin),front_bounds(radius,margin)
        for at in sites:
            guarded(definition,at,previous,updated)
        guarded(display,front_display+(37 if margin else 69),previous,updated)
    for margin,relative,display_offset in ((MARGIN,3982,37),(0.,4014,69)):
        before = top_bounds(SOURCE_RADIUS,SOURCE_DEPTH,top_y,margin)
        after = top_bounds(radius,depth,top_y,margin)
        guarded(definition,top_start+relative,before,after)
        guarded(display,projected.center_at+display_offset,before,after)
    new_bounds = top_bounds(radius,depth,top_y,0.)
    updated = replace(child,bounds=new_bounds)
    require(all(near(a,b) for a,b in zip(child.bounds,top_bounds(SOURCE_RADIUS,SOURCE_DEPTH,top_y,0.),strict=True)),
            'The original Top bounding box does not belong to the typed generated cylinder')
    updated.write(definition)

    for relative,before,after in zip((-174,-166,-150,-142,-126,-118,-102),
                                     union_bounds(SOURCE_RADIUS,SOURCE_DEPTH,top_y),
                                     union_bounds(radius,depth,top_y),strict=True):
        guarded(definition,node+relative,(before,),(after,))
        guarded(header,node+relative-53,(before,),(after,))
    actual, = fmt['read'](definition,[front,'FreeWorks-Top01']).values()
    require(actual==updated,'The fresh Top projection failed exact readback')
    fmt['view_display'](display,actual,paper_center=paper)
    return {**streams,DEFINITION:bytes(definition),DISPLAY:bytes(display),HEADER:bytes(header)}


def generated_streams(output,model,radius_mm,depth_mm,top_y_mm,*,generator=DEFAULT_GENERATOR,reference_directory=None,
                      sheet=SHEET,front=FRONT):
    family = run_path(str(generator))
    right = family['RIGHT_WRITER']
    if front == family['TOP_NAME']:
        raise ValueError('Give Front and Top separate native names')
    identifiers = right['identity'](output,model,sheet=sheet,view=front,reference_directory=reference_directory)
    identifiers['right'] = family['TOP_NAME']
    identifiers['right_bucket'] = identifiers['right_alias']+'@'+family['TOP_NAME']
    streams = right['make_streams'](identifiers)
    family['top_streams'](streams,front,top_y_mm/1000)
    result = retarget_streams(streams,family['FORMAT'],radius_mm/1000,depth_mm/1000,top_y_mm/1000,front)
    return result,right['FRONT']['EMPTY']


def write(output,model,radius_mm,depth_mm,top_y_mm=167.875,*,generator=DEFAULT_GENERATOR,reference_directory=None,
          sheet=SHEET,front=FRONT):
    output,model = map(Path,(output,model))
    streams,codec = generated_streams(output,model,radius_mm,depth_mm,top_y_mm,
                                     generator=generator,reference_directory=reference_directory,sheet=sheet,front=front)
    drawing = codec['NATIVE']['build'](streams)
    reopened = codec['ARCHIVE']['parse_archive'](drawing)
    require({name:entry.expanded for name,entry in reopened.streams.items()}==streams,
            'The freshly authored native drawing failed exact stream readback')
    with output.open('xb') as destination:
        destination.write(drawing)
    return sha256(drawing).hexdigest()


if __name__=='__main__':
    parser = ArgumentParser(description=__doc__)
    for name in ('output','model'):
        parser.add_argument(name,type=Path)
    for name in ('radius_mm','depth_mm'):
        parser.add_argument(name,type=float)
    parser.add_argument('--top-y-mm',type=float,default=167.875)
    args = parser.parse_args()
    print(write(**vars(args)),args.output)
