"""Edit measured linear component pattern carriers and preserve unresolved caches."""

from hashlib import sha256
from math import isclose
from pathlib import Path
import re
from runpy import run_path
from struct import pack_into, unpack_from


from .native_linear_pattern_records import CONFIG, KEYS, RF, TREE, counted, inspect, need


CODEC = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"
SOURCE_SHA = "9ae0e0956e56aeb1cf52991a78aaddb38bfbc94527bf81eafa3b82662044e127"
RETURN_SHA = "ae0c2b132589322c34e2338a890b0b1a27b447790534a6cd983dcb8fd5f309d8"
LAYOUTS = {SOURCE_SHA: (110., 0), RETURN_SHA: (115., 14)}
PMI = "Contents/PMISemanticDataDB"
DISPLAY = "Contents/DisplayLists"
LIGHTWEIGHT = "Contents/Config-0-LWDATA"
HEADER = "Contents/Config-0-ModelHeader"
PATTERN_X = tuple(range(30, 46))
DISPLAY_X = (16000, 17058, 18116, 19174, 20232, 21292, 22352, 23412,
             24472, 25532, 26592, 27652, 28712, 29772, 30832, 31892)
MIN_X = {CONFIG: (16183, 16264), HEADER: (3734,), "Header2": (3734,), LIGHTWEIGHT: (52,), DISPLAY: (56, 4657)}


def near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-11)


def unique(raw, token):
    need(raw.count(token) == 1, "Native owner is not unique")
    return raw.index(token)


def number(value):
    return f"{value:.16g}".encode("ascii")


def raw_members(archive):
    return {name: value.expanded for name, value in archive.streams.items()}


def read_only_patch(raw, fields, fmt="<d"):
    updated = bytearray(raw)
    for offset, before, after in fields:
        old = unpack_from(fmt, raw, offset)[0]
        need(near(old, before), f"Unexpected native scalar {old} at {offset}")
        pack_into(fmt, updated, offset, after)
    return bytes(updated)


def xml_model_box(tag, values, expected):
    m = re.search(rb'\bswBoundingBox="([^"]+)"', tag)
    need(m is not None, "Missing typed model bounding box")
    numbers = m[1].split()
    need(len(numbers) == 6 and all(near(float(x), y) for x, y in zip(numbers, expected, strict=True)),
         "Unexpected native model bounding box")
    numbers[0] = number(values[0])
    return tag[:m.start(1)] + b" ".join(numbers) + tag[m.end(1):]


def patch_xml(raw, moves, old_bounds, new_bounds):
    ids = dict(moves)
    model_found = False

    def change(match):
        nonlocal model_found
        tag = match[0]
        if tag.startswith(b"<swModel ") and b' id="2"' in tag:
            need(not model_found and b'swName="patterndrivencomponentpattern"' in tag, "Ambiguous assembly model owner")
            model_found = True
            return xml_model_box(tag, new_bounds, old_bounds)
        identity = re.search(rb'\bswID="(\d+)"', tag)
        if not identity or int(identity[1]) not in ids:
            return tag
        before, after = ids.pop(int(identity[1]))
        m = re.search(rb'\bswTransform="([^"]+)"', tag)
        need(m is not None, "Missing saved occurrence transform")
        pose = m[1].split()
        need(len(pose) == 16 and near(float(pose[12]), before), "Unexpected saved occurrence transform")
        pose[12] = number(after)
        return tag[:m.start(1)] + b" ".join(pose) + tag[m.end(1):]

    updated = re.sub(rb'<sw(?:Model|Reference) [^>]+>', change, raw)
    need(model_found and not ids, "Incomplete native pattern XML occurrence roster")
    return updated


def patch_pmi(raw, old, new):
    owner = unique(raw, b"D3@LocalLPattern1")
    value = unique(raw[owner:owner+160], b"\xa5value\xcb") + owner + 7
    need(raw[value+8:].startswith(b"\xa7dimText\xa5<DIM>\xa7dimType\x01"),
         "Unexpected framed native D3 PMI parameter")
    return read_only_patch(raw, ((value, old, new),), ">d")


def measure_bounds(raw, shift=0):
    return (*unpack_from("<3d", raw, 16183 + shift), *unpack_from("<3d", raw, 16159 + shift))


