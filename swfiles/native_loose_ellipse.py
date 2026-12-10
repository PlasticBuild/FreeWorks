# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the solved geometry and original driving relation of a loose native ellipse."""
from hashlib import sha256
from math import hypot, isfinite
import re
from struct import unpack_from

from .native_body_position import HISTORY, PARTITION, codecs, require
from .native_loose_principal_planes import source_plane, world
from .native_loose_polyline import _DISPLAY, _EMPTY, _TOL, _captions, _geometry_caches, _write
from .native_obround_thumbnails import omit_stale_thumbnails
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


_LABEL = "Independent ellipse"
_STYLE = b"\xff\xfe\xff\x0a" + "CONTINUOUS".encode("utf-16le") + bytes.fromhex("a000000003000000")


_ATTACHMENTS = {
    "center-x": ("sgPntPntHorDist", 0, 3),
    "center-y": ("sgPntPntVertDist", 0, 3),
    "major-x": ("sgPntPntHorDist", 5, 3),
    "minor-y": ("sgPntPntVertDist", 6, 4),
    "major-distance": ("sgPntPntDist", 5, 3),
    "minor-distance": ("sgPntPntDist", 6, 4),
}


def _directions(points):
    cx, cy = points[0]
    px, py = points[3]
    qx, qy = points[4]
    major, minor = hypot(px-cx, py-cy), hypot(qx-cx, qy-cy)
    require(major > minor > 0, "Unmeasured ellipse radii")
    u = ((px-cx)/major, (py-cy)/major)
    v = (-u[1], u[0])
    require(abs(qx-cx-minor*v[0]) < _TOL and abs(qy-cy-minor*v[1]) < _TOL,
            "The native ellipse has an unmeasured handedness")
    return major, minor, u, v


def _length(mode, major, minor, u, v):
    if mode == "center-x":
        return major*u[0]
    if mode == "center-y":
        return major*u[1]
    if mode == "major-x":
        return 2*major*u[0]
    if mode == "minor-y":
        return 2*minor*v[1]
    return 2*(major if mode == "major-distance" else minor)


def _bounds(center, a, b, u, v):
    # A rotated ellipse reaches its coordinate extrema between its four apices.
    x, y = center
    dx, dy = hypot(a*u[0], b*v[0]), hypot(a*u[1], b*v[1])
    return ((x+dx, y+dy), (x-dx, y-dy))


def _ellipse(history, *, sketch_name=_LABEL, mode="center-x"):
    names = read_names(history)
    owners = {n.value:n for n in names if n.object_id is not None}
    require(sketch_name in owners and owners[sketch_name].object_id == 26
            and owners[sketch_name].offset == max(n.offset for n in owners.values()),
            "Expected the original terminal loose ellipse")
    start=owners[sketch_name].offset
    owned=history[start:]
    groups=_record_lists(owned)
    scalars=read_scalars(history,names,sw_version=17000)
    require(len(groups)==1 and len(groups[0].points)==7 and len(groups[0].curves)==1
            and len(scalars)==1 and scalars[0].object_id==27 and
            any(n.offset==scalars[0].name_offset and n.value=="D1" for n in names),
            "Expected one dimensioned full ellipse")
    table=groups[0]
    field=_curve_fields(owned,table.curves[0])
    require(field is not None and unpack_from("<2H",owned,field)==(2,2)
            and unpack_from("<5H",owned,field+20)==(0,3,4,5,6),
            "Unexpected ellipse reference points")
    positions=[]
    for point in table.points:
        at=_record_fields(owned,point)
        require(at is not None and unpack_from("<H",owned,at)[0]==0x1e,"Unrecognized ellipse point type")
        positions.append(start+at+2)
    points=tuple(unpack_from("<2d",history,pos) for pos in positions)
    d=scalars[0].offset
    cl={c:p for p,c in read_classes(history)}
    operands=tuple(unpack_from("<HHII",history,d+i) for i in (43,55))
    require(mode in _ATTACHMENTS, "Unsupported native ellipse dimension")
    relation, p0, p1 = _ATTACHMENTS[mode]
    ref = operands[0][0]
    require(start<cl.get("sgEllipseHandle",0)<cl.get(relation,0)<cl.get("moLengthParameter_c",0)<d
            and (cl.get("moDisplayDistanceDim_c"),cl.get("moSkDimHandleValG2_c"))==(d+125,d+709)
            and unpack_from("<II",history,d+31)==(1,2) and
            ref in ((0x80a7,0x80a9) if mode=="major-x" else (0x80a7,))
            and operands==((ref,p0,0xffffffff,0),(ref,p1,0xffffffff,0)),
            "The native ellipse dimension has other center-to-apex or full-axis attachments")
    if mode not in ("center-x","center-y"):
        require(all(unpack_from("<I", history, position-49)[0] == int(i in (p0, p1))
                    for i, position in enumerate(positions)), "The native ellipse point incidence disagrees with D1")
    x,y=points[0]
    major,minor,u,v=_directions(points)
    require(scalars[0].value>0 and abs(_length(mode,major,minor,u,v)-scalars[0].value)<_TOL and points[1]==(0.,0.),
            "The ellipse geometry and source driver disagree")
    require(all(abs(points[i][j]+points[k][j]-2*points[0][j]) < _TOL
                for i,k in ((3,5),(4,6)) for j in (0,1)), "Unmeasured ellipse apices")
    if mode in ("center-x","center-y"):
        component=0 if mode=="center-x" else 1
        require(abs(u[component]-1)<_TOL and abs(u[1-component])<_TOL,"Unmeasured center-to-apex orientation")
    dx,dy=points[2][0]-x,points[2][1]-y
    phase=((dx*u[0]+dy*u[1])/major,(dx*v[0]+dy*v[1])/minor)
    require(abs(hypot(*phase)-1)<1e-10,"Native ellipse seam is not on the curve")
    return owners,positions,points,d,scalars[0].value,major,minor,phase


