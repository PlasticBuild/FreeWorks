"""Read the measured native region graph for the four-boss Exercise 18 part."""

from math import isclose
from struct import pack, unpack_from

from .center_contours import blind_depth
from .selected_contour_records import ContourCursor, declaration, node_name


# The first chooser's region IDs. Trim triples name the active, previous and next sketch segments.
# The second tuple is the native bounding check, in model meters.
BASE_REGIONS = {
    1: (((24,26,19),(19,20,26),(26,21,20),(20,1,21),(21,4,1),(1,3,4),(4,24,3),(3,19,24),(7,7,7),(8,8,8)),
        (-.05090460979083078,0,0,.10620862441008315)),
    2: (((22,25,17),(17,18,25),(25,23,18),(18,3,23),(23,2,3),(3,1,2),(2,22,1),(1,17,22),(6,6,6),(5,5,5)),
        (.05090460979083078,0,0,.10620862441008315)),
    3: (((16,16,16),)*8, (0,0,0,.07778174593052023)),
    4: (((17,22,16),(16,17,22),(22,16,17)), (.016930164129829648,.018419849875069987,0,.022832316844062377)),
    5: (((20,17,16),(16,22,17),(17,1,22),(22,21,1),(1,20,21),(21,16,20)),
        (0,.030127605714754327,0,.04383586325646921)),
    6: (((21,20,16),(16,21,20),(20,16,21)), (-.01693016412982965,.018419849875069987,0,.022832316844062377)),
    7: (((20,19,26),(26,24,19),(19,16,24),(24,21,16),(16,20,21),(21,26,20)),
        (-.041227672451217806,0,0,.06088625551193071)),
    8: (((19,24,16),(16,19,24),(24,16,19)), (-.016930164129829648,-.018419849875069987,0,.022832316844062377)),
    9: (((18,19,16),(16,24,19),(19,3,24),(24,23,3),(3,18,23),(23,16,18)),
        (0,-.030127605714754327,0,.04383586325646921)),
    10: (((23,18,16),(16,23,18),(18,16,23)), (.01693016412982965,-.018419849875069987,0,.022832316844062377)),
    11: (((18,17,25),(25,22,17),(17,16,22),(22,23,16),(16,18,23),(23,25,18)),
         (.041227672451217806,0,0,.06088625551193071)),
}
_ORIGINAL_OUTSIDE = (((4,2,3),(3,1,2),(2,4,1),(1,3,4),(8,8,8),(7,7,7),(6,6,6),(5,5,5)),
                     (0,0,0,.19170811146114813))
_ORIGINAL_DISK = (((16,16,16),), BASE_REGIONS[3][1])
_LATERAL_GROUPS = (4, 11, 10, 6, 7, 8)
_LINE = pack("<2HiI", 0x80c6, 0, -1, 0)
TAB_HISTORY = {114078: 179, 93646: 147, 93638: 139}
CENTER_CUT_HISTORY = {101959: 479, 101944: 463, 101897: 415}
DRILLED_HISTORY = {136959: 617, 136993: 659, 137000: 665}
_PERSISTED_BASE = {100000: (1, _ORIGINAL_OUTSIDE), 100001: (2, _ORIGINAL_DISK),
                   100002: (1, BASE_REGIONS[1]), 100003: (2, BASE_REGIONS[2]),
                   100004: (4, BASE_REGIONS[4]), 100005: (5, BASE_REGIONS[5]),
                   100006: (6, BASE_REGIONS[6]), 100007: (7, BASE_REGIONS[7]),
                   100008: (8, BASE_REGIONS[8]), 100009: (10, BASE_REGIONS[10]), 100010: (11, BASE_REGIONS[11])}


def annuli():
    coords = (0.06433941090877615, 0.020478801107224796)
    return {group: (tuple((edge,) * 3 for edge in (4+group, 11+group)),
                    (coords[0] if group <= 2 else -coords[0], coords[1] if group % 2 else -coords[1], 0,
                     0.0282842712474619)) for group in range(1, 5)}


