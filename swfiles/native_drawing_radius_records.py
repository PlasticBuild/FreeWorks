# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and update the measured linked-radius native drawing records."""

from math import hypot, isclose, isfinite
from pathlib import Path
from struct import pack_into, unpack_from

from .native_drawing_diameter import codec, depth_codec


DEFINITION = 'Contents/Definition'
DISPLAY = 'Contents/DisplayLists'
PMI = 'Contents/PMISemanticDataDB'
HEADER = 'Header2'
RADIAL = b'moDisplayRadialDim_c'
TOP_LABEL = 'FreeWorks-Top01'
FRONT_LABEL = 'Fresh Front'
PADDING = .0042
PMI_RD1 = (
    b'\xa7cadText\xa3RD1\xa8dimItems\x91\x87\xa5class\xaaDimSemData\xaadimSubType\xa8Diameter'
    b'\xa7isBasic\xc2\xacisInspection\xc2\xafisReferenceOnly\xc2\xacvalPrecision\x02\xa5value\xcb'
)
PMI_OWNER = (
    b'\xa7dimText\xaf<MOD-DIAM><DIM>\xa7dimType\x00\xa8iDString\xaa<objID=14>'
    b'\xadinstanceCount\x01\xacsupressState\xc2'
)


def near(a,b):
    return isclose(a,b,abs_tol=2e-13,rel_tol=0)


def require(condition,reason):
    if not condition:
        raise ValueError(reason)


def diameter_annotation_slot(data, ordinal, diameter, *, owner_id=None):
    name = f"RD{ordinal}".encode("ascii")
    marker = PMI_RD1.replace(b"\xa3RD1", bytes((0xA0 | len(name),)) + name, 1)
    require(data.count(marker) == 1, f"The drawing needs one native RD{ordinal} diameter record")
    slot = data.index(marker) + len(marker)
    native_owner = ordinal + 13 if owner_id is None else owner_id
    owner = PMI_OWNER.replace(b"=14>", f"={native_owner}>".encode("ascii"), 1)
    require(data.startswith(owner, slot + 8) and near(unpack_from(">d", data, slot)[0], diameter),
            f"The drawing PMI no longer reports its owned RD{ordinal} diameter")
    return slot


def radius_annotation_slot(data, radius, *, ordinal=1, owner_id=None):
    require(len(data) == 12288 and data.startswith(b"unqlite\xdb|'\x12"),
            "The drawing needs its native diameter database")
    return diameter_annotation_slot(data, ordinal, 2 * radius, owner_id=owner_id)


def edit_pmi(data,previous,updated):
    slot = radius_annotation_slot(data,previous)
    changed = bytearray(data)
    pack_into('>d',changed,slot,2*updated)
    result = bytes(changed)
    require(radius_annotation_slot(result,updated)==slot,'The edited native RD1 diameter did not reopen')
    return result


def inspect_annotation(streams,radius_mm):
    diameter = codec()
    definition,display,pmi = (diameter['stream_bytes'](streams,name) for name in (DEFINITION,DISPLAY,PMI))
    radius = radius_mm/1000
    drawn = 2*radius
    diameter['check_sheet'](streams,definition)
    anchor = diameter['unique'](definition,RADIAL)
    markers = ((b'moRefDimHandle_c',578),(b'moRefDim1E_c',1534),(b'moDimBackupDef_c',2962),(b'moCenterMark',3737))
    require(definition[anchor-6:anchor]==bytes.fromhex('ff ff 01 00 14 00') and all(
        definition.startswith(marker,anchor+relative) for marker,relative in markers),
        'Unexpected linked diameter dimension and center-mark records')
    x,y,z = unpack_from('<3d',definition,anchor+440)
    position = diameter['position']((x,y))
    require(position.distance>drawn+.012 and near(z,diameter['Z']) and all(
        near(unpack_from('<d',definition,anchor+at)[0],drawn) for at in (1609,2424,2682,2982)),
        'The native diameter attachment disagrees with the linked radius or annotation location')
    ux,uy,side,ratio,half_gap = unpack_from('<5d',definition,anchor+2384)
    direction = (*position.direction,0.)
    # Native radius changes slide RD1 along its own leader and preserve the
    # original placement ratio against the R10 paper radius.
    require(diameter['matches']((ux,uy,side),direction)
            and near(half_gap,(position.distance-drawn)/2) and near(ratio,1+2*half_gap/.020)
            and diameter['matches'](unpack_from('<3d',definition,anchor+2578),direction),
            'The native reference diameter no longer has its measured direction and leader')
    label = formatted_diameter(radius)
    check_label(definition,anchor+3032,' <MOD-DIAM>'+label+' ')
    check_label(display,4740,label+' ')
    require(near(unpack_from('<d',definition,anchor+18913)[0],float(label)),
            'The cached native diameter value differs from RD1')
    for at,local in arrow_points(drawn).items():
        point = diameter['world_point'](diameter['CENTER'],position.direction,local)
        require(diameter['matches'](unpack_from('<3d',display,at),(*point,z)),
                'The cached native diameter arrow no longer meets the projected circle')
    for at in diameter['LABEL_POINTS']:
        px,py,pz = unpack_from('<3d',display,at)
        local = diameter['local_point'](position.xy,position.direction,(px,py))
        require(near(pz,z) and max(map(abs,local))<.012,'The native diameter label left its annotation anchor')
    radius_annotation_slot(pmi,radius)
    return anchor,position


