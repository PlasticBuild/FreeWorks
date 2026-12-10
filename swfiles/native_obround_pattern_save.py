# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save dependent Pad, circular Pocket and pattern dimensions on a measured obround."""
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from .native_archive_cache import omit_display
from .native_body_position import CONFIG, HEADER, HISTORY, PARTITION, codecs, require
from .native_corner_mirror_labels import _model_handle, document_stamp, model_leaf
from .native_counterbore_pmi import PMI, caption_string
from .native_file_title_metadata import STREAM as FILE_INFO, rewrite_file_identity
from .native_grid_restored_rows import restored_display_rows
from .native_grid_labels import _wide
from .native_loft_author import _check_leaf
from .native_obround_bore_save import bore_properties, live_bore
from .native_obround_pattern_dimensions import resize
from .native_obround_pmi_identity import _CONFIG, _OWNER_FIELD, _ROW_HEAD, _string
from .native_obround_pocket_annotations import _pack
from .native_obround_pocket_profile import pattern_axis, stack
from .native_obround_pocket_records import reframe_title
from .native_obround_pocket_save import INDEX, MANAGER, _index
from .native_obround_thumbnails import omit_stale_thumbnails
from .native_pattern_mirror import is_pattern_mirror
from .native_pattern_mirror_save import _body_touched, _default_tree_rows, _origin_axis
from .native_patterned_pmi import _database, read_hash_rows
from .native_ujoint_bundle import _model_state
from .part_save_version import format_from_streams
from .sldtree import read_tree


MARKER = "FreeWorksNativeObroundPattern"
STATE = MARKER+"State"
SKETCH_SIZE = MARKER+"SketchSize"
STOCK_BORE = MARKER+"StockBore"
STOCK_OUTLINE = MARKER+"StockOutline"


def _original_hole(chain):
    drivers = [row for row in chain[0]["sketch"]["native_obround_drivers"] if row[1]=="Diameter"]
    require(len(drivers)==1, "The original obround sketch needs its driving bore diameter")
    name,_,slot,diameter = drivers[0]
    circle = chain[0]["sketch"]["segments"][slot]
    require(circle.get("full_circle") and circle["center"][2]==0, "Unknown original bore circle")
    return name, circle, diameter


def _saved_stock(sketch, name):
    index, slot, _, xy = live_bore(sketch,name)
    lower = [g.StartPoint.x for g in sketch.Geometry if g.TypeId == "Part::GeomLineSegment"
             and (g.StartPoint.y,g.StartPoint.z,g.EndPoint.x,g.EndPoint.y,g.EndPoint.z)==(-5.,0.,20.,-5.,0.)]
    if len(lower)==1 and abs(lower[0])<1e-14:
        return [*xy, sketch.Geometry[slot].Radius, sketch.Constraints[index].Value, lower[0]]
    from .native_obround_pattern_live_outline import measured
    measured(sketch)
    return [*xy, sketch.Geometry[slot].Radius, sketch.Constraints[index].Value]


def definition(tree):
    require(tree and not tree.get("errors"), "The complete native obround tree is required")
    chain = [f for f in tree["features"] if f.get("kind") != "plane"]
    require(len(chain) in (5,6) and chain[4].get("kind") == "native_obround_linear_pattern"
            and (len(chain) == 5 or (chain[-1].get("kind") == "native_obround_pattern_mirror"
                 and chain[-1].get("source_ids") == [51] and chain[-1].get("geometry_pattern") is False
                 and chain[-1].get("plane_id") == 3)),
            "The native pattern or Mirror selection is outside the supported obround family")
    return chain


