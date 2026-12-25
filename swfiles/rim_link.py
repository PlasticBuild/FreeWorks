"""Validate a proven pattern rim at its recorded position, never pick by proximity."""
import json
import Part
import Sketcher
import FreeCAD as App

Y_THIRD = ('annulus-positive-y-third', 'annulus-negative-y-third')

def require(ok):
    if not ok:raise ValueError("missing pattern rim evidence")

def mapped_identity(original,layout,count):
    # Only the observed five-to-four transition. Preserve all owner, copy,
    # operation and history tokens. An absent external is never reconstructed.
    if layout!=['Y',5,'fourth-rim'] or count!=4:
        return original
    import re
    require(re.fullmatch(r'#[0-9a-f]+:1;:G7#[0-9a-f]+;CUT;:H[0-9a-f]+:c,E;:H[0-9a-f]+,E',original))
    return original.replace(';:G7#',';:G6#')

def edge(sk):
    pat,seed=sk.FwRimPattern,sk.FwRimSeed
    name,seed_name,xyz,radius,*layout,pitch,instance,original=json.loads(sk.FwRimEvidence)
    require(pat.Name==name and seed.Name==seed_name and pat.Originals==[seed])
    require(pat.TypeId=='PartDesign::LinearPattern' and seed.TypeId=='PartDesign::Pocket')
    require(pat.isValid() and seed.isValid() and pat.Document==seed.Document==sk.Document)
    if layout and layout[0] in ('annulus','annulus-reverse-second',*Y_THIRD):
        _,diameter=layout
        require(diameter>2*radius)
        if layout[0]=='annulus-reverse-second':
            require(instance==1 and pitch<0)
        else:
            require(instance==2)
        circle,outer=sk.Geometry
        require(isinstance(outer,Part.Circle) and outer.Radius>radius)
        require((outer.Center-circle.Center).Length<1e-6)
        if not original:require(abs(2*outer.Radius-diameter)<1e-6)
        layout=layout[:1] if layout[0] in Y_THIRD else []
    else:
        circle,=sk.Geometry
    require(isinstance(circle,Part.Circle) and abs(circle.Radius-radius)<1e-6)
    # A signed X row of four bores or a positive Y row of five. Check the seed and every
    # instance independently. A shorter row can have the same overall span.
    require(type(instance) is int and instance in (1,2,3))
    if len(layout)==1 and layout[0] in Y_THIRD:
        sign=1 if layout[0]=='annulus-positive-y-third' else -1
        require(instance==2 and sign*pitch>0)
        count=4
        unit=App.Vector(0,sign,0)
    elif layout:
        require(instance==3 and pitch>0)
        if layout==['Y',5]:
            count=5
        else:
            axis,source_count,schema=layout
            require(axis=='Y' and schema=='fourth-rim' and type(source_count) is int)
            require(source_count in (4,5))
            count=pat.Occurrences
            require(count in (4,5) and (original or count==source_count))
        unit=App.Vector(0,1,0)
    else:
        count=4
        unit=App.Vector(1 if pitch>0 else -1,0,0)
    require(pat.Occurrences==count and not pat.Reversed)
    direction,subs=pat.Direction
    require(direction.TypeId=='PartDesign::Line' and not any(subs))
    require(0<abs(pitch)<1e6)
    require((direction.Placement.Rotation.multVec(App.Vector(0,0,1))-unit).Length<1e-8)
    step=pat.Length.Value/(count-1)
    require(step>2*radius)
    base=sk.Placement.multVec(App.Vector(*xyz))-unit*(instance*abs(pitch))
    z=App.Vector(0,0,1)
    require((sk.Placement.Rotation.multVec(z)-z).Length<1e-8)
    def rims(obj,count):
        shape=obj.Shape
        require(len(shape.Solids)==1 and abs(shape.BoundBox.ZMax-base.z)<1e-6)
        hits=[]
        for i,e in enumerate(shape.Edges,1):
            c=e.Curve
            if not isinstance(c,Part.Circle) or abs(c.Center.z-base.z)>1e-6:continue
            require(e.isClosed() and abs(c.Radius-radius)<1e-6 and abs(abs(c.Axis.z)-1)<1e-8)
            hits.append((i,c.Center))
        require(len(hits)==count)
        indices=[]
        for j in range(count):
            index,=[i for i,p in hits if (p-base-unit*(step*j)).Length<1e-6]
            indices.append(index)
        return indices
    rims(seed,1)
    alias='Edge%d'%rims(pat,count)[instance]
    if original:
        mapped=mapped_identity(original,layout,count)
        if mapped!=original:
            require(pat.Shape.getElementName(original) in ('',alias))
        require(pat.Shape.getElementName(mapped)==alias)
        require(pat.Shape.getElementMappedName(alias)==mapped)
    else:
        require(not sk.FwRimBound and abs(step-abs(pitch))<1e-7)
    require((sk.Placement.multVec(circle.Center)-base-unit*(instance*step)).Length<1e-6)
    return alias

