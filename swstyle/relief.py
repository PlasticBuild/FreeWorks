# SPDX-License-Identifier: LGPL-2.1-or-later
"""Surface relief: a material's normal map drawn on the part, lit by the view's lights.

FreeCAD 1.1.4 cannot show it by itself: Coin's SoBumpMap draws the faces flat white, and a GLSL program in a
feature's scene reaches its edges but not its faces (SoBrepFaceSet draws them without it, with or without
VBO). A program does work on a plain SoIndexedFaceSet, so each face set of a part with a relief material gets a
twin drawn over it: a SoIndexedFaceSet on the same coordinates and normals (its indices connected to the face
set's, so it follows every recompute), under a small program that
  - maps the colour and normal images from the three axes of the part's own space (triplanar: no texture
    coordinates needed, curved faces included), TILE_MM of the part per repeat of the image,
  - perturbs the normal with the normal map (whiteout blend) and lights the result with the view's lights and
    the part's material (gl_LightSource, gl_FrontMaterial: the look the material layer set).
The twin takes no picks, and stands aside while the part is pre-selected or selected (FreeCAD's highlight is on
the face set under it), and while the view is turned, panned or zoomed if the preference ReliefWhileMoving is
off (moving(), for a caller that knows when the view moves). A see-through look (water, glass) keeps FreeCAD's own faces: its twin draws
only the rippled glints over them.
Findings and probe images: <FreeWorks>/research/FINDINGS.md."""

import FreeCAD as App
import FreeCADGui as Gui

from . import paths

NAME = "SWRelief"
LIGHTS = 3              # lights the program reads (FreeCAD's headlight and the look's lights)

VERTEX = """
varying vec3 vP;        // eye space, for the view direction and the point lights
varying vec3 vObjP;     // the part's own space, for the triplanar mapping
varying vec3 vObjN;
void main() {
    vec4 p = gl_ModelViewMatrix * gl_Vertex;
    vP = p.xyz;
    vObjP = gl_Vertex.xyz;
    vObjN = gl_Normal;
    gl_Position = ftransform();
}
"""

FRAGMENT = """
uniform sampler2D colorMap;
uniform sampler2D normalMap;
uniform float tile;         // mm of the part per repeat of the images
uniform float strength;     // how deep the relief reads (1 = the map as made)
uniform float colorMix;     // 0: the material's colour alone, 1: the colour image over it
uniform float sheen;        // 1: a see-through look (water, glass): only the rippled glints, over FreeCAD's faces
varying vec3 vP;
varying vec3 vObjP;
varying vec3 vObjN;

vec3 unpack(vec2 uv) {
    vec3 t = texture2D(normalMap, uv).xyz * 2.0 - 1.0;
    t.xy *= strength;
    return t;
}

void main() {
    vec3 n = normalize(vObjN);
    vec3 w = pow(abs(n), vec3(4.0));
    w /= max(w.x + w.y + w.z, 1e-5);
    vec3 p = vObjP / tile;
    vec2 uvX = p.zy, uvY = p.xz, uvZ = p.xy;
    // whiteout blend of the three projections' normals, in the part's space
    vec3 tX = unpack(uvX), tY = unpack(uvY), tZ = unpack(uvZ);
    tX = vec3(tX.xy + n.zy, abs(tX.z) * n.x);
    tY = vec3(tY.xy + n.xz, abs(tY.z) * n.y);
    tZ = vec3(tZ.xy + n.xy, abs(tZ.z) * n.z);
    vec3 nObj = normalize(tX.zyx * w.x + tY.xzy * w.y + tZ.xyz * w.z);
    vec3 N = normalize(gl_NormalMatrix * nObj);
    if (!gl_FrontFacing) N = -N;
    vec4 img = texture2D(colorMap, uvX) * w.x + texture2D(colorMap, uvY) * w.y + texture2D(colorMap, uvZ) * w.z;
    vec3 base = gl_FrontMaterial.diffuse.rgb * mix(vec3(1.0), img.rgb, colorMix);
    vec3 V = normalize(-vP);
    vec3 col = gl_FrontMaterial.emission.rgb + gl_LightModel.ambient.rgb * gl_FrontMaterial.ambient.rgb;
    for (int i = 0; i < LIGHTS; i++) {
        vec4 lp = gl_LightSource[i].position;
        vec3 L = lp.w == 0.0 ? normalize(lp.xyz) : normalize(lp.xyz - vP);
        float nd = max(dot(N, L), 0.0);
        vec3 H = normalize(L + V);
        float sp = nd > 0.0 ? pow(max(dot(N, H), 0.0), max(gl_FrontMaterial.shininess, 1.0)) : 0.0;
        col += gl_LightSource[i].ambient.rgb * gl_FrontMaterial.ambient.rgb
             + gl_LightSource[i].diffuse.rgb * base * nd
             + gl_LightSource[i].specular.rgb * gl_FrontMaterial.specular.rgb * sp;
    }
    if (sheen > 0.5) {
        // the faces under it are FreeCAD's own, already see-through: add the glints of the rippled surface and a
        // little more light towards the grazing edges (the way a water surface catches the light)
        vec3 glint = vec3(0.0);
        for (int i = 0; i < LIGHTS; i++) {
            vec4 lp = gl_LightSource[i].position;
            vec3 L = lp.w == 0.0 ? normalize(lp.xyz) : normalize(lp.xyz - vP);
            vec3 H = normalize(L + V);
            glint += gl_LightSource[i].specular.rgb * pow(max(dot(N, H), 0.0), 60.0);
        }
        float rim = pow(1.0 - max(dot(N, V), 0.0), 3.0);
        float a = clamp(max(max(glint.r, glint.g), glint.b) * 0.9 + rim * 0.35, 0.0, 0.85);
        gl_FragColor = vec4(min(glint + rim * gl_FrontMaterial.diffuse.rgb, vec3(1.0)), a);
        return;
    }
    gl_FragColor = vec4(col, gl_FrontMaterial.diffuse.a);
}
""".replace("LIGHTS", str(LIGHTS))

