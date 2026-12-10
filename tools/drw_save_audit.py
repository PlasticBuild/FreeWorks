"""SLDDRW Save As audit: open each SOLIDWORKS drawing, make ONE FreeCAD edit, save, and classify the result:
SAVED (file changed), REFUSED (plain-words refusal), DROPPED (saved, but the file is byte-identical to a no-op
save: the edit was silently lost), ERROR."""
import json, os, sys, shutil, tempfile, traceback
from pathlib import Path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import FreeCAD as App
import TechDraw  # noqa
from swfiles.sldasm import container
from swfiles.slddrw import fcbridge, writer
OUT = ROOT / os.environ.get("OUTDIR", "out"); OUT.mkdir(exist_ok=True)
if os.environ.get("FW_VIEWPROPS"):
    from swfiles.slddrw import viewprops; viewprops.ENABLED = True
rows = []

def streams(p):
    a = container.parse(Path(p).read_bytes())
    return {k: a.get(k) for k in ("Contents/Definition", "Header2", "Contents/DisplayLists", "KeyWords")}

def first(doc, tid, pred=lambda o: True):
    return next((o for o in doc.Objects if o.TypeId == tid and pred(o)), None)

def views(doc):
    return [o for o in doc.Objects if o.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawViewSection",
                                                      "TechDraw::DrawViewDetail")]

def layout(doc):
    return json.loads(doc.Meta[fcbridge.META_LAYOUT])

def by_kind(doc, kind):
    L = layout(doc)
    for a in L.get("symbols", []) + L.get("tables", []):
        if a.get("kind") == kind and a.get("object"):
            return doc.getObject(a["object"])

def vec(x, y, z=0):
    return App.Vector(x, y, z)

E = {}   # edit name -> (applies to which fixtures, function(doc) -> description or None if n/a)
def edit(name, where="*"):
    def deco(f):
        E[name] = (where, f); return f
    return deco

@edit("noop (control)")
def _(doc): return "nothing changed"
@edit("view move (control)")
def _(doc):
    v = views(doc)[0]; v.X = v.X.Value + 5; return v.Label
@edit("view scale (control)")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart"); v.Scale = v.Scale * 2; return v.Label
@edit("view rotation 30 deg")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart"); v.Rotation = 30; return v.Label
@edit("view hidden lines shown")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart"); v.HardHidden = True; return v.Label
@edit("view tangent (smooth) edges hidden")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart"); v.SmoothVisible = not v.SmoothVisible; return v.Label
@edit("view hidden (Visibility off)")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart"); v.Visibility = False; return v.Label
@edit("view caption/label text")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart"); v.Caption = "MY VIEW"; return v.Label
@edit("view display style Shaded (Display Style box)")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart")
    if "SWDisplayStyle" not in v.PropertiesList:
        v.addProperty("App::PropertyString", "SWDisplayStyle", "FreeCAD", "Display Style")
    v.SWDisplayStyle = "Shaded"; return v.Label
@edit("view display style Wireframe (Display Style box)")
def _(doc):
    v = first(doc, "TechDraw::DrawViewPart")
    if "SWDisplayStyle" not in v.PropertiesList:
        v.addProperty("App::PropertyString", "SWDisplayStyle", "FreeCAD", "Display Style")
    v.SWDisplayStyle = "Wireframe"; v.HardHidden = True; return v.Label
def base_view(doc):
    L = layout(doc)
    v = next((v for v in L["views"] if not v.get("parent") and v.get("object")), None)
    return doc.getObject(v["object"]) if v else None
@edit("base view display style Shaded")
def _(doc):
    v = base_view(doc)
    if v is None: return None
    v.SWDisplayStyle = "Shaded"; return v.Label
@edit("base view hidden lines shown")
def _(doc):
    v = base_view(doc)
    if v is None: return None
    v.HardHidden = True; return v.Label
@edit("view deleted (control)")
def _(doc):
    vs = [v for v in views(doc) if not any(o.TypeId.startswith("TechDraw::DrawView") and getattr(o, "BaseView", None) == v for o in doc.Objects)]
    L = layout(doc); kids = {x.get("parent") for x in L["views"]}
    v = next((v for v in vs if v.Label not in kids), None)
    if v is None: return None
    lab = v.Label; doc.removeObject(v.Name); return lab
