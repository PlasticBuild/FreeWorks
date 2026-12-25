"""Scratch-only recovery of a permuted LinkSubList with stable geometry IDs."""
import io
import json
import zipfile
import xml.etree.ElementTree as ET


def _require(condition):
    if not condition:
        raise ValueError('unverified projected geometry')


def record(links,geometry,constraints,owner):
    aliases={}
    for item in links.findall('./LinkSubList/Link'):
        obj,sub,shadow=(item.attrib[k] for k in ('obj','sub','shadow'))
        _require(obj==owner and sub and shadow.endswith('.'+sub))
        ref=obj+'.'+shadow[:-len(sub)-1]
        _require(ref not in aliases and sub not in aliases.values())
        aliases[ref]=sub
    items=geometry.findall('./GeometryList/Geometry')
    _require(len(items)==len(aliases)+2 and len(items)>2)
    order=[]
    ids=set()
    used=set()
    for i,g in enumerate(items):
        ext,=g.findall("./GeoExtensions/GeoExtension[@type='Sketcher::ExternalGeometryExtension']")
        ref=ext.attrib['Ref']
        _require(ext.attrib['Flags']=='0')
        gid=g.attrib['id']
        _require(gid not in ids)
        ids.add(gid)
        if i<2:
            _require(gid==str(-1-i) and not ref)
            continue
        _require(g.attrib['ref']==ref and ref in aliases and ref not in used)
        used.add(ref)
        order.append((gid,g.attrib['type'],ref,aliases[ref]))
    _require(used==set(aliases))
    rows=[]
    seen=set()
    for c in constraints.findall('./ConstraintList/Constrain'):
        _require(c.attrib['IsDriving']==c.attrib['IsActive']=='1')
        row=tuple(c.attrib[k] for k in ('Type','First','FirstPos','Second','SecondPos',
                                         'Third','ThirdPos','ElementIds','ElementPositions','Value'))
        _require(row not in rows)
        rows.append(row)
        seen.add(int(row[3]))
    _require(seen==set(range(-2-len(order),-2)))
    return json.dumps([owner,order,rows],separators=(',',':'))


def proof(sk,source):
    def load(field):
        with zipfile.ZipFile(io.BytesIO(sk.dumpPropertyContent(field))) as z:
            member,=z.infolist()
            return ET.fromstring(z.read(member))
    return record(load('ExternalGeometry'),load('ExternalGeo'),load('Constraints'),source.Name)


def recovered(sk,source,live,stored):
    # Only a permutation is eligible. Never repair an older document without proof.
    if not getattr(sk,'FwCapAssociation',''):
        return False
    a,b=json.loads(live),json.loads(stored)
    if a[0]!=b[0] or a[2]!=b[2] or len(a[1])!=1 or len(b[1])!=1:
        return False
    if a[1][0][0]!=b[1][0][0] or sorted(a[1][0][1])!=sorted(b[1][0][1]):
        return False
    # This branch only covers a normal final pad directly on the source pocket.
    pad,=[obj for obj in sk.InList if obj.TypeId=='PartDesign::Pad' and obj.Profile[0]==sk]
    if pad.BaseFeature!=source or pad.Reversed or not pad.isValid() or not pad.Shape.isValid():
        return False
    import Part
    import FreeCAD as App
    edges=[g.toShape() for g in sk.Geometry]
    wire=Part.Wire(Part.sortEdges(edges)[0])
    if not wire.isClosed() or len(wire.Edges)!=len(edges):
        return False
    face=Part.Face(wire)
    face.Placement=sk.Placement
    extension=face.extrude(sk.Placement.Rotation.multVec(App.Vector(0,0,pad.Length.Value)))
    actual=pad.Shape
    if len(actual.Solids)!=2 or len(actual.Faces)!=sum(len(s.Faces) for s in actual.Solids):
        return False
    stock=source.Shape
    return (abs(actual.Volume-stock.Volume-extension.Volume)<1e-5
            and abs(actual.common(stock).Volume-stock.Volume)<1e-5
            and abs(actual.common(extension).Volume-extension.Volume)<1e-5)