def read_annotation(streams,radius_mm):
    """Return the typed native RD1 annotation's paper coordinates in millimetres."""
    _,position = inspect_annotation(streams,radius_mm)
    return tuple(value*1000 for value in position.xy)


def formatted_diameter(radius):
    return f'{2*radius/.0254:.2f}'


def wide(text):
    return b'\xff\xfe\xff'+bytes((len(text),))+text.encode('utf-16-le')


def check_label(data,at,label):
    require(data.startswith(wide(label),at),'Unexpected native RD1 display text record')


def replace_label(data,at,old,new):
    check_label(data,at,old)
    before,after = map(wide,(old,new))
    require(len(before)==len(after),'This native diameter label requires constant-width display text')
    data[at:at+len(before)] = after


def arrow_points(drawn):
    return {at:(x+drawn-.020 if x>0 else x-(drawn-.020),y)
            for at,(x,y) in codec()['ARROW_POINTS'].items()}


def set_field(data,at,previous,updated):
    require(near(unpack_from('<d',data,at)[0],previous),f'Unexpected drawing radius geometry at byte {at}')
    pack_into('<d',data,at,updated)


def set_fields(data,offsets,previous,updated):
    for at in offsets:
        set_field(data,at,previous,updated)


def projection_layout(streams,front,radius):
    require(front==FRONT_LABEL,'Expected the measured named native Front view')
    diameter = codec()
    projection = depth_codec()['FORMAT']
    definition,display = (diameter['stream_bytes'](streams,name) for name in (DEFINITION,DISPLAY))
    front_axis = diameter['unique'](definition,diameter['FRONT_LABEL'])
    view, = projection['read'](definition,[front,TOP_LABEL]).values()
    start = view.label_at-27
    x,y = unpack_from('<2d',definition,start+1454)
    left,low,right,high = view.bounds
    depth = (high-low)/2
    picture = projection['view_display'](display,view,paper_center=(x,y))
    require(view.label==TOP_LABEL and view.mode==projection['TOP'] and view.parent==183 and view.kind_tag==(7,1)
            and view.transform_at==start+3665 and view.bounds_at==start+4606 and near(view.transform.scale,2.)
            and near(x,diameter['CENTER'][0]) and near(left,x-2*radius) and near(right,x+2*radius)
            and near(high-y,.015) and .012-1e-13<=depth<=.018+1e-13 and picture.center_at==6598
            and near(picture.outline[0],left-PADDING) and near(picture.outline[2],right+PADDING),
            'Unexpected parent-aligned Top projection in the radius drawing')
    return front_axis,start,picture.center_at,depth,high


def sheet_fields(data,at,old,new,top):
    d = codec()
    x,y = d['CENTER']

    def values(radius):
        foot = y-2*radius-PADDING
        half_width = 2*radius+PADDING
        return ((foot+top)/2,x+half_width,x-half_width,foot,hypot(2*half_width,top-foot)/2)

    for ofs,a,b in zip((0,16,40,48,64),values(old),values(new),strict=True):
        set_field(data,at+ofs,a,b)