@edit("sheet scale changed")
def _(doc):
    p = first(doc, "TechDraw::DrawPage"); p.Scale = p.Scale * 2; return p.Label
@edit("added section view")
def _(doc):
    b = first(doc, "TechDraw::DrawViewPart")
    s = doc.addObject("TechDraw::DrawViewSection", "NewSection"); s.BaseView = b; s.Source = b.Source
    s.SectionNormal = vec(1, 0, 0); s.SectionOrigin = vec(0, 0, 0); s.Direction = vec(1, 0, 0)
    first(doc, "TechDraw::DrawPage").addView(s); s.X, s.Y = 300, 150; return "Section of " + b.Label
@edit("added detail view")
def _(doc):
    b = first(doc, "TechDraw::DrawViewPart")
    d = doc.addObject("TechDraw::DrawViewDetail", "NewDetail"); d.BaseView = b; d.Source = b.Source
    d.Direction = b.Direction; d.XDirection = b.XDirection; d.AnchorPoint = vec(5, 5); d.Radius = 8
    first(doc, "TechDraw::DrawPage").addView(d); d.X, d.Y = 320, 80; return "Detail of " + b.Label
@edit("added hatch on a view face")
def _(doc):
    b = first(doc, "TechDraw::DrawViewPart")
    h = doc.addObject("TechDraw::DrawHatch", "NewHatch"); h.Source = (b, ["Face0"]); return b.Label
@edit("added cosmetic line")
def _(doc):
    b = first(doc, "TechDraw::DrawViewPart"); b.makeCosmeticLine(vec(0, 0), vec(10, 10)); return b.Label
@edit("added dimension")
def _(doc):
    b = first(doc, "TechDraw::DrawViewPart")
    d = doc.addObject("TechDraw::DrawViewDimension", "NewDim"); d.Type = "Distance"; d.References2D = [(b, "Edge0")]
    first(doc, "TechDraw::DrawPage").addView(d); return b.Label
@edit("added balloon")
def _(doc):
    b = first(doc, "TechDraw::DrawViewPart")
    d = doc.addObject("TechDraw::DrawViewBalloon", "NewBalloon"); d.SourceView = b; d.Text = "9"
    first(doc, "TechDraw::DrawPage").addView(d); return b.Label
@edit("detail circle radius changed", "detail")
def _(doc):
    d = first(doc, "TechDraw::DrawViewDetail")
    if d is None: return None
    d.Radius = float(getattr(d.Radius, "Value", d.Radius)) * 1.5; return d.Label
@edit("detail circle moved", "detail")
def _(doc):
    d = first(doc, "TechDraw::DrawViewDetail")
    if d is None: return None
    d.AnchorPoint = d.AnchorPoint + vec(3, 0); return d.Label
@edit("section line moved", "section")
def _(doc):
    s = first(doc, "TechDraw::DrawViewSection")
    if s is None: return None
    s.SectionOrigin = s.SectionOrigin + s.SectionNormal * 3; return s.Label
@edit("note text (control)", "A04-notes")
def _(doc):
    n = first(doc, "TechDraw::DrawViewAnnotation", lambda o: o.Label.startswith("Note"))
    if n is None: return None
    n.Text = [t + "X" for t in n.Text]; return n.Label
@edit("note font size", "A04-notes")
def _(doc):
    n = first(doc, "TechDraw::DrawViewAnnotation", lambda o: o.Label.startswith("Note"))
    if n is None: return None
    n.TextSize = n.TextSize.Value * 2; return n.Label
@edit("note colour", "A04-notes")
def _(doc):
    n = first(doc, "TechDraw::DrawViewAnnotation", lambda o: o.Label.startswith("Note"))
    if n is None: return None
    n.TextColor = (1.0, 0.0, 0.0); return n.Label
@edit("symbol moved (control)", "A05-surface-finish")
def _(doc):
    s = by_kind(doc, "surface_finish")
    if s is None: return None
    s.X = s.X.Value + 5; return s.Label