def fingerprint(doc,body, *, following=(), original_depth=None, original_size=None, original_height=None,
                original_hole=None, original_outline=None):
    full = stack(body)
    require(len(full) in (5,6) and body.Tip == full[-1] and (not following or list(following)==full[5:]),
            "The obround pattern is no longer the same feature stack")
    items = full[:5] if following else full
    sk,pad,circle,pocket,pat = items[:5]
    try:
        edge, reverse = pattern_axis(pad)
    except ValueError:
        from .native_obround_pattern_live_outline import measured
        _, points, _ = measured(sk)
        upper=[(x,y,pad.Length.Value) for x,y,z in points[3:5]]
        edge, reverse = pattern_axis(pad,upper)
    require(pat.TypeId == "PartDesign::LinearPattern" and pat.Mode == "Spacing"
            and not pat.ExpressionEngine and pat.Occurrences == 2 and pat.Occurrences2 == 1
            and pat.Originals == [pocket] and pat.BaseFeature == pocket and pat.Direction and pat.Direction[0] == pad
            and (list(pat.Direction[1]),pat.Reversed) == ([edge],reverse),
            "Keep the two-instance Pocket pattern on the original upper stock edge")
    if len(items) == 6:
        mirror = items[5]
        require(is_pattern_mirror(mirror) and mirror.BaseFeature == pat and mirror.Originals == [pat]
                and not mirror.GeometryPattern, "The original Mirror must still select the pattern")
    allow = {body.Name:{"Shape"},sk.Name:{"Shape"},circle.Name:{"Shape"},
             pad.Name:{"Shape","AddSubShape"},pocket.Name:{"Shape","AddSubShape"},
             pat.Name:{"Shape","AddSubShape","Offset","Length"}}
    if len(items) == 6:
        allow[items[5].Name] = {"Shape"}
    allow.update({o.Name:{"Shape"} for o in body.Group if o.TypeId == "PartDesign::Plane"})
    normalize = {o.Name:_origin_axis for o in body.Origin.OriginFeatures if o.TypeId == "App::Line"}
    normalize[body.Name] = _body_touched
    if original_hole is not None:
        label, source = original_hole
        index, slot, _, _ = live_bore(sk,label)
        def original_stock_circle(root):
            bore_properties(root,label,index,slot,legacy_center=source[:2],legacy_radius=source[2])
            row = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain")[index]
            row.set("Value", format(source[3], ".16f"))
            # Moving the unconstrained bore can perturb the constrained lower
            # line's zero X coordinate by one stock-length rounding unit.
            if len(source)==5:
                for line in root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/LineSegment"):
                    if [float(line.get(k)) for k in ("StartY","StartZ","EndX","EndY","EndZ")] == [-5.,0.,20.,-5.,0.] and abs(float(line.get("StartX")))<1e-14:
                        line.set("StartX",format(source[4],".16f"))
        normalize[sk.Name] = original_stock_circle
    if original_outline is not None:
        from .native_obround_pattern_outline_state import restore
        state,points,span=original_outline
        require(original_hole is None,"Editing the stock span and through-hole together needs a qualified combined save")
        normalize[sk.Name] = lambda root: restore(root,state,points=points,span_mm=span)
    if original_size is not None or original_height is not None:
        def original_circle(root):
            if original_height is not None:
                frame = root.find(".//Property[@name='Placement']/PropertyPlacement")
                require(frame is not None and abs(float(frame.get("Pz")) - pad.Length.Value) < 1e-7,
                        "The face-mounted Pocket sketch no longer follows the Pad top")
                frame.set("Pz", format(original_height, ".16f"))
            if original_size is None:
                return
            circles = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/Circle")
            rows = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain")
            require(len(circles) == len(rows) == 1 and rows[0].get("Type") == "18"
                    and rows[0].get("First") == "0" and rows[0].get("IsDriving") == "1",
                    "The original diameter must still drive the Pocket sketch circle")
            circles[0].set("Radius", format(original_size[0], ".16f"))
            rows[0].set("Value", format(original_size[1], ".16f"))
        normalize[circle.Name] = original_circle
    if original_height is not None:
        def original_pad_height(root):
            length = root.find(".//Property[@name='Length']/Float")
            require(length is not None and abs(float(length.get("value")) - pad.Length.Value) < 1e-7,
                    "The original stock Pad has an inconsistent length")
            length.set("value", format(original_height, ".16f"))
        normalize[pad.Name] = original_pad_height
    if original_depth is not None:
        def original_pocket_depth(root):
            length = root.find(".//Property[@name='Length']/Float")
            require(length is not None and abs(float(length.get("value")) - pocket.Length.Value) < 1e-7,
                    "The saved Pocket has an inconsistent depth")
            length.set("value", format(original_depth, ".16f"))
        normalize[pocket.Name] = original_pocket_depth
    if following:
        from .native_obround_pocket_profile import project_appended
        project_appended(normalize,body,pat,following)
    omit = (*_default_tree_rows(doc,body),*restored_display_rows(doc,body),*(o.Name for o in following))
    from .native_obround_origin_view import append_signature
    options = dict(editable_properties=allow, property_normalizers=normalize, omitted_objects=omit,
                   stable_body_link=True, stable_planar_attacher=True)
    return append_signature(doc, body, _model_state, options,
                            doc.Meta.get(STATE) if following or original_depth is not None else None,
                            terminal_pattern=pat if not following and body.Tip == pat else None), pat.Offset.Value


