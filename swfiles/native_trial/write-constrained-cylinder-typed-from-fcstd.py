# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a centered cylinder from FCStd using a retained native scaffold.

The Parasolid body is re-encoded from typed fields. The native feature
history is still based on the exact accepted constrained-cylinder scaffold.
"""
from hashlib import sha256
import math
from pathlib import Path
import runpy
import struct
import sys
import zlib
import FreeCAD as App

GEOMETRY = "Contents/Config-0-Partition"
FEATURES = "Contents/Config-0-ResolvedFeatures"
SCAFFOLD = "e56547e6571f485b9170d2cd1312cb783f95f19c37f98748881d1580645e2e02"

def f64(data, endian, at, old, new):
    assert math.isclose(struct.unpack_from(endian+"d", data, at)[0],old,rel_tol=1e-13)
    struct.pack_into(endian+"d", data, at,new)

def rewrite(api, graph_api, xt, scaffold, radius_mm, depth_mm):
    base = api["read_archive"](scaffold)
    if sha256(base.data).hexdigest() != SCAFFOLD:
        raise ValueError("Unrecognized cylinder scaffold")
    radius, depth = radius_mm/1000, depth_mm/1000
    feature = bytearray(base.streams[FEATURES].expanded)
    assert struct.unpack_from("<2d",feature,6118) == (0,0)
    x,y = struct.unpack_from("<2d",feature,6260)
    assert math.isclose(math.hypot(x,y),.010)
    struct.pack_into("<2d",feature,6260,x*radius/.010,y*radius/.010)
    for pos in (7056,8092,8326,8350,11555,11579): f64(feature,"<",pos,.010,radius)
    f64(feature,"<",11752,-.010,-radius)
    for pos in (11524,11595,12083,12107): f64(feature,"<",pos,.015,depth)
    wrapper = bytearray(base.streams[GEOMETRY].expanded)
    expected, packed_len = struct.unpack_from("<II", wrapper, 20)
    reader = zlib.decompressobj()
    solid = reader.decompress(wrapper[28:28+packed_len], expected + 1)
    if not reader.eof or reader.unused_data or len(solid) != expected:
        raise ValueError("scaffold geometry compression record is invalid")
    solid = graph_api["resize_cylinder"](xt, solid, radius, depth, expected_before=(.010, .015))
    packed = zlib.compress(solid,9)
    if len(packed)>packed_len:
        raise ValueError("Geometry block does not fit the reserved slot")
    wrapper[28:28+packed_len] = packed.ljust(packed_len,b"\0")
    struct.pack_into("<I",wrapper,24,len(packed))
    keywords_name = "swXmlContents/KeyWords"
    keywords = base.streams[keywords_name].expanded
    for old,new in ((b">R0.39</",f">R{radius_mm/25.4:.2f}</".encode()),
                    (b">0.59</",f">{depth_mm/25.4:.2f}</".encode())):
        assert keywords.count(old)==1
        keywords=keywords.replace(old,new)
    return api["rewrite_archive"](base, {FEATURES:bytes(feature),GEOMETRY:bytes(wrapper),keywords_name:keywords})

def fail_external(event, args):
    if event.startswith(("subprocess.","socket.","ctypes.","winreg.","os.exec","os.spawn")):
        raise RuntimeError(event)

def write_body(body, installed, scaffold, dest):
    from swfiles.sw2fc.convert import convert

    pad = body.Tip
    assert pad.TypeId=="PartDesign::Pad"
    sketch = pad.Profile[0] if isinstance(pad.Profile,tuple) else pad.Profile
    assert sketch.TypeId=="Sketcher::SketchObject" and sketch.GeometryCount==1
    circle, = sketch.Geometry
    assert circle.TypeId=="Part::GeomCircle"
    assert circle.Center.Length<1e-9 and (circle.Axis-App.Vector(0,0,1)).Length<1e-9
    if (sketch.ConstraintCount != 1 or sketch.Constraints[0].Type != "Radius"
            or sketch.Constraints[0].First != 0 or not sketch.getDriving(0)):
        raise ValueError("expected a single driving radius on the circle")
    expected = pad.Shape
    assert expected.isValid() and len(expected.Solids)==1 and len(expected.Faces)==3
    assert abs(expected.Volume-math.pi*circle.Radius**2*pad.Length.Value)<1e-7
    assert abs(expected.BoundBox.ZMin)<1e-8 and abs(expected.BoundBox.ZMax-pad.Length.Value)<1e-8
    api=runpy.run_path(str(Path(__file__).with_name("standalone-feature-writer.py")))
    graph_api = runpy.run_path(str(Path(__file__).with_name("parasolid-13006-graph.py")))
    xt = graph_api["load_xt"](installed / "swfiles" / "sw2fc" / "xt.py")
    result = rewrite(api, graph_api, xt, scaffold, circle.Radius, pad.Length.Value)
    with dest.open("xb") as output:
        output.write(result)
    decoded,_=convert(str(dest),verbose=False)
    (_,new_shape,_),=decoded
    assert new_shape.isValid() and len(new_shape.Solids)==1
    assert expected.cut(new_shape).Volume+new_shape.cut(expected).Volume<1e-7
    print(f"Typed solid matches the FreeCAD model, radius {circle.Radius:g} mm and depth "
          f"{pad.Length.Value:g} mm, with zero symmetric-difference volume.")
    print("This writer requires the constrained cylinder scaffold for native feature history.")


def main():
    installed, new_doc, scaffold, dest = map(Path,sys.argv[1:])
    sys.path.insert(0,str(installed))
    sys.addaudithook(fail_external)
    doc = App.openDocument(str(new_doc))
    body, = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    write_body(body, installed, scaffold, dest)

if __name__=="__main__":
    main()