def build(source, target_pitch_mm, *, codec=None):
    need(110.0 < target_pitch_mm <= 116.25, "Target outside the measured pitch interval")
    source_bytes = source.read_bytes()
    source_sha = sha256(source_bytes).hexdigest()
    need(source_sha in LAYOUTS, "Unqualified native pattern source")
    source_pitch_mm, record_shift = LAYOUTS[source_sha]
    if codec is None:
        codec = run_path(str(CODEC))
    archive = codec["parse_archive"](source_bytes)
    members = raw_members(archive)
    pattern = inspect(members)
    old = pattern["pitches_m"][0]
    new = target_pitch_mm / 1000.0
    need(near(old * 1000, source_pitch_mm) and pattern["feature_id"] == 22 and tuple(pattern["counts"]) == (5, 4) and
         pattern["logical_seed_ids"] == (9,) and pattern["seeds"][9]["id"] == 20 and
         all(near(a, b) for direction, expected in zip(pattern["directions"], ((-1., 0., 0.), (0., 1., 0.)), strict=True)
             for a, b in zip(direction, expected, strict=True)), "Unsupported native seed or parameter layout")
    moves = {row["occurrence"]["id"]: (row["occurrence"]["pose"][12], -row["index"][0] * new)
             for row in pattern["generated"] if row["index"][0] > 0}
    need(tuple(sorted(moves)) == PATTERN_X, "Incorrect affected occurrence IDs")
    pose_offsets = {}
    for row in pattern["generated"]:
        occ = row["occurrence"]
        if occ["id"] not in moves:
            continue
        token = counted(occ["alias"])
        need(members[CONFIG].count(token) == 2, "Missing duplicate typed instance alias")
        end = members[CONFIG].index(token) + len(token)
        need(members[CONFIG][end+137:end+145] == bytes.fromhex("0000010000000100"),
             "Missing saved native occurrence placement prefix")
        xyz = unpack_from("<3d", members[CONFIG], end + 145)
        need(all(near(a, b) for a, b in zip(xyz, occ["pose"][12:15], strict=True)),
             "Binary pattern occurrence position disagrees with XML")
        pose_offsets[occ["id"]] = end + 145

    bounds = measure_bounds(members[CONFIG], record_shift)
    new_min = bounds[0] + 4 * (old - new)
    updated_bounds = (new_min, *bounds[1:])
    index_owner = f'<Feature id="22" Name="LocalLPattern1" Type="LocalLPattern">'.encode("ascii")
    begin = unique(members[KEYS], index_owner)
    end = members[KEYS].index(b"</Feature>", begin)
    block = members[KEYS][begin:end]
    d3 = b'<Dimension Name="D3">' + number(source_pitch_mm) + b"</Dimension>"
    at = unique(block, d3) + begin
    word = b'<Dimension Name="D3">' + number(target_pitch_mm) + b"</Dimension>"
    d3_offset = pattern["native_dimensions"]["D3"]["offset"]
    need(d3_offset == 9155, "Unmeasured history pitch atom address")
    replacements = {
        RF: read_only_patch(members[RF], tuple((offset, old, new) for offset in (d3_offset, 9532, 9556))),
        CONFIG: read_only_patch(members[CONFIG], ((pose_offsets[identifier], *moves[identifier]) for identifier in PATTERN_X)),
        DISPLAY: read_only_patch(members[DISPLAY], ((offset + record_shift, *moves[identifier])
                                 for offset, identifier in zip(DISPLAY_X, PATTERN_X, strict=True))),
        LIGHTWEIGHT: read_only_patch(members[LIGHTWEIGHT], ((341, -2*old, -2*new), (735, -2*old, -2*new))),
        KEYS: members[KEYS][:at] + word + members[KEYS][at+len(d3):],
        PMI: patch_pmi(members[PMI], old, new),
        TREE: patch_xml(members[TREE], moves, bounds, updated_bounds),
    }
    for name, offsets in MIN_X.items():
        shift = record_shift if name in (CONFIG, HEADER, "Header2") else 0
        replacements[name] = read_only_patch(replacements.get(name, members[name]),
                                             ((offset + shift, bounds[0], new_min) for offset in offsets))
    result = codec["rewrite_archive"](archive, replacements)
    checked = raw_members(codec["parse_archive"](result))
    need(checked.keys() == members.keys() and all(checked[key] == replacements.get(key, value)
         for key, value in members.items()), "Pattern draft readback changed an unrelated member")
    decoded = inspect(checked)
    need(near(decoded["pitches_m"][0], new) and decoded["pitches_m"][1] == pattern["pitches_m"][1],
         "Written native pitch failed archive cross-check")
    for left, right in zip(pattern["generated"], decoded["generated"], strict=True):
        a, b = map(lambda x: x["occurrence"], (left, right))
        need((a["id"], a["alias"], a["model"], left["index"], left["logical_seed"]) ==
             (b["id"], b["alias"], b["model"], right["index"], right["logical_seed"]),
             "Written pattern changed its persistent grid membership")
    return result, {"status": "BYTE_DRAFT", "before_mm": old * 1000, "after_mm": target_pitch_mm,
                   "affected_occurrences": sorted(moves), "binary_pose_offsets": pose_offsets,
                   "source_sha256": source_sha, "output_sha256": sha256(result).hexdigest(),
                   "changed_members": sorted(replacements), "preserved_members": len(members) - len(replacements),
                   "unresolved": ["Aggregate sphere and display dimensions", "Native change-time manager/configuration records",
                                  "Tessellation and prior preview", "Native open and force rebuild"]}