def remember(doc,body,path,tree):
    try:
        chain = definition(tree)
        signature,pitch = fingerprint(doc,body)
        stock = _saved_stock(stack(body)[0],_original_hole(chain)[0])
        require(abs(chain[4]["D1Spacing"]-pitch)<1e-7, "The imported pattern spacing differs from its native dimension")
    except (ValueError,RuntimeError,KeyError,TypeError,IndexError,AttributeError):
        return
    sketch = stack(body)[2]
    from .native_obround_pattern_live_outline import measured
    try:
        outline,_,_=measured(stack(body)[0])
    except (ValueError,RuntimeError,IndexError,TypeError):
        outline=None
    doc.Meta = {**doc.Meta,MARKER:sha256(Path(path).read_bytes()).hexdigest(),STATE:signature,
                STOCK_BORE:json.dumps(stock),
                **({STOCK_OUTLINE:json.dumps(outline)} if outline is not None else {}),
                SKETCH_SIZE:json.dumps([sketch.Geometry[0].Radius,sketch.Constraints[0].Value])}


def _local_annotations(data,stem,chain):
    rows = read_hash_rows(data)[::-1]
    require(len(rows)==12 and _database(rows)[15:]==data[15:], "Unexpected native annotation store")
    sk,pad,circle,pocket,pattern = chain[:5]
    owners = {name+"@"+sk["name"]:{"Distance":10,"Radius":11,"Diameter":12}[kind]
              for name,kind,_,_ in sk["sketch"]["native_obround_drivers"]}
    owners.update({c["name"]:13 for c in circle["dimensions"]})
    for feature in (pad,pocket):
        owners.update({c["name"]:0 for c in feature["dimensions"]})
    owners.update({f"D{i}@"+pattern["name"]:0 for i in range(1,7)})
    changed = []
    for key,row in rows:
        require(str(UUID(key.decode())).encode() == key and row.startswith(_ROW_HEAD) and row.count(_OWNER_FIELD)==1,
                "Unexpected native pattern annotation")
        caption,_ = _string(row,len(_ROW_HEAD))
        require(caption.decode() in owners,"Unknown native pattern dimension")
        bare = f"<objID={owners.pop(caption.decode())}>".encode()
        at = row.index(_OWNER_FIELD)+len(_OWNER_FIELD)
        ref,end = _string(row,at)
        if ref != bare:
            require(ref == bare+_CONFIG+(stem+".SLDPRT>").encode(),"An annotation belongs to another native file")
            row = row[:at]+caption_string(bare)+row[end:]
        changed.append((key,row))
    require(not owners,"Missing a native pattern dimension")
    return data if changed == rows else _pack(data,changed)


def _named(base,updated,chain,target):
    named = model_leaf(updated,target.name)
    stem,named[CONFIG] = reframe_title(updated[CONFIG],named[CONFIG],solid_features=len(chain)-2)
    named[MANAGER],manager_stem = _model_handle(updated[MANAGER],target.name)
    require(manager_stem==stem, "The native model and document manager refer to different parts")
    generated = _wide(stem+"@User Generated")
    if stem != target.stem and generated in named[MANAGER]:
        require(named[MANAGER].count(generated)==1,"Ambiguous filename in the generated appearance")
        named[MANAGER] = named[MANAGER].replace(generated,_wide(target.stem+"@User Generated"))
    named[PMI] = _local_annotations(updated[PMI],stem,chain)
    named[INDEX] = _index(base[INDEX],target.name,document_stamp(base),document_stamp(updated))
    if FILE_INFO in base:
        named[FILE_INFO] = rewrite_file_identity(base[FILE_INFO],target.name)
    return named