def _geometry(streams, *, center_mm, major_mm, minor_mm, dimension_mm, label, fresh=False,
              mode="center-x", axis=(1.,0.), role="XY_Plane"):
    """Apply the ellipse roster and display primitive without touching its container or bounds."""
    history=bytearray(streams[HISTORY])
    owners,positions,points,d,old,major,minor,phase=_ellipse(history, sketch_name=label, mode=mode)
    cx,cy=tuple(v/1000 for v in center_mm)
    a,b,value=(v/1000 for v in (major_mm,minor_mm,dimension_mm))
    u=tuple(axis)
    require(len(u)==2 and all(isfinite(n) for n in (cx,cy,a,b,value,*u)) and abs(hypot(*u)-1)<2e-14
            and a>b>0, "Expected two finite principal radii and a unit major axis")
    v=(-u[1],u[0])
    require(value>0 and abs(_length(mode,a,b,u,v)-value)<_TOL, "The solved ellipse disagrees with its selected driving length")
    require(mode!="center-x" or (abs(u[0]-1)<_TOL and abs(u[1])<_TOL and (fresh or abs(cy-points[0][1])<_TOL)),
            "Expected the solved horizontal ellipse and original ordinate")
    require(mode!="center-y" or (abs(u[1]-1)<_TOL and abs(u[0])<_TOL and (fresh or abs(cx-points[0][0])<_TOL)),
            "Expected the solved vertical ellipse and original abscissa")
    def at(s,t):
        return cx+a*u[0]*s+b*v[0]*t, cy+a*u[1]*s+b*v[1]*t
    target=((cx,cy),points[1],at(*phase),at(1,0),at(0,1),at(-1,0),at(0,-1))
    for pos,p,n in zip(positions,points,target,strict=True):
        _write(history,pos,p,n)
    for delta in (0,1144,1168):
        _write(history,d+delta,(old,),(value,))
    _,p0,p1=_ATTACHMENTS[mode]
    for delta,i in ((926,p0),(950,p0),(974,p1),(998,p1)):
        _write(history,d+delta,(*points[i],0.),(*target[i],0.))
    _,_,old_u,old_v=_directions(points)
    if mode.endswith("-distance"):
        before,after=(old_u,u) if mode=="major-distance" else (old_v,v)
        _write(history,d+1064,(*before,0.),(*after,0.))
        normal=unpack_from("<3d",history,d+870)
        sign=1 if normal[0]*before[1]-normal[1]*before[0] >= 0 else -1
        _write(history,d+870,(sign*before[1],-sign*before[0],0.),(sign*after[1],-sign*after[0],0.))
    display=bytearray(streams[_DISPLAY])
    matches=list(re.finditer(re.escape(_STYLE),display))
    require(len(matches)==1,"Expected one displayed full ellipse")
    pos=matches[0].end()
    for delta,i in ((0,2),(24,2),(48,0),(144,0)):
        _write(display,pos+delta,world(role,points[i]),world(role,target[i]))
    _write(display,pos+72,(*world(role,old_u),*world(role,old_v)),(*world(role,u),*world(role,v)))
    _write(display,pos+120,(major,minor),(a,b))
    return history,display,owners,old,_bounds(points[0],major,minor,old_u,old_v),_bounds((cx,cy),a,b,u,v)


def rewrite_archive(source_bytes, *, center_mm, major_mm, minor_mm, dimension_mm, sketch_name=_LABEL,
                    mode="center-x", axis=(1.,0.), role="XY_Plane"):
    """Serialize the solved counterclockwise ellipse and retain its original dimension and attachments."""
    codec,_=codecs()
    archive=codec["parse_archive"](source_bytes)
    streams={k:s.expanded for k,s in archive.streams.items()}
    require(sum(k.endswith("-ResolvedFeatures") for k in streams)==1 and
            sha256(streams[PARTITION]).hexdigest()==_EMPTY,"Expected the measured zero-body ellipse part")
    if role!="XY_Plane":
        require(role==source_plane(streams[HISTORY]) and mode in ("center-x","center-y"),"Unmeasured native ellipse datum or dimension")
    history,display,owners,old,bounds,target_bounds=_geometry(
        streams,center_mm=center_mm,major_mm=major_mm,minor_mm=minor_mm,dimension_mm=dimension_mm,label=sketch_name,
        mode=mode,axis=axis,role=role)
    changes=_geometry_caches(streams,history,owners,display,bounds,target_bounds,source_role=role,target_role=role)
    changes.update(_captions(streams, old, dimension_mm / 1000, sketch_name=sketch_name))
    written=codec["rewrite_archive"](archive,changes,relocate=True)
    return omit_stale_thumbnails(codec,codec["parse_archive"](written))