for k, fx in (("gtol", "A06-datum-gtol"), ("datum", "A06-datum-gtol"), ("balloon", "A08-balloons"),
              ("bom", "A07-bom"), ("revision", "A09-revision-table"), ("surface_finish", "A05-surface-finish")):
    def mk(k):
        def f(doc):
            s = by_kind(doc, k)
            if s is None: return None
            props = [p for p in ("Text", "EditableTexts", "Symbol", "Contents", "CellText") if hasattr(s, p)]
            if "Text" in props and isinstance(s.Text, str): s.Text = s.Text + "X"
            elif "Text" in props: s.Text = list(s.Text) + ["X"]
            elif "EditableTexts" in props and s.EditableTexts and isinstance(s.EditableTexts, dict):
                et = dict(s.EditableTexts); kk = next(iter(et)); et[kk] = et[kk] + "X"; s.EditableTexts = et
            else: return None
            return "%s %s (%s)" % (k, s.Label, s.TypeId)
        return f
    edit("%s content edited" % k, fx)(mk(k))
    def mkd(k):
        def f(doc):
            s = by_kind(doc, k)
            if s is None: return None
            lab = s.Label; doc.removeObject(s.Name); return lab
        return f
    edit("%s deleted" % k, fx)(mkd(k))
@edit("center line deleted", "A03-centerlines")
def _(doc):
    for v in views(doc):
        cl = list(getattr(v, "CenterLines", []) or [])
        L = layout(doc)
        if L.get("center_lines"):
            # center lines are drawn as cosmetic edges: remove all of one view's cosmetic edges
            ce = list(getattr(v, "CosmeticEdges", []) or [])
            if ce:
                v.removeCosmeticEdge([c.Tag for c in ce][:1]) if hasattr(v, "removeCosmeticEdge") else None
                return v.Label
    return None

fixtures = sorted(p for p in (ROOT / "fix").iterdir() if p.is_dir())
JL = OUT / "rows.jsonl"
done = set()
if JL.exists():
    for l in open(JL):
        try:
            x = json.loads(l); done.add((x["fixture"], x["edit"]))
        except Exception:
            pass
only = os.environ.get("ONLY")
for fx in fixtures:
    if only and fx.name != only: continue
    base = fx / "base.SLDDRW"
    # the no-op save once per fixture: what the writer gives for "nothing changed"
    noop_bytes = None
    for name, (where, fn) in E.items():
        if where != "*" and where != fx.name: continue
        row = {"fixture": fx.name, "edit": name}
        if os.environ.get("EDITS") and not any(k in name for k in os.environ["EDITS"].split("|")):
            continue
        if (fx.name, name) in done:
            continue
        with open(JL, "a") as fh:      # a crash inside FreeCAD on this edit leaves this marker
            fh.write(json.dumps(dict(row, result="CRASH (FreeCAD died on this edit)")) + "\n")
        doc = None
        try:
            doc = fcbridge.open_drawing(str(base))
            doc.recompute()
            what = fn(doc)
            if what is None:
                row["result"] = "N/A"
                rows.append(row)
                with open(JL, "a") as fh:
                    fh.write(json.dumps(row) + "\n")
                continue
            row["what"] = what
            doc.recompute()
            tgt = OUT / fx.name / (name.replace(" ", "_").replace("/", "-") + ".SLDDRW")
            tgt.parent.mkdir(exist_ok=True)
            for f in fx.glob("*.SLDPRT"):
                pass
            try:
                fcbridge.save_as(doc, str(tgt))
            except writer.SaveRefused as exc:
                row["result"] = "REFUSED"; row["why"] = str(exc).split("save as FreeCAD: ")[-1][:300]
            else:
                got = streams(tgt)
                if name.startswith("noop"):
                    noop_bytes = got
                    src = streams(base)
                    row["result"] = "SAVED" if got != src else "SAME AS SOURCE"
                    row["changed_streams"] = [k for k in got if got[k] != src.get(k)]
                else:
                    nf = OUT / fx.name / "noop_(control).SLDDRW"
                    ref = noop_bytes or (streams(nf) if nf.exists() else streams(base))
                    row["result"] = "SAVED" if got != ref else "DROPPED"
                    row["changed_streams"] = [k for k in got if got[k] != ref.get(k)]
        except Exception as exc:
            row["result"] = "ERROR"; row["why"] = ("%s: %s" % (type(exc).__name__, exc))[:300]
        finally:
            if doc is not None:
                try: App.closeDocument(doc.Name)
                except Exception: pass
        rows.append(row)
        with open(JL, "a") as fh:
            fh.write(json.dumps(row) + "\n")
        print("ROW " + json.dumps(row), flush=True)
json.dump(rows, open(OUT / "audit.json", "w"), indent=1)
print("DONE", len(rows), flush=True)