def region(cursor, owner, *, saved=False):
    head = cursor.peek_word()
    count_at = cursor.offset + (20 if head == 0xffff else 2)
    cursor.require(count_at + 2 <= cursor.limit, "Truncated native contour count")
    count, = unpack_from("<H", cursor.payload, count_at)
    cursor.require(1 <= count <= 10, "Unsupported native region trim count")
    rec = cursor.region(count)
    cursor.require(cursor.word() == 1, "Expected one bound for the selected region")
    bounds = cursor.bounds_header()
    tag, bound_owner, group, padding, _flags = cursor.read("IHI12sI")
    cursor.require((tag, bound_owner, padding) == (1, owner, bytes(12)), "Invalid native selected-region owner")
    if saved:
        link, identity = cursor.read("HI")
        cursor.require(link == 1, "Missing native persisted region index")
    else:
        identity = group
    return identity, group, rec, bounds


def table(cursor, owner, expected, *, saved=False):
    seen = set()
    for _ in expected:
        key, group, rec, bounds = region(cursor, owner, saved=saved)
        cursor.require(key in expected and key not in seen, "Unexpected or duplicate region identity")
        seen.add(key)
        expected_group, (target_refs, target_bounds) = expected[key]
        cursor.require(group == expected_group and rec.trim_references == target_refs and
                       all(isclose(a,b,abs_tol=1e-13,rel_tol=0) for a,b in zip(bounds,target_bounds,strict=True)),
                       "Native trim and bound data disagree with the measured region graph")
        if len(target_refs) == 8 and target_refs[0] == (16,16,16):
            cursor.require(rec.reference_headers == tuple((8,i,0x304) for i in range(8)),
                           "The center disk lacks its eight authenticated split boundaries")


def chooser(cursor, start, index, count):
    cursor.offset, cursor.next_index = start, index
    cursor.object("moContourChooser_c")
    cursor.require(cursor.word() == count, "Unexpected native chooser region count")


def saved_prefix(cursor, owner, preceding, count, line=_LINE):
    cursor.require(cursor.read("IHI IHIH") == (1, owner, 0, 1, 0, preceding, 3), "Invalid alias chooser tail")
    cursor.require(cursor.take(len(line)) == line, "Invalid shared sketch line support")
    cursor.require(cursor.read("IH") == (100000 + count, count), "Unexpected persisted region count")
    cursor.next_index += 1


def _numbered(table_values, *, saved=False):
    return {(100000 + key - 1 if saved else key): (key, value) for key, value in table_values.items()}


