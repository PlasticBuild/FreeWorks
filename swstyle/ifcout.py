# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As IFC 4 and IFC 2x3 for parts and assemblies, with the options SOLIDWORKS has on its page.

FreeCAD's own IFC writer is made for buildings: it loses the levels of an assembly and has no mass, no material and no
custom properties. It still writes a model with walls, windows and the like in it (ifcround), which keep their kind.

A body is written exact in IFC 4 when IfcOpenShell reads the same body back from it. It reads balls, cones, rings and some
crossing holes wrong, and with it FreeCAD, Blender and others: such a body is written as triangles, as every body in IFC 2x3."""
import os
import time
import uuid

import FreeCAD as App

from . import ifcround, paths

SCHEMAS = {"ifc": "IFC4", "ifc23": "IFC2X3"}
UNIT_GROUP, UNIT = "User parameter:BaseApp/Preferences/Mod/Arch", "ifcUnit"     # FreeCAD's own setting: 0 metre, 1 foot
UNITS = (("Meters", 0), ("Feet", 1))
EXACT, PROPERTIES, MASS = "IFCExact", "IFCCustomProperties", "IFCMassProperties"
FOOT = 304.8
MOST_FACES = 1500           # of a body that is tried exact: reading it back takes seconds


def unit():
    return App.ParamGet(UNIT_GROUP).GetInt(UNIT, 0)


def set_unit(value):
    App.ParamGet(UNIT_GROUP).SetInt(UNIT, int(value))


def building(doc):
    """True for a model with walls, windows and other parts of a building."""
    return any("IfcType" in o.PropertiesList for d in [doc] + list(doc.getDependentDocuments()) for o in d.Objects)


def write(doc, objs, path, writer):
    schema = SCHEMAS[writer]
    if building(doc):
        from . import saveas
        if saveas.output_cs(doc) is not None:
            App.Console.PrintWarning("%s has walls or other parts of a building: its IFC file is measured from the origin, "
                                     "not from the Output coordinate system.\n" % doc.Label)
        return ifcround.export(objs, path, schema)
    _File(doc, objs, schema).write(path)


class _File:
    def __init__(self, doc, objs, schema):
        import ifcopenshell
        from . import exportguard, saveas
        self.doc, self.saveas, self.guid = doc, saveas, ifcopenshell.guid
        exportguard.fresh(objs)
        tops = saveas._top_assemblies(doc)
        self.assembly = bool(tops) and list(objs) == list(tops)
        self.single = len(tops) == 1
        # a component that holds only sketches or curves has no body, and IFC allows no representation without items
        self.bodies = [b for b in saveas._shown_bodies(objs, in_place=not self.assembly) if b[1].Faces]
        if not self.bodies:
            raise RuntimeError("nothing to export")
        exportguard.require([o for _name, _shape, o, *_rest in self.bodies], rebuild=False)
        p = paths.params()
        self.exact = schema == "IFC4" and p.GetBool(EXACT, True)
        self.with_properties, self.with_mass = p.GetBool(PROPERTIES, False), p.GetBool(MASS, False)
        self.file = ifcopenshell.file(schema=schema)
        self.schema, self.new = schema, self.file.create_entity
        from . import ifcshape
        self.shape = ifcshape.Writer(self.file, 1 / FOOT if unit() == 1 else 0.001)
        self.styles, self.made, self.nodes, self.sets, self.materials = {}, {}, {}, {}, {}
        self.rough = 0                          # bodies that were to be exact and are triangles
        self.children = {}                      # number of a level's entity: (level, what is in it)

    # ---- the file's head
    def _head(self):
        new, version = self.new, App.Version()
        who = new("IfcPerson", FamilyName=self.doc.CreatedBy.split("<")[0].strip() or "Unknown")
        firm = new("IfcOrganization", Name=self.doc.Company or "Unknown")
        maker = new("IfcOrganization", Name="FreeCAD")
        program = new("IfcApplication", maker, ".".join(version[:3]), "FreeCAD", "FreeCAD")
        self.history = new("IfcOwnerHistory", OwningUser=new("IfcPersonAndOrganization", who, firm), OwningApplication=program,
                           ChangeAction="NOCHANGE" if self.schema == "IFC4" else "ADDED", CreationDate=int(time.time()))
        origin = self.shape.placement(App.Placement())
        context = new("IfcGeometricRepresentationContext", None, "Model", 3, 1e-6, origin, None)
        self.context = new("IfcGeometricRepresentationSubContext", ContextIdentifier="Body", ContextType="Model",
                           ParentContext=context, TargetView="MODEL_VIEW")
        project = self._root("IfcProject", "project", self.doc.Label, RepresentationContexts=[context],
                             UnitsInContext=new("IfcUnitAssignment", self._units()))
        above = project
        for kind in ("Site", "Building", "BuildingStorey"):
            level = self._root("Ifc" + kind, kind, kind.replace("BuildingS", "S"), ObjectPlacement=self._place(App.Placement()),
                               CompositionType="ELEMENT")
            self._root("IfcRelAggregates", "in " + kind, None, RelatingObject=above, RelatedObjects=[level])
            above = level
        self.storey = above

    def _units(self):
        new = self.new
        metre, square, cubic = (new("IfcSIUnit", None, kind, None, name) for kind, name in (
            ("LENGTHUNIT", "METRE"), ("AREAUNIT", "SQUARE_METRE"), ("VOLUMEUNIT", "CUBIC_METRE")))
        out = [metre, square, cubic]
        if unit() == 1:
            out = []
            for n, (si, kind, name, what) in enumerate(((metre, "LENGTHUNIT", "FOOT", "IfcLengthMeasure"),
                                                        (square, "AREAUNIT", "SQUARE FOOT", "IfcAreaMeasure"),
                                                        (cubic, "VOLUMEUNIT", "CUBIC FOOT", "IfcVolumeMeasure")), 1):
                size = new("IfcMeasureWithUnit", new(what, (FOOT / 1000) ** n), si)
                out.append(new("IfcConversionBasedUnit", new("IfcDimensionalExponents", n, 0, 0, 0, 0, 0, 0), kind, name, size))
        return out + [new("IfcSIUnit", None, "PLANEANGLEUNIT", None, "RADIAN"), new("IfcSIUnit", None, "MASSUNIT", "KILO", "GRAM")]

    # ---- entities with a name
    def _root(self, kind, key, name, **more):
        """key: what this is in the model. The same thing gets the same GlobalId in every file."""
        guid = self.guid.compress(uuid.uuid5(uuid.NAMESPACE_URL, "%s|%s|%s" % (self.doc.Uid, kind, key)).hex)
        return self.new(kind, GlobalId=guid, OwnerHistory=self.history, Name=name, **more)

    def _place(self, placement):
        return self.new("IfcLocalPlacement", None, self.shape.placement(placement))

    def _level(self, trail):
        """The entity of the assembly, subassembly or container a body stands in; the storey for a loose body."""
        if not trail:
            return self.storey
        path, o, _holder = trail[-1]
        key = "%s|%s" % (trail[0][1].Name, path)
        if key not in self.nodes:
            above = self._level(trail[:-1])
            top = self.assembly and len(trail) == 1
            node = self._root("IfcElementAssembly", key, self.doc.Label if top and self.single else o.Label,
                              ObjectPlacement=self._place(App.Placement()), PredefinedType="NOTDEFINED")
            self.nodes[key] = node
            self._into(above, node)
            file = o.getLinkedObject(True).Document
            if self.with_properties and (top or file is not trail[-2 if len(trail) > 1 else 0][1].getLinkedObject(True).Document):
                self._properties(node, file)
        return self.nodes[key]

    def _into(self, above, what):
        self.children.setdefault(above.id(), (above, []))[1].append(what)

    # ---- bodies
    def _body(self, name, shape, src, look, trail, often):
        new = self.new
        key, stand = self._key(shape, src, look), shape.Placement
        if key not in self.made:
            local = shape.copy(True, False)
            local.Placement = App.Placement()
            items, kind = self._items(local)
            self._paint(items, src, look)
            self.made[key] = new("IfcShapeRepresentation", self.context, "Body", kind, items)
            if often[key] > 1:
                self.made[key] = new("IfcRepresentationMap", self.shape.placement(App.Placement()), self.made[key])
        what = self.made[key]
        if often[key] > 1:
            same = new("IfcCartesianTransformationOperator3D", None, None, self.shape.point(App.Vector()), None, None)
            what = new("IfcShapeRepresentation", self.context, "Body", "MappedRepresentation", [new("IfcMappedItem", what, same)])
        cs = self.saveas.output_cs(self.doc)
        more = {"PredefinedType": "NOTDEFINED"} if self.schema == "IFC4" else {}
        body = self._root("IfcBuildingElementProxy", "%s|%s|%s" % (trail[0][1].Name, trail[-1][0], src.Name), name,
                          ObjectPlacement=self._place(stand if cs is None else cs.multiply(stand)),
                          Representation=new("IfcProductDefinitionShape", None, None, [what]), **more)
        self._into(self._level(trail[:-1]), body)
        if self.with_properties and not (self.assembly and src.Document is self.doc):    # those are the assembly's own
            self._properties(body, src.Document)
        if self.with_mass:
            self._mass(body, shape, src, "%s|%s|%s" % (trail[0][1].Name, trail[-1][0], src.Name))

    @staticmethod
    def _key(shape, src, look):
        """Bodies with the same key are one shape with one look, standing in several places."""
        local = shape.copy(False)
        local.Placement = App.Placement()
        # some points on it: a mirrored copy can have the same size, volume and center
        points = tuple(tuple(float("%.9g" % v) for v in e.valueAt((e.FirstParameter + e.LastParameter) / 2))
                       for e in local.Edges[:300] if not e.Degenerated)
        return src.Document.Name, src.Name, points, None if look is None else tuple(look.DiffuseColor) + (look.Transparency,)

    def _items(self, shape):
        solids = shape.Solids
        loose = [f for f in shape.Faces if not any(f.isSame(g) for s in solids for g in s.Faces)] if \
            sum(len(s.Faces) for s in solids) != len(shape.Faces) else []
        if self.exact and solids and not loose and len(shape.Faces) <= MOST_FACES:
            exact = self._exact(solids)
            if exact:
                return exact, "AdvancedBrep"
        if self.exact and solids:
            self.rough += 1
        out, kinds = [], set()
        import Part
        for piece in solids + ([Part.makeCompound(loose)] if loose else []):
            items, kind = self.shape.triangles(piece, ifcround.triangles)
            out += items
            kinds.add(kind)
        return out, kinds.pop() if len(kinds) == 1 else "SurfaceOrSolidModel"

    def _exact(self, solids):
        """The solids as exact bodies, None when one of them would not come back the same."""
        try:
            for s in solids:
                if not _reads_back(s):
                    return None
            return [self.shape.exact(s) for s in solids]
        except Exception as error:          # ifcshape.Unwritable, OpenCASCADE or IfcOpenShell: triangles are always right
            App.Console.PrintLog("FreeCAD: IFC: triangles instead of an exact body: %s\n" % error)
            return None

    # ---- colors
    def _style(self, material):
        color = tuple(round(c, 4) for c in material.DiffuseColor[:3])
        see = round(material.Transparency, 4)
        if (color, see) not in self.styles:
            new = self.new
            shade = new("IfcSurfaceStyleRendering", SurfaceColour=new("IfcColourRgb", None, *color), Transparency=see,
                        ReflectanceMethod="NOTDEFINED")
            style = new("IfcSurfaceStyle", None, "BOTH", [shade])
            self.styles[color, see] = style if self.schema == "IFC4" else new("IfcPresentationStyleAssignment", [style])
        return self.styles[color, see]

    def _paint(self, items, src, look):
        if look is None:
            looks, faces = getattr(src.ViewObject, "ShapeAppearance", ()), src.Shape.Faces
            if not looks:
                return
            look = looks[0]
            if len(looks) == len(faces):        # painted faces: IFC gives a body one color, the one it has most of
                area = {}
                for each, f in zip(looks, faces):
                    color = tuple(each.DiffuseColor), each.Transparency
                    area[color] = area.get(color, 0) + f.Area
                most = max(area, key=area.get)
                look = next(each for each in looks if (tuple(each.DiffuseColor), each.Transparency) == most)
        for item in items:
            self.new("IfcStyledItem", item, [self._style(look)], None)

    # ---- what is known about a body
    def _properties(self, what, doc):
        """The custom properties of the file a component comes from."""
        from . import customprops
        if doc.Name not in self.sets:
            rows = []
            for name, kind, value in customprops.read(doc):
                text = str(customprops.evaluate(doc, kind, value))
                if text:
                    rows.append(self.new("IfcPropertySingleValue", name, None, self.new("IfcText", text), None))
            self.sets[doc.Name] = rows and (self._root("IfcPropertySet", "properties|" + doc.Name, "Custom Properties",
                                                       HasProperties=rows), [])
        if self.sets[doc.Name]:
            self.sets[doc.Name][1].append(what)

    def _mass(self, body, shape, src, key):
        from . import exactmass, massprops, material
        new, k = self.new, self.shape.scale
        volume, area = exactmass.total(shape)
        name, density = massprops.body_material(src)
        if not name:
            name, density = self.saveas._material_name(src), material.weighs(src)
        name = material.shown_name(name)
        rows = [new("IfcQuantityArea", Name="SurfaceArea", AreaValue=area * k ** 2)]
        if shape.Solids:
            rows.append(new("IfcQuantityVolume", Name="Volume", VolumeValue=volume * k ** 3))
            typed = massprops.overrides(src.Document).get("mass")       # Override Mass Properties, of the whole part
            if typed and len({b[2].Name for b in self.bodies if b[2].Document is src.Document}) == 1:
                rows.append(new("IfcQuantityWeight", Name="Mass", WeightValue=float(typed) / 1000))
            elif density:
                rows.append(new("IfcQuantityWeight", Name="Mass", WeightValue=volume * 1e-9 * density))
        known = self._root("IfcElementQuantity", "mass|" + key, "Mass Properties", Quantities=rows)
        self._root("IfcRelDefinesByProperties", "mass of|" + key, None, RelatedObjects=[body], RelatingPropertyDefinition=known)
        if name:
            self.materials.setdefault(name, []).append(body)

    # ---- the whole
    def write(self, path):
        self._head()
        often = {}
        for _name, shape, src, look, _trail in self.bodies:
            key = self._key(shape, src, look)
            often[key] = often.get(key, 0) + 1
        for name, shape, src, look, trail in self.bodies:
            self._body(name, shape, src, look, trail, often)
        for n, (above, inside) in enumerate(self.children.values()):
            if above == self.storey:
                self._root("IfcRelContainedInSpatialStructure", "holds", None, RelatedElements=inside, RelatingStructure=above)
            else:
                self._root("IfcRelAggregates", "holds %s" % above.GlobalId, None, RelatingObject=above, RelatedObjects=inside)
        for name, known in self.sets.items():
            if known:
                self._root("IfcRelDefinesByProperties", "properties of|" + name, None, RelatedObjects=known[1],
                           RelatingPropertyDefinition=known[0])
        for name, bodies in self.materials.items():
            self._root("IfcRelAssociatesMaterial", "material|" + name, None, RelatedObjects=bodies,
                       RelatingMaterial=self.new("IfcMaterial", name))
        self._file_name(path)
        self.file.write(path)
        if self.rough:
            App.Console.PrintMessage("%s: %d of %d different bodies are written as triangles, because programs would read them "
                                     "wrong as exact faces.\n" % (os.path.basename(path), self.rough, len(self.made)))

    def _file_name(self, path):
        try:
            head = getattr(self.file, "header", None) or self.file.wrapped_data.header
            head.file_name.name = os.path.basename(path)
            head.file_name.author = (self.doc.CreatedBy.split("<")[0].strip(),)
            head.file_name.organization = (self.doc.Company,)
        except Exception as error:      # differs from one IfcOpenShell to the next, and no reader needs it
            App.Console.PrintLog("FreeCAD: IFC file name: %s\n" % error)


def _reads_back(solid):
    """True when IfcOpenShell makes the same body of what ifcshape writes for solid."""
    import ifcopenshell
    import ifcopenshell.geom
    import Part
    from . import ifcshape
    file = ifcopenshell.file(schema="IFC4")
    new, shape = file.create_entity, ifcshape.Writer(file, 0.001)
    context = new("IfcGeometricRepresentationContext", None, "Model", 3, 1e-6, shape.placement(App.Placement()), None)
    new("IfcProject", GlobalId=ifcopenshell.guid.new(), RepresentationContexts=[context],
        UnitsInContext=new("IfcUnitAssignment", [new("IfcSIUnit", None, "LENGTHUNIT", None, "METRE")]))
    body = new("IfcShapeRepresentation", context, "Body", "AdvancedBrep", [shape.exact(solid)])
    proxy = new("IfcBuildingElementProxy", GlobalId=ifcopenshell.guid.new(),
                Representation=new("IfcProductDefinitionShape", None, None, [body]))
    settings = ifcopenshell.geom.settings()
    settings.set("iterator-output", ifcopenshell.ifcopenshell_wrapper.SERIALIZED)
    made = ifcopenshell.geom.create_shape(settings, proxy)      # its geometry is freed with it: keep the name
    got = Part.Shape()
    got.importBrepFromString(made.geometry.brep_data)
    if len(got.Faces) != len(solid.Faces) or abs(got.Volume * 1e9 / solid.Volume - 1) > 1e-5:
        return False
    # face by face: a small one that is wrong hardly changes the whole
    if any(abs(a * 1e6 / b - 1) > 1e-4 for a, b in zip(sorted(f.Area for f in got.Faces), sorted(f.Area for f in solid.Faces))):
        return False
    return (_middle(got) * 1000 - _middle(solid)).Length < 1e-5 * solid.BoundBox.DiagonalLength


def _middle(shape):
    total = App.Vector()
    for f in shape.Faces:
        total += f.CenterOfMass * f.Area
    return total / shape.Area
