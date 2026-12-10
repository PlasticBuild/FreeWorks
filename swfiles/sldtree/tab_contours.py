"""Authenticate the eight upright-tab regions on the measured fifth Pad."""

from struct import pack, unpack_from

from .center_contours import blind_depth
from .lateral_contours import BASE_REGIONS, DRILLED_HISTORY, _numbered, chooser, saved_prefix, table
from .selected_contour_records import node_name


_UPPER_TAB = (((22,21,27),(27,1,21),(21,22,1),(1,27,22),(30,30,30)),
              (0,.0465,0,.0324311298264211))
_LOWER_TAB = (((24,23,28),(28,3,23),(23,24,3),(3,28,24),(29,29,29)),
              (0,-.0465,0,.0324311298264211))
_TAB_REGIONS = {1:BASE_REGIONS[4],2:BASE_REGIONS[5],3:BASE_REGIONS[6],4:_UPPER_TAB,
                5:BASE_REGIONS[10],6:BASE_REGIONS[9],7:BASE_REGIONS[8],8:_LOWER_TAB}
_LINE = pack("<2HiI",0x80ca,0,-1,0)
_OWNER = 2501


def read_tab_depth(cursor, names, scalars, *, predecessor_depth, base_depth):
    payload = cursor.payload
    roster_delta = 0
    if len(payload) == 114078:
        feature, choice_end, saved_end, scalar_at, preceding_count = 78881,95018,110966,112927,10
    elif len(payload) in (93646,93638):
        shift = len(payload)-93646
        feature, choice_end, saved_end, scalar_at, preceding_count = 78849+shift,84786+shift,90534+shift,92495+shift,0
    elif len(payload) in (101959,101944,101897):
        roster_delta = 7
        shift = {101959:332,101944:316,101897:268}[len(payload)]
        feature, choice_end, saved_end, scalar_at, preceding_count = 78849+shift,84786+shift,90534+shift,92495+shift,0
    elif len(payload) in DRILLED_HISTORY:
        roster_delta = 15
        shift = DRILLED_HISTORY[len(payload)]-147
        feature, choice_end, saved_end, scalar_at, preceding_count = 78849+shift,84786+shift,90534+shift,92495+shift,0
    else:
        raise ValueError("Unsupported fifth Pad history layout")
    selection = feature+273
    if (not payload.startswith(pack("<H",0x86be+roster_delta)+node_name("Boss-Extrude5"),feature) or
            not payload.startswith(pack("<H",0x80c6+roster_delta)+node_name("Sketch1<11>"),feature+62) or
            unpack_from("<IH",payload,selection-6) != (10,199+roster_delta)):
        raise ValueError("The fifth Pad does not bind the authoritative Sketch1")

    owner = _OWNER+roster_delta
    chooser(cursor,selection,owner+2,8)
    table(cursor,owner,_numbered(_TAB_REGIONS))
    cursor.require(cursor.offset == choice_end,"Unexpected upright-tab chooser extent")
    line = pack("<2HiI",0x80ca+roster_delta,0,-1,0) if roster_delta else _LINE
    saved_prefix(cursor,owner,preceding_count,8,line)
    table(cursor,owner,_numbered(_TAB_REGIONS,saved=True),saved=True)
    cursor.require(cursor.offset == saved_end,"Unexpected persisted upright-tab extent")
    depth = blind_depth(payload,names,scalars,scalar_at,101)
    cursor.require(base_depth < depth < predecessor_depth,"The upright-tab depth must remain between base and lateral Pad")
    return depth