def _existing_centers(c):
    # A saved concentric relation can already be installed before the
    # converted rim. Preserve its index, orientation and driving status.
    return (c.Type == 'Coincident' and c.IsActive and c.Driving
            and c.First == 0 and c.Second == 1 and c.FirstPos == c.SecondPos == 3)


def reason(sk):
    try:
        alias=edge(sk)
        require(sk.FwRimBound and sk.FullyConstrained and sk.isValid())
        (owner,refs),=sk.ExternalGeometry
        require(owner==sk.FwRimPattern and list(refs)==[alias])
        a,b,*more=sk.Constraints
        if sk.GeometryCount==2:
            c,d=more
            if _existing_centers(a):
                a,b = b,c
            else:
                require(c.IsActive and c.Driving and c.Type=='Coincident')
                require(c.First==1 and c.Second==0 and c.FirstPos==c.SecondPos==3)
            require(d.IsActive and d.Driving and d.Type=='Diameter' and d.First==1)
            require(abs(d.Value-2*sk.Geometry[1].Radius)<1e-6)
        else:require(not more)
        require(all(c.IsActive and c.Driving and c.First==0 and c.Second==-3 for c in [a,b]))
        require(a.Type=='Coincident' and a.FirstPos==a.SecondPos==3 and b.Type=='Equal')
        return ''
    except Exception:
        return 'Pattern rim unavailable or unverified. Repair the original sketch reference before export.'

def install(sk,proof,made):
    for type_name,name in [('Bool','FwRimBound'),('Link','FwRimPattern'),('Link','FwRimSeed'),('String','FwRimEvidence')]:
        sk.addProperty('App::Property'+type_name,name,'Imported dependencies')
        sk.setEditorMode(name,1)
    if not proof:return
    pattern,cut,xyz,radius,*layout,pitch,instance=proof
    pat,seed=made.get(pattern),made.get(cut)
    if pat is None or seed is None:return
    sk.FwRimPattern=pat
    sk.FwRimSeed=seed
    sk.FwRimEvidence=json.dumps([pat.Name,seed.Name,xyz,radius,*layout,pitch,instance,''])
    sk.Document.recompute()
    if sk.ExternalGeometry:return
    prior = sk.ConstraintCount
    if prior:
        if (prior != 1 or sk.GeometryCount != 2 or not layout
                or layout[0] != 'annulus' or instance != 2 or pitch >= 0
                or not _existing_centers(sk.Constraints[0])):
            return
    try:
        alias=edge(sk)
        original=pat.Shape.getElementMappedName(alias)
        require(original and original!=alias and pat.Shape.getElementName(original)==alias)
        sk.FwRimEvidence=json.dumps([pat.Name,seed.Name,xyz,radius,*layout,pitch,instance,original])
        sk.addExternal(pat.Name,alias)
        sk.addConstraint([Sketcher.Constraint('Coincident',0,3,-3,3),Sketcher.Constraint('Equal',0,-3)])
        if layout and layout[0] in ('annulus','annulus-reverse-second',*Y_THIRD):
            extra = [] if prior else [Sketcher.Constraint('Coincident',1,3,0,3)]
            extra.append(Sketcher.Constraint('Diameter',1,layout[1]))
            sk.addConstraint(extra)
        require(sk.solve()==0 and sk.FullyConstrained)
        sk.FwRimBound=True
        require(not reason(sk))
    except Exception:
        sk.FwRimBound=False
        for i in reversed(range(prior,sk.ConstraintCount)):sk.delConstraint(i)
        if sk.ExternalGeometry:sk.delExternal(0)