_twins = {}             # (doc, obj) -> [(parent, switch)] for each face set of the part
_observer = [None]


def _log(site, err):
    App.Console.PrintLog("FreeCAD relief %s: %s\n" % (site, err))


def enabled():
    return paths.params().GetBool("SurfaceRelief", True)


def while_moving():
    return paths.params().GetBool("ReliefWhileMoving", True)


_programs = {}           # (tile, strength, colour mix) -> one program node shared by every twin with them


def _program(tile, strength, color_mix):
    """The program for these parameters, shared: one compile per material kind, not one per part."""
    return _shared(tile, strength, color_mix, 0.0)


def _shared(tile, strength, color_mix, sheen):
    key = (round(tile, 4), round(strength, 4), round(color_mix, 4), sheen)
    prog = _programs.get(key)
    if prog is None:
        prog = _programs[key] = _new_program(tile, strength, color_mix, sheen)
        prog.ref()
    return prog


def _new_program(tile, strength, color_mix, sheen=0.0):
    from pivy import coin
    prog = coin.SoShaderProgram()
    vs = coin.SoVertexShader()
    vs.sourceType = coin.SoShaderObject.GLSL_PROGRAM
    vs.sourceProgram = VERTEX
    fs = coin.SoFragmentShader()
    fs.sourceType = coin.SoShaderObject.GLSL_PROGRAM
    fs.sourceProgram = FRAGMENT
    params = []
    for name, value in (("colorMap", 0), ("normalMap", 1)):
        p = coin.SoShaderParameter1i()
        p.name, p.value = name, value
        params.append(p)
    for name, value in (("tile", tile), ("strength", strength), ("colorMix", color_mix), ("sheen", sheen)):
        p = coin.SoShaderParameter1f()
        p.name, p.value = name, float(value)
        params.append(p)
    for i, p in enumerate(params):
        fs.parameter.set1Value(i, p)
    prog.shaderObject.set1Value(0, vs)
    prog.shaderObject.set1Value(1, fs)
    return prog


def _twin(face_set, color, normal, tile, strength, color_mix, sheen=False):
    from pivy import coin
    switch = coin.SoSwitch()
    switch.setName(NAME)
    sep = coin.SoSeparator()
    pick = coin.SoPickStyle()
    pick.style = coin.SoPickStyle.UNPICKABLE
    quality = coin.SoComplexity()             # mipmapped images: no shimmer where the pattern gets small
    quality.textureQuality = 1.0
    offset = coin.SoPolygonOffset()           # over the face set it copies (the same triangles)
    offset.factor, offset.units = -1.0, -1.0
    unit1 = coin.SoTextureUnit()
    unit1.unit = 1
    tex1 = coin.SoTexture2()
    tex1.filename = normal
    unit0 = coin.SoTextureUnit()
    unit0.unit = 0
    tex0 = coin.SoTexture2()
    tex0.filename = color or normal
    for t in (tex0, tex1):
        t.wrapS = t.wrapT = coin.SoTexture2.REPEAT
    faces = coin.SoIndexedFaceSet()
    faces.coordIndex.connectFrom(face_set.coordIndex)
    faces.normalIndex.connectFrom(face_set.normalIndex)
    faces.textureCoordIndex.connectFrom(face_set.textureCoordIndex)
    prog = _shared(tile, strength, color_mix if color else 0.0, 1.0 if sheen else 0.0)
    for n in (pick, quality, offset, unit1, tex1, unit0, tex0, prog, faces):
        sep.addChild(n)
    switch.addChild(sep)
    switch.whichChild = 0
    return switch