def dimensions_definition(data,anchor,old,new,position):
    d = codec()
    delta = 2*(new-old)
    for offset,current,unit in zip((440,448),position.xy,position.direction,strict=True):
        set_field(data,anchor+offset,current,current+unit*delta)
    set_fields(data,[anchor+at for at in (1609,2424,2682,2982)],2*old,2*new)
    label_before,label_after = map(formatted_diameter,(old,new))
    replace_label(data,anchor+3032,' <MOD-DIAM>'+label_before+' ',' <MOD-DIAM>'+label_after+' ')
    set_field(data,anchor+18913,float(label_before),float(label_after))
    local = unpack_from('<2d',data,anchor+3833)
    require(near(hypot(*local),old) and all(value<0 for value in local),
            'Unexpected anchored model attachment on the diameter rim')
    for at in (3833,4481,4630):
        for i,value in enumerate(local):
            set_field(data,anchor+at+8*i,value,value*new/old)
    for at in (3857,4574,4606):
        for i,(value,center) in enumerate(zip(local,d['CENTER'],strict=True)):
            set_field(data,anchor+at+8*i,center+2*value,center+2*value*new/old)
    set_fields(data,(anchor+7110,anchor+7528),old+.0025,new+.0025)
    set_fields(data,(anchor+7252,anchor+7386),-old-.0025,-new-.0025)


def dimensions_display(data,old,new,position):
    d = codec()
    delta = 2*(new-old)
    for at in d['LABEL_POINTS']:
        point = unpack_from('<2d',data,at)
        for i,(coordinate,unit) in enumerate(zip(point,position.direction,strict=True)):
            pack_into('<d',data,at+8*i,coordinate+unit*delta)
    for at,local in arrow_points(2*new).items():
        pack_into('<2d',data,at,*d['world_point'](d['CENTER'],position.direction,local))
    replace_label(data,4740,formatted_diameter(old)+' ',formatted_diameter(new)+' ')


def project_bounds(data,offsets,previous,updated):
    for at,old,new in zip(offsets,previous,updated,strict=True):
        set_field(data,at,old,new)


def patch(streams,front,old_radius_mm,new_radius_mm):
    require(all(isfinite(value) and 9<=value<=12.5 for value in (old_radius_mm,new_radius_mm))
            and not near(old_radius_mm,new_radius_mm), 'Choose a different cylinder radius between 9 and 12.5 mm')
    old,new = old_radius_mm/1000,new_radius_mm/1000
    d = codec()
    anchor,position = inspect_annotation(streams,old_radius_mm)
    front_axis,top_start,display_top,depth,top_high = projection_layout(streams,front,old)
    definition,display,header = (bytearray(d['stream_bytes'](streams,name)) for name in (DEFINITION,DISPLAY,HEADER))
    shift = anchor-9740
    require(abs(shift)<1024 and front_axis==18871+shift and top_start==18893+shift
            and len(definition)==48459+shift and len(display)==7134 and len(header)==2663+shift,
            'Unexpected native linked-radius drawing stream lengths')
    dimensions_definition(definition,anchor,old,new,position)
    dimensions_display(display,old,new,position)
    sheet_fields(definition,2564+shift,old,new,top_high+PADDING)
    sheet_fields(header,2511+shift,old,new,top_high+PADDING)

    positive = (anchor+1101,anchor+1109,anchor+3240,anchor+3264,anchor+4385,anchor+4409,anchor+5079,
                front_axis-386,front_axis-378,top_start+710,top_start+718,top_start+4294,top_start+4302)
    negative = (anchor+1125,anchor+1133,front_axis-362,front_axis-354,
                top_start+734,top_start+742,top_start+4318,top_start+4326)
    diagonals = (anchor+1149,front_axis-338,top_start+758,top_start+4342)
    set_fields(definition,positive,old,new)
    set_fields(definition,negative,-old,-new)
    set_fields(display,(6056,6064,6757,6765),old,new)
    set_fields(display,(6080,6088,6781,6789),-old,-new)
    before,after = (hypot(value,value,depth/2) for value in (old,new))
    set_fields(definition,diagonals,before,after)
    set_fields(display,(6104,6805),before,after)

    cx,cy = d['CENTER']
    for margin,definition_xs,display_xs in (
        (0.,(top_start+4014,top_start+4030,top_start+4606,top_start+4622),
         (display_top+69,display_top+85)),
        (PADDING,(top_start+3982,top_start+3998),(display_top+37,display_top+53)),
    ):
        for group,data in ((definition_xs,definition),(display_xs,display)):
            set_fields(data,group[::2],cx-2*old-margin,cx-2*new-margin)
            set_fields(data,group[1::2],cx+2*old+margin,cx+2*new+margin)
    for margin,site1,site2 in ((0.,front_axis-624,front_axis-74),(PADDING,front_axis-656,None)):
        def bounds(radius):
            span = 2*radius+margin
            return cx-span,cy-span,cx+span,cy+span

        before,after = bounds(old),bounds(new)
        for site in (site1,site2):
            if site is not None:
                project_bounds(definition,range(site,site+32,8),before,after)
        site = 5966 if margin==0 else 5934
        project_bounds(display,range(site,site+32,8),before,after)
    for at,origin,direction in ((5674,cy,1),(5723,cx,-1),(5788,cy,-1),(5837,cx,1)):
        set_field(display,at,origin+direction*(2*old+.005),origin+direction*(2*new+.005))

    replacements = {DEFINITION:bytes(definition),DISPLAY:bytes(display),HEADER:bytes(header),
                    PMI:edit_pmi(d['stream_bytes'](streams,PMI),old,new)}
    check = {**streams,**replacements}
    inspect_annotation(check,new_radius_mm)
    projection_layout(check,front,new)
    return replacements