def read_lateral_depths(payload, names, scalars):
    tabs = len(payload) in TAB_HISTORY
    cut = len(payload) in CENTER_CUT_HISTORY
    drill = len(payload) in DRILLED_HISTORY
    if drill:
        roster_delta, sketch_delta, header = 19, 595, (117,27)
    elif cut:
        roster_delta, sketch_delta, header = 11, 357, (115,25)
    elif tabs:
        roster_delta, sketch_delta, header = 4, 119, (114,23)
    else:
        roster_delta, sketch_delta, header = 0, 0, (113,22)
    if (len(payload) not in (132142,78706,78750,*TAB_HISTORY,*CENTER_CUT_HISTORY,*DRILLED_HISTORY) or
            not payload.startswith(pack("<IH",*header))):
        raise ValueError("Unsupported four-boss history layout")
    compact = len(payload) != 132142
    # The compact layouts share the region graph with different owner strings and archive indices.
    shift = (DRILLED_HISTORY[len(payload)] if drill else CENTER_CUT_HISTORY[len(payload)] if cut else
             TAB_HISTORY.get(len(payload),len(payload)-78706) if compact else 0)
    first, second, third, fourth = ((54467+shift,57501+shift,63861+shift,67209+shift) if compact else
                                    (88703,91737,102897,106245))
    ice_alias = pack("<H",0x86ba+roster_delta if compact else 0x8882)
    controls = ((first,declaration("moExtrusion_c"),1),(second,declaration("moICE_c"),2),
                (third,ice_alias,3),(fourth,ice_alias,4))
    if not all(payload.startswith(prefix + node_name(f"Boss-Extrude{boss}"), at) for at,prefix,boss in controls):
        raise ValueError("Native chooser records do not follow the measured extrusions")
    for node, alias in ((second+73,"Sketch1<8>"),(third+62,"Sketch1<9>"),(fourth+62,"Sketch1<10>")):
        if not payload.startswith(pack("<H",0x80c2+roster_delta) + node_name(alias), node):
            raise ValueError("Invalid shared Sketch1 occurrence")
    chooser2, chooser3, chooser4 = second+280, third+269, fourth+273
    primary_owner = 195 + roster_delta
    for at, predecessor in ((chooser2,7),(chooser3,8),(chooser4,9)):
        if unpack_from("<IH",payload,at-6) != (predecessor,primary_owner):
            raise ValueError("Chooser fails to bind authoritative Sketch1")
    if (not payload.startswith(declaration("moProfileFeature_c") + node_name("Sketch1"),6192+sketch_delta) or
            unpack_from("<I",payload,6244+sketch_delta) != (26,) or unpack_from("<H",payload,first+79) != (primary_owner,)):
        raise ValueError("The first profile is not owned by original Sketch1 ID 26")
    depth_offsets = (56335+shift,62714+shift,66062+shift,77555+shift) if compact else (90571,101750,105098,130991)
    output = tuple(blind_depth(payload,names,scalars,offset,identity) for offset,identity in
                   zip(depth_offsets,(74,80,87,94),strict=True))
    if not 0 < output[1] < output[0] < output[3] < output[2]:
        raise ValueError("The lateral Pad must be between base and center heights")

    line = pack("<2HiI",0x80c6+roster_delta,0,-1,0)
    cursor = ContourCursor(payload,32308+sketch_delta,len(payload),404+roster_delta,
                           max_segment=30 if tabs or cut or drill else 28,split_edges=True)
    cursor.require(cursor.read("IH") == (100011,11),"Expected eleven persistently selected base regions")
    table(cursor,primary_owner,_PERSISTED_BASE,saved=True)
    end_first_saved = 42656+shift if compact else 57692
    cursor.require(cursor.offset == end_first_saved and cursor.take(len(line)) == line, "Unexpected base region extent")
    chooser(cursor,end_first_saved+167,cursor.next_index+3,11)
    table(cursor,primary_owner,_numbered(BASE_REGIONS))
    cursor.require(cursor.offset == (53219+shift if compact else 87455),"Unexpected base chooser extent")

    compact_owners = (1725+roster_delta,1936+roster_delta,1985+roster_delta)
    owner2, owner3, owner4 = compact_owners if compact else (2181,2456,2505)
    chooser(cursor,chooser2,owner2+2,4)
    annular_regions = annuli()
    table(cursor,owner2,_numbered(annular_regions))
    saved_prefix(cursor,owner2,0 if compact else 7,4,line)
    table(cursor,owner2,_numbered(annular_regions,saved=True),saved=True)
    cursor.require(cursor.offset == (60809+shift if compact else 99845),"Unexpected annulus chooser extent")

    chooser(cursor,chooser3,owner3+2,0)
    cursor.require(cursor.read("IHIIH") == (1,owner3,1,2,1), "Invalid center whole-contour header")
    cursor.object("suObArray")
    cursor.require(cursor.word() == 1, "Expected one center sketch chain")
    cursor.require(cursor.read("HHIHI6I") == (0x818e+roster_delta,1,16,1,0,1,0xffffffff,0xffffffff,0xffffffff,5,5),
                   "The center chooser does not select original circle segment 16")
    cursor.require(cursor.unicode() == "" and cursor.read("HI") == (0,1) and cursor.take(20) == bytes(20),
                   "Invalid center sketch chain tail")
    cursor.require(cursor.offset == chooser3+105, "Unexpected center chooser extent")

    chooser(cursor,chooser4,owner4+2,6)
    lateral_regions = {index: BASE_REGIONS[group] for index,group in enumerate(_LATERAL_GROUPS,1)}
    table(cursor,owner4,_numbered(lateral_regions))
    saved_prefix(cursor,owner4,0 if compact else 9,6,line)
    table(cursor,owner4,_numbered(lateral_regions,saved=True),saved=True)
    cursor.require(cursor.offset == (75602+shift if compact else 129038),"Unexpected lateral chooser extent")
    return output, cursor