def _face_sets(root):
    from pivy import coin
    search = coin.SoSearchAction()
    search.setType(coin.SoType.fromName("SoBrepFaceSet"))
    search.setInterest(coin.SoSearchAction.ALL)
    search.apply(root)
    out = []
    for i in range(search.getPaths().getLength()):
        path = search.getPaths()[i]
        if path.getLength() >= 2:
            out.append((path.getNodeFromTail(1), path.getTail()))
    return out


def _drop(key):
    """Takes the twins of key out. The nodes were ref'd when stored, so a part or document that is gone already
    left them alive (only orphaned): never a freed node."""
    for parent, switch in _twins.pop(key, []):
        try:
            i = parent.findChild(switch)
            if i >= 0:
                parent.removeChild(i)
        except Exception as error:
            _log("remove", error)
        finally:
            switch.unref()
            parent.unref()


def remove(obj):
    _drop((obj.Document.Name, obj.Name))


def apply(obj, color, normal, tile=50.0, strength=1.0, color_mix=1.0):
    """Draws the relief on obj (a Part feature or a body's tip) from a colour image (or None: the material's
    colour alone) and a normal map (OpenGL convention), tile mm per repeat. Replaces what was there."""
    remove(obj)
    if not enabled() or not normal:
        return False
    vo = getattr(obj, "ViewObject", None)
    if vo is None:
        return False
    sheen = False
    try:
        look = vo.ShapeAppearance[0] if vo.ShapeAppearance else None
        # a see-through look (water) keeps FreeCAD's faces: the twin draws only the rippled glints over them
        sheen = look is not None and look.Transparency > 0.05
    except Exception:
        pass
    twins = []
    try:
        for parent, face_set in _face_sets(vo.RootNode):
            switch = _twin(face_set, color, normal, max(float(tile), 0.1), float(strength), float(color_mix), sheen)
            parent.insertChild(switch, parent.findChild(face_set) + 1)
            parent.ref()            # kept alive while listed here, see _drop
            switch.ref()
            twins.append((parent, switch))
    except Exception as error:
        _log("apply", error)
    if twins:
        _twins[(obj.Document.Name, obj.Name)] = twins
        _watch()
    return bool(twins)


def show(obj, on):
    for _parent, switch in _twins.get((obj.Document.Name, obj.Name), []):
        switch.whichChild = 0 if on else -1


def show_all(on):
    for twins in _twins.values():
        for _parent, switch in twins:
            switch.whichChild = 0 if on else -1


def moving(on):
    """The view starts or stops moving (for the add-on's view-manipulation hook)."""
    if _twins and not while_moving():
        show_all(not on)


class _Selection:
    """A pre-selected or selected part shows FreeCAD's highlight: its twin stands aside meanwhile."""

    def _sync(self, doc, name):
        key = (doc, name)
        if key not in _twins:
            return
        try:
            obj = App.getDocument(doc).getObject(name)
            pre = Gui.Selection.getPreselection()
            hot = (pre.DocumentName == doc and pre.ObjectName == name) if pre and pre.Object else False
            sel = any(s.DocumentName == doc and s.ObjectName == name for s in Gui.Selection.getSelectionEx(doc, 0))
            show(obj, not (hot or sel))
        except Exception as error:
            _log("selection", error)

    def setPreselection(self, doc, obj, sub):
        self._sync(doc, obj)

    def removePreselection(self, doc, obj, sub):
        self._sync(doc, obj)

    def addSelection(self, doc, obj, sub, pnt):
        self._sync(doc, obj)

    def removeSelection(self, doc, obj, sub):
        self._sync(doc, obj)

    def clearSelection(self, doc):
        for d, n in list(_twins):
            if d == doc:
                self._sync(d, n)


class _Documents:
    """A part deleted or a document closed: its twins go (a new document may reuse the names)."""

    def slotDeletedObject(self, obj):
        try:
            _drop((obj.Document.Name, obj.Name))
        except Exception as error:
            _log("deleted", error)

    def slotDeletedDocument(self, doc):
        for key in [k for k in _twins if k[0] == doc.Name]:
            _drop(key)


def _watch():
    if _observer[0] is None:
        _observer[0] = (_Selection(), _Documents())
        Gui.Selection.addObserver(_observer[0][0])
        App.addDocumentObserver(_observer[0][1])
