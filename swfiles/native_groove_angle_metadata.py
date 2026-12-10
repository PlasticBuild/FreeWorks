# SPDX-License-Identifier: LGPL-2.1-or-later
"""Driving D1 of a stock sketch-based Groove following an independent Revolution."""
from math import degrees, isclose, isfinite, pi, tau
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from

from .native_counterbore_pmi import PMI, caption_offset
from .native_partial_revolve_parameters import HISTORY, KEYWORDS, Sweep, edit_keywords, require
from .native_patterned_pmi import read_hash_rows
from .native_revolution_angle_record import _bind_display, _rewrite_bound_display, read_angle
from .sldtree import sketch_markers
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.keywords import _parse_xml
from .sldtree.operations import _turn_axis_sites
from .sldtree.stock_axis import read_stock_axis


def read_groove(data):
    """Return separate additive and subtractive angle owners and validate both source axes."""
    first = read_angle(data,feature_id=31)
    require(first.name=="Cutting jig blank" and first.dimension_id==27 and
            isclose(first.radians,tau,abs_tol=1e-13,rel_tol=0), "The original additive Revolution changed")
    names = read_names(data)
    classes = read_classes(data)
    selected = [n for n in names if n.object_id in (26,31,32,37)]
    require([(n.object_id,n.value) for n in selected] ==
            [(26,"Sketch1"),(31,first.name),(32,"Profil gorge"),(37,"Rainure 径")] and
            not any(n.object_id for n in names if n.offset > selected[-1].offset),
            "Unrecognized source sketch and revolved cut ownership")
    def bound_axis(owner, end, profile, origin_y, length):
        sites = _turn_axis_sites(data,owner.offset,end)
        require(len(sites)==1 and not sites[0][0], "The stock Revolution has an ambiguous turn or direction")
        site = sites[0][1]
        axis = read_stock_axis(data,owner,end,names,classes,17000,sketch_markers,axis_offset=site)
        require(axis["profile_id"]==profile and axis["entity_index"]==4 and
                axis["origin_mm"]==[0.,origin_y,0.] and axis["direction"]==[0.,1.,0.] and
                axis["length_mm"]==length, "The Revolution uses a different source construction line")
        return site, axis
    bound_axis(selected[1],selected[2].offset,26,-3.,17.)
    owner = selected[3]
    site, axis = bound_axis(owner,len(data),32,-2.,14.)
    # The Cut's line reference and four dimension classes reuse the declarations
    # made by the preceding boss. An alias number alone cannot establish a type.
    dimensions = [d for d in read_scalars(data,names,sw_version=17000) if d.name_offset > owner.offset]
    require(len(dimensions)==1 and dimensions[0].object_id==33, "Unrecognized revolved cut dimension owner")
    scalar, = dimensions
    q = scalar.offset
    require(q==site+999 and scalar.name_offset==q-32 and
            any(n.offset==scalar.name_offset and n.value=="D1" for n in names),
            "The revolved cut has lost its driving D1")
    line_token, = unpack_from("<H",data,site)
    for delta,relative in ((-761,6),(-707,8),(-149,10),(-40,12),(-34,14)):
        require(unpack_from("<H",data,q+delta)[0]==line_token+relative,
                "The revolved cut references an unrelated angular class")
    require(data[q-759:q-707]==pack("<I24x2d8x",1,.01,.01) and data[q-38:q-34]==pack("<I",2),
            "Unrecognized blind end specification or native angular dimension mode")
    origin = tuple(value/1000 for value in axis["origin_mm"])
    cut = _bind_display(data,owner.object_id,owner.value,scalar.object_id,q-761,q,origin,tuple(axis["direction"]))
    return first,cut


def _local_leaf(streams):
    index = _parse_xml(streams["swXmlContents/Features"])
    files = index.findall("./{*}swHeader/{*}swFile")
    models = index.findall("./{*}swModelList/{*}swModel")
    configurations = index.findall("./{*}swConfigurationList/{*}swConfiguration")
    require(len(files)==len(models)==len(configurations)==1, "Expected one resolved native part and configuration")
    file, model, cfg = files[0], models[0], configurations[0]
    path = file.get("swPath","")
    leaf = PureWindowsPath(path)
    require(leaf.suffix.lower()==".sldprt" and file.get("swDocType")=="PART" and
            bool(file.get("id")) and bool(model.get("id")) and cfg.get("swModelRef")==model.get("id") and
            model.get("swName")==path and model.get("swFileRef")==file.get("id") and
            model.get("swConfigurationId")==cfg.get("swID")=="0" and
            model.get("swConfigurationName")==cfg.get("swName")=="Default" and
            cfg.get("swReference")==_parse_xml(streams[KEYWORDS]).get("Name")==leaf.stem,
            "The revolved cut annotation does not identify the current native part")
    return leaf.name


def rewrite_metadata(streams, target_degrees):
    """Return changed expanded history, PMI and keyword streams for the terminal Groove."""
    history = streams[HISTORY]
    boss, cut = read_groove(history)
    require(isfinite(target_degrees) and 90<degrees(cut.radians)<180 and 90<target_degrees<180,
            "The measured partial Groove needs a sweep between 90 and 180 degrees")
    new = target_degrees*pi/180
    if isclose(new,cut.radians,abs_tol=1e-14,rel_tol=0):
        new = cut.radians
    updated = _rewrite_bound_display(history,cut,new)
    leaf = _local_leaf(streams).encode()
    pmi = streams[PMI]
    rows = read_hash_rows(pmi)
    require(len(rows)==2, "Unexpected native Groove annotation roster")
    qualified = b"<objID=0><config Name=Default,ID=0><component Name="+leaf+b">"
    changes = {}
    for record in (boss,cut):
        caption = ("D1@"+record.name).encode()
        live = [row for _,row in rows if caption in row]
        require(len(live)==1, "The native angular annotation is missing from the active database")
        offset = caption_offset(pmi,caption,b"<DIM>",b"Angle",dimension_type=1,reference_owner=b"<objID=0>",
                                qualified_owner=qualified,object_id=0)
        require(unpack_from(">d",pmi,offset)[0]==record.radians, "The native PMI disagrees with its angular owner")
        if record==cut and new!=record.radians:
            out = bytearray(pmi)
            pack_into(">d",out,offset,new)
            changes[PMI] = bytes(out)
    boss_sweep = Sweep(boss.end_spec,boss.feature_id,boss.name,boss.radians)
    require(edit_keywords(streams[KEYWORDS],boss_sweep,boss.radians)==streams[KEYWORDS],
            "The untouched additive angle changed in the keyword index")
    sweep = Sweep(cut.end_spec,cut.feature_id,cut.name,cut.radians)
    kw = edit_keywords(streams[KEYWORDS],sweep,new,feature_type="Cut-Revolve")
    if updated!=history:
        changes[HISTORY] = updated
    if kw!=streams[KEYWORDS]:
        changes[KEYWORDS] = kw
    return changes