def _features(streams, tree, doc, body):
    from . import native_obround_pocket_state as pocket_state
    from .native_obround_pattern_insert import insert_mirror, insert_pattern
    from .native_obround_pattern_structure import insert_mirror_records, insert_pattern_records
    from .native_corner_pattern_append import check_pattern_options
    from math import dist

    items = stack(body)
    require(len(items) in (5,6), "Use the circular Pocket pattern with one optional Mirror")
    sketch,pad,_,pocket,pattern = items[:5]
    live_hash,pitch = fingerprint(doc,body)
    check_pattern_options(pattern)
    require(not pattern.Suppressed and not pattern.Label2 and pattern.Placement.isIdentity()
            and all(abs(float(v)+1) < 1e-8 for v in pattern.Spacings), "Use a regular native feature pattern")
    chain = [f for f in tree["features"] if f.get("kind") != "plane"]
    count = len(chain)
    require(count <= len(items), "Removing native operations is outside this writer")
    if len(items)>count:
        # New objects have no original fingerprint. Check their material and persistent options.
        import Materials
        from swstyle.material import DEFAULT_UUID
        default = Materials.MaterialManager().getMaterial(DEFAULT_UUID)
        for o in items[count:]:
            allowed = {"Originals","MirrorPlane","GeometryPattern"} if is_pattern_mirror(o) else set()
            require(not o.Label2 and o.ShapeMaterial.UUID == DEFAULT_UUID
                    and o.ShapeMaterial.PhysicalProperties == default.PhysicalProperties and not o.ExpressionEngine
                    and all(prop in allowed or 21 not in o.getPropertyStatus(prop) or "Transient" in o.getTypeOfProperty(prop)
                            for prop in o.PropertiesList), "The new pattern or Mirror has unsupported properties")
    if count == 4:
        parent,child = pocket_state.definition(tree)
        before,live = pocket_state.fingerprint(doc,body,bore_name=parent.bore,following=items[4:])
        _,_,bore,xy = live_bore(sketch,parent.bore)
        require(before==doc.Meta.get(pocket_state.STATE) and abs(parent.diameter_mm-bore)<1e-7
                and dist(parent.center_mm,xy)<1e-7 and abs(parent.depth_mm-pad.Length.Value)<1e-7
                and pocket_state.equivalent(live,child), "The original Pad or Pocket changed outside this pattern insertion")
        delta,stamp = insert_pattern_records(streams,pitch_mm=pitch,pattern_name=pattern.Label)
        updated = {**streams,**delta,PARTITION:insert_pattern(streams[PARTITION],pitch_mm=pitch,
                   pattern_name=pattern.Label,feature_timestamp=stamp)}
        chain.append({"name":pattern.Label})
    else:
        chain = list(definition(tree))
        appended = items[count:]
        old_height = chain[1]["depth"]
        height = pad.Length.Value
        from .native_obround_pattern_live_outline import measured
        try:
            live_outline=measured(sketch)
        except (ValueError,RuntimeError,IndexError,TypeError):
            live_outline=None
        if live_outline is not None:
            from .native_obround_pattern_outline_state import points_mm,recover_canonical
            from .native_obround_pattern_outline_records import resize_outline
            from .sldtree.archive import read_names
            from .sldtree.obround_outline import stock_outline
            refs={n.object_id:n.offset for n in read_names(streams[HISTORY]) if n.object_id is not None}
            previous=stock_outline(streams[HISTORY][refs[26]:refs[35]])
            live_state,points,span=live_outline
            source_mm=[(x*1000,y*1000,0.) for x,y in previous]
            changed=any(dist(p,q)>1e-8 for p,q in zip(points,source_mm,strict=True))
            standard=((0.,-.005),(.020,-.005),(.020,0.),(.020,.005),(0.,.005),(0.,0.))
            nonstandard=any(dist(p,q)>1e-11 for p,q in zip(previous,standard))
            if changed or nonstandard:
                old_pitch=chain[4]["D1Spacing"]
                require(not appended and abs(height-old_height)<1e-8 and abs(old_pitch-pitch)<1e-8
                        and abs(pocket.Length.Value-chain[3]["depth"])<1e-8,
                        "A reshaped stock outline currently supports the existing Pad height, Pocket depth and pattern settings")
                baseline=json.loads(doc.Meta[SKETCH_SIZE])
                require(abs(items[2].Geometry[0].Radius-baseline[0])<1e-8 and
                        abs(items[2].Constraints[0].Value-baseline[1])<1e-8,
                        "A reshaped stock outline currently requires the original blind-hole diameter")
                def source_signature(source):
                    return fingerprint(doc,body,original_outline=(source,points,span),
                                       original_size=baseline,original_depth=chain[3]["depth"])[0]
                if STOCK_OUTLINE in doc.Meta:
                    source_state=json.loads(doc.Meta[STOCK_OUTLINE])
                else:
                    _,bore,size=_original_hole(chain)
                    fallback=[*bore["center"][:2],bore["radius"],size]
                    saved_bore=json.loads(doc.Meta.get(STOCK_BORE,json.dumps(fallback)))
                    source_state=recover_canonical(source_mm,live_state["label"],saved_bore,
                                   expected_digest=doc.Meta.get(STATE),fingerprint=source_signature)
                require(all(dist(p,q)<1e-8 for p,q in zip(points_mm(source_state),source_mm,strict=True)),
                        "The original stock outline differs from the native sketch")
                signature=source_signature(source_state)
                require(signature==doc.Meta.get(STATE),"A feature or source property outside the original stock outline changed")
                target_points=tuple((x/1000,y/1000) for x,y,z in points)
                updated=resize_outline(streams,before_points_m=previous,after_points_m=target_points,
                                       after_span_m=span/1000,pitch_mm=pitch) if changed else streams
                return updated,chain,live_hash,pitch
        bore_name, native_bore, old_bore_size = _original_hole(chain)
        old_xy = native_bore["center"][:2]
        _,_,bore_size,xy = live_bore(sketch,bore_name)
        moved_bore = dist(xy,old_xy)>1e-8 or abs(bore_size-old_bore_size)>1e-8
        saved_bore = None
        if moved_bore:
            default = [*old_xy, native_bore["radius"], old_bore_size]
            saved_bore = json.loads(doc.Meta.get(STOCK_BORE,json.dumps(default)))
            require(len(saved_bore) in (4,5) and all(abs(a-b)<1e-7 for a,b in zip(default,saved_bore))
                    and (len(saved_bore)==4 or abs(saved_bore[4])<1e-14),
                    "The original bore dimension or center differs from its native sketch")
        from .native_obround_pattern_bore import is_original_stock_bore
        from .native_obround_pattern_bore_records import stock_bore
        source_center,_,source_radius = stock_bore(streams[HISTORY])
        canonical = is_original_stock_bore(source_center,source_radius)
        old_depth = chain[3]["depth"]
        depth = pocket.Length.Value
        profile = items[2]
        original_diameter = chain[2]["dimensions"][0]["system_value"] * 1000
        require(len(profile.Constraints) == 1 and profile.Constraints[0].Type == "Diameter"
                and profile.Constraints[0].First == 0 and profile.getDriving(0) and profile.GeometryCount == 1,
                "Keep the driving diameter on the original Pocket circle")
        diameter = profile.Constraints[0].Value
        require(abs(2 * profile.Geometry[0].Radius - diameter) < 1e-7,
                "The Pocket sketch and its diameter disagree")
        changed_diameter = abs(original_diameter - diameter) > 1e-10
        source_radius = chain[2]["sketch"]["segments"][0]["radius"]
        original_size = json.loads(doc.Meta.get(SKETCH_SIZE, json.dumps([source_radius,original_diameter])))
        require(len(original_size) == 2 and abs(original_size[0] - source_radius) < 1e-7
                and abs(original_size[1] - original_diameter) < 1e-7,
                "The saved original sketch size differs from its native dimension")
        options = dict(following=appended, original_depth=old_depth, original_size=original_size,
                       original_height=old_height if height != old_height else None)
        before,_ = fingerprint(doc,body,**options,
                               original_hole=(bore_name,saved_bore) if moved_bore else None)
        if moved_bore and len(saved_bore)==4 and before!=doc.Meta.get(STATE):
            # Earlier FCStd documents did not serialize the lower endpoint's
            # roundoff. Accept either observed zero only if the entire saved
            # property fingerprint, including every other endpoint, matches.
            for original_x in (0.,-8.881784197001252e-16):
                before,_ = fingerprint(doc,body,**options,original_hole=(bore_name,[*saved_bore,original_x]))
                if before==doc.Meta.get(STATE):
                    break
        require(before==doc.Meta.get(STATE), "An original feature changed outside the Pocket diameter or depth, stock bore or height, or pattern spacing")
        old = chain[4]["D1Spacing"]
        updated = resize(streams, before_pitch_mm=old, after_pitch_mm=pitch,
                         before_height_mm=old_height, after_height_mm=height,
                         before_depth_mm=old_depth, after_depth_mm=depth,
                         before_diameter_mm=original_diameter,
                         after_diameter_mm=diameter if changed_diameter else original_diameter,
                         stock_hole=(xy,bore_size) if moved_bore or not canonical else None)
    if len(items)==6 and len(chain)==5:
        mirror = items[5]
        plane,subs = mirror.MirrorPlane
        native_plane = next((f for f in tree["features"] if f.get("kind")=="plane" and f["name"]==plane.Label),None)
        require(not any(subs) and ((plane in body.Origin.OriginFeatures and plane.Role=="XZ_Plane")
                or (plane in body.Group and plane.TypeId=="PartDesign::Plane" and native_plane
                    and native_plane["origin"]==[0,0,0] and abs(native_plane["rotation"][7])>1-1e-12)),
                "Use the original XZ plane for the obround pattern Mirror")
        delta,stamp = insert_mirror_records(updated,pitch_mm=pitch,mirror_name=mirror.Label)
        updated = {**updated,**delta,PARTITION:insert_mirror(updated[PARTITION],pitch_mm=pitch,
                   mirror_name=mirror.Label,feature_timestamp=stamp)}
        chain.append({"name":mirror.Label})
    return updated,chain,live_hash,pitch


