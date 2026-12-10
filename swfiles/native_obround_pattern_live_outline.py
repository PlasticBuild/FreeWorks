# SPDX-License-Identifier: LGPL-2.1-or-later
"""Match the native obround's stock sketch to its independently persisted FreeCAD curves."""
from io import BytesIO
from math import dist
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from .native_body_position import require
from .native_obround_pattern_outline_state import capture, points_mm


def measured(sketch):
    rows=[(i,c) for i,c in enumerate(sketch.Constraints) if c.Type=="Distance"]
    require(len(rows)==1,"The stock sketch needs its named lower-rail dimension")
    number, constraint=rows[0]
    require(sketch.GeometryCount==5 and len(sketch.Constraints)==7 and sketch.getDriving(number)
            and constraint.First==constraint.Second and (constraint.FirstPos,constraint.SecondPos)==(1,2),
            "The obround span must drive the lower rail's two ends")
    with ZipFile(BytesIO(sketch.dumpContent())) as content:
        source=capture(fromstring(content.read("Persistence.xml")),constraint.Name)
    top,right,left,_,bottom=sketch.Geometry
    points=tuple(tuple(p) for p in (bottom.StartPoint,bottom.EndPoint,right.Center,top.StartPoint,top.EndPoint,left.Center))
    require(all(dist(a,b)<1e-9 for a,b in zip(points,points_mm(source),strict=True))
            and dist(right.StartPoint,bottom.EndPoint)<1e-9 and dist(right.EndPoint,top.StartPoint)<1e-9
            and dist(left.StartPoint,top.EndPoint)<1e-9 and dist(left.EndPoint,bottom.StartPoint)<1e-9,
            "The persisted and live stock contour disagree")
    return source, points, sketch.getDatum(number).Value