def patch_depth(streams,front,radius_mm,old_depth_mm,new_depth_mm):
    """Change the original Top span while preserving the linked radius and attachment."""
    old,new = old_depth_mm/1000,new_depth_mm/1000
    require(all(isfinite(value) and .012-1e-13<=value<=.018+1e-13 for value in (old,new)) and not near(old,new),
            'Choose a different linked Pad depth from 12 to 18 mm')
    radius = radius_mm/1000
    d = codec()
    radial,_ = inspect_annotation(streams,radius_mm)
    axis,start,picture,actual,_ = projection_layout(streams,front,radius)
    require(near(actual,old),'The native Top projection disagrees with the original linked Pad depth')
    source = {name:d['stream_bytes'](streams,name) for name in (DEFINITION,DISPLAY)}
    reference = .015
    upper = unpack_from('<d',source[DEFINITION],start+1462)[0]+reference
    live_old,live_new = 2*old-reference,2*new-reference
    diag_old,diag_new = hypot(radius,radius,old/2),hypot(radius,radius,new/2)
    low_old,low_new = upper-2*old,upper-2*new
    fields = {
        DEFINITION: (
            ((radial+1117,radial+3849,radial+4497,radial+4646,axis-370,start+726,start+4310),old,new),
            ((radial+1093,axis-394,start+702,start+4286),old/2,new/2),
            ((radial+3873,radial+4590,radial+4622),live_old,live_new),
            ((radial+4473,radial+5071),live_old/2,live_new/2),
            ((radial+1149,axis-338,start+758,start+4342),diag_old,diag_new),
            ((start+3990,),low_old-PADDING,low_new-PADDING),
            ((start+4022,start+4614),low_old,low_new),
        ),
        DISPLAY: (
            ((6072,6773),old,new),((6048,6749),old/2,new/2),((6104,6805),diag_old,diag_new),
            ((picture+45,),low_old-PADDING,low_new-PADDING),((picture+77,),low_old,low_new),
        ),
    }
    changed = {}
    for name,format_fields in fields.items():
        data = bytearray(source[name])
        for positions,before,after in format_fields:
            set_fields(data,positions,before,after)
        changed[name] = bytes(data)
    check = {**streams,**changed}
    require(near(projection_layout(check,front,radius)[3],new),'The saved Top projection has the wrong Pad depth')
    inspect_annotation(check,radius_mm)
    return changed


def write(source,target,front,old_radius_mm,new_radius_mm,*,old_depth_mm=None,new_depth_mm=None):
    """Write the updated drawing to a new path with preserved native model link."""
    source,target = map(Path,(source,target))
    require(source.resolve()!=target.resolve() and not target.exists() and
            source.suffix.casefold()==target.suffix.casefold()=='.slddrw','Choose a new native drawing filename')
    require((old_depth_mm is None)==(new_depth_mm is None),'Provide both previous and updated linked Pad depths')
    archive_api = depth_codec()['ARCHIVE']
    archive = archive_api['read_archive'](source)
    edits = {}
    if new_depth_mm is not None and not near(old_depth_mm,new_depth_mm):
        edits.update(patch_depth(archive.streams,front,old_radius_mm,old_depth_mm,new_depth_mm))
    if not near(old_radius_mm,new_radius_mm):
        edits.update(patch({**archive.streams,**edits},front,old_radius_mm,new_radius_mm))
    require(edits,'Choose a different linked cylinder radius or Pad depth')
    data = archive_api['rewrite_archive'](archive,edits,relocate=True)
    checked = archive_api['parse_archive'](data)
    require({name:row.expanded for name,row in checked.streams.items()}==
            {name:edits.get(name,row.expanded) for name,row in archive.streams.items()},
            'The edited native drawing streams failed exact readback')
    require(source.read_bytes()==archive.data,'The source drawing changed during Save As')
    with target.open('xb') as destination:
        destination.write(data)
