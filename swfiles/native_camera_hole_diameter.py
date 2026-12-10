# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the native equal-hole diameter in the constrained camera board sketch."""
from decimal import Decimal, ROUND_HALF_UP
from math import atan2, cos, isfinite, sin, sqrt
import re
from struct import pack_into, unpack_from

from . import native_body_position as native
from .native_body_position import require
from .native_camera_pad_geometry import _source_profiles
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_rect_pad_2018 import read_hash_rows
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


def _radii(x, y):
    return sqrt(x*x + y*y)


def _rewrite_history(history, sketch, new, version):
    names = read_names(history)
    owner, pad = [n for n in names if n.object_id in (26, 69)]
    require((owner.value, pad.value) == ("Sketch2", "Boss-Extrude1"), "Foreign camera sketch or Pad")
    values = read_scalars(history, names, sw_version=version)
    driver, = [s for s in values if s.object_id == 53 and owner.offset < s.offset < pad.offset]
    old = driver.value
    require(any(n.offset == driver.name_offset and n.value == "D6" for n in names)
            and abs(old*1000-sketch["native_camera_board"][-1]) < 1e-12,
            "D6 no longer drives the original camera profile")
    owned = history[owner.offset:pad.offset]
    rows, = _record_lists(owned)
    require(len(rows.points)==15 and len(rows.curves)==14, "Camera profile contours changed")
    updated = bytearray(history)
    pack_into("<d", updated, driver.offset, new)
    display, = [off for off, kind in read_classes(history)
                if kind == "moSkDimHandleRadial_c" and owner.offset < off < pad.offset]
    offset = 206 if version == 11000 else 222
    for delta in (offset, offset+258):
        require(unpack_from("<d",history,display+delta)[0] == old, "Invalid D6 displayed diameter")
        pack_into("<d",updated,display+delta,new)
    holes = []
    for curve, center, rim in zip(rows.curves[10:], (4,8,5,7), (9,12,13,14)):
        fields = _curve_fields(owned, curve)
        require(fields is not None and unpack_from("<HH",owned,fields)==(rim,rim)
                and unpack_from("<H",owned,fields+20)[0]==center, "Wrong camera circle or seam owner")
        center_at, rim_at = (_record_fields(owned, rows.points[i])+2 for i in (center,rim))
        cx, cy = unpack_from("<2d",owned,center_at)
        x, y = unpack_from("<2d",owned,rim_at)
        actual = _radii(x-cx,y-cy)
        require(abs(2*actual-old) < 1e-14, "The D6 sketch rim disagrees with its driver")
        angle = atan2(y-cy,x-cx)
        xx, yy = cx + new/2*cos(angle), cy + new/2*sin(angle)
        pack_into("<2d",updated,owner.offset+rim_at,xx,yy)
        holes.append(((cx,-cy),actual,_radii(xx-cx,yy-cy)))
    return bytes(updated), holes


def _keywords(data, config, old, new, *, name=b"D6"):
    head = b'<Sketch id="26" Name="Sketch2" Dissectable="true">'
    require(data.count(head)==1, "Ambiguous camera sketch keyword")
    start = data.index(head)+len(head)
    stop = data.index(b"</Sketch>",start)
    require(name in (b"D3",b"D4",b"D6"),"Unknown camera dimension keyword")
    prefix = b'&lt;MOD-DIAM&gt;' if name==b"D6" else b''
    match, = re.finditer(b'<Dimension Name="'+name+b'">'+prefix+rb'([0-9.]+)</Dimension>',data[start:stop])
    unit, places = _length_format(config, read_classes(config))
    quantum = Decimal(1).scaleb(-places)
    require(abs(float(match[1])-old/unit)<=float(quantum)/2+1e-12, "Stale camera hole diameter keyword")
    written = Decimal(str(new/unit)).quantize(quantum,rounding=ROUND_HALF_UP)
    a,b = match.span(1)
    return data[:start+a]+format(written.normalize(),"f").encode("ascii")+data[start+b:]


def changes(streams, plane, old_depth, new_depth, sketch, version, new_diameter):
    from .native_camera_pad_records import changes as pad_changes
    from .native_camera_pad_geometry import resize_holes
    result = pad_changes(streams,plane,old_depth,new_depth,sketch,version)
    if old_depth == new_depth:
        # SOLIDWORKS can persist the same box rounded one ULP differently. Keep
        # the complete original Pad metadata when the only edit is in Sketch2.
        result = {key:streams[key] for key in result}
    dims = sketch["native_camera_board"]
    _source_profiles({"native_camera_board":[*dims[:-1],new_diameter*1000]})
    history, holes = _rewrite_history(result[native.HISTORY],sketch,new_diameter,version)
    result[native.HISTORY] = history
    stored, = [d.value for d in read_scalars(history,read_names(history),sw_version=version) if d.object_id==64]
    result[native.PARTITION] = resize_holes(result[native.PARTITION],sketch,stored,holes)
    old = dims[-1]/1000
    result[native.KEYWORDS] = _keywords(result[native.KEYWORDS],streams[native.CONFIG],old,new_diameter)
    if version == 17000:
        database = result[PMI]
        row, = [row for _,row in read_hash_rows(database) if b"D6@Sketch2" in row]
        offset = caption_offset(row,b"D6@Sketch2",b"<MOD-DIAM><DIM>",b"Diameter",
                                reference_owner=b"<objID=36>",object_id=36)
        require(database.count(row)==1 and abs(unpack_from(">d",row,offset)[0]-old)<1e-15,
                "Invalid camera D6 PMI row")
        updated = bytearray(database)
        pack_into(">d",updated,database.index(row)+offset,new_diameter)
        result[PMI] = bytes(updated)
    return result


def projection(sketch):
    """Fingerprint the actual drivers and every geometric property except the four equal radii."""
    driver, = [(i,c) for i,c in enumerate(sketch.Constraints) if c.Name=="D6"]
    i, constraint = driver
    require(sketch.FullyConstrained and sketch.GeometryCount==14 and constraint.Type=="Diameter"
            and constraint.First==13 and sketch.getDriving(i), "Original camera D6 is missing")
    diameter = sketch.getDatum(i).Value
    require(isfinite(diameter) and diameter>0, "Invalid camera-hole diameter")

    def normalize(root):
        circles = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/Circle")
        require(len(circles)==4, "Camera sketch must retain four equal circles")
        for circle in circles:
            require(abs(2*float(circle.attrib["Radius"])-diameter)<1e-9,
                    "A camera hole radius changed independently")
            circle.set("Radius","1")
        dim, = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain[@Name='D6']")
        require(dim.get("IsDriving")=="1" and abs(float(dim.attrib["Value"])-diameter)<1e-9,
                "Camera D6 is missing from the saved constraint graph")
        dim.set("Value","2")
    return normalize