def write(doc,body,source,target,same_solid):
    from . import native_obround_pocket_state as pocket_state
    _check_leaf(target.name)
    raw = source.read_bytes()
    marker = MARKER if doc.Meta.get(MARKER) else pocket_state.MARKER
    require(sha256(raw).hexdigest()==doc.Meta[marker], "The original obround changed on disk")
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    base = {k:v.expanded for k,v in archive.streams.items()}
    require(format_from_streams(base)==17000 and base["Header2"]==base[HEADER] and
            {k for k in base if k.startswith("Contents/Config-") and k.endswith(("-Partition","-ResolvedFeatures"))}
            == {PARTITION,HISTORY},"Expected a 2024 part with one editable configuration")
    updated,chain,signature,pitch = _features(base,read_tree(str(source)),doc,body)
    named = _named(base,updated,chain,target)
    changed = {k:v for k,v in named.items() if v!=base.get(k)}
    output = codec["rewrite_archive"](archive,changed,relocate=True)
    if named[PARTITION]!=base[PARTITION]:
        output = omit_display(codec,codec["parse_archive"](output))
        output = omit_stale_thumbnails(codec,codec["parse_archive"](output))
    with target.open("xb") as f:
        f.write(output)
    result = definition(read_tree(str(target)))
    require([r["name"] for r in result]==[r["name"] for r in chain]
            and abs(result[4]["D1Spacing"]-pitch)<1e-7
            and abs(result[1]["depth"]-stack(body)[1].Length.Value)<1e-7
            and abs(result[3]["depth"]-stack(body)[3].Length.Value)<1e-7 and same_solid(body,target),
            "The saved obround pattern tree or solid differs from FreeCAD")
    sketch = stack(body)[2]
    bore_name, read_circle, bore = _original_hole(result)
    original = _saved_stock(stack(body)[0],bore_name)
    require(all(abs(a-b)<1e-7 for a,b in zip(original, [*read_circle["center"][:2],read_circle["radius"],bore])),
            "The saved stock bore differs from its original driving sketch")
    require(abs(result[2]["dimensions"][0]["system_value"]*1000 - sketch.Constraints[0].Value) < 1e-7,
            "The saved Pocket diameter differs from its driving sketch dimension")
    outline={}
    from .native_obround_pattern_live_outline import measured
    try:
        value,_,_=measured(stack(body)[0])
        outline={STOCK_OUTLINE:json.dumps(value)}
    except (ValueError,RuntimeError,TypeError,IndexError):
        pass
    return {MARKER:sha256(output).hexdigest(),STATE:signature,**outline,
            STOCK_BORE:json.dumps(original),
            SKETCH_SIZE:json.dumps([sketch.Geometry[0].Radius,sketch.Constraints[0].Value])}

