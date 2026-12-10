"""Read the two measured native SOLIDWORKS local linear pattern layouts."""

from dataclasses import asdict, dataclass
from math import dist, isclose, isfinite
from struct import pack, unpack_from
from xml.etree import ElementTree as ET


RF, CONFIG = "Contents/Config-0-ResolvedFeatures", "Contents/Config-0"
KEYS, TREE = "swXmlContents/KeyWords", "swXmlContents/COMPINSTANCETREE"
DIM_COMMON = bytes.fromhex("0000000000000040ffffffff00000000fffeff000000")


@dataclass(frozen=True)
class Occurrence:
    alias: str
    id: int
    model: str
    pose: tuple


@dataclass(frozen=True)
class Item:
    occurrence: Occurrence
    index: tuple
    logical_seed: int
    trailer: int


def need(yes, message):
    if not yes:
        raise ValueError(message)


def declaration(name):
    return b"\xff\xff\x01\x00" + pack("<H", len(name)) + name.encode("ascii")


def counted(name):
    text = name.encode("utf-16-le")
    need(0 < len(text) // 2 < 255, "Unsupported counted native string")
    return b"\xff\xfe\xff" + bytes([len(text) // 2]) + text


def unique(raw, word):
    need(raw.count(word) == 1, f"Expected one measured record {word.hex()}")
    return raw.index(word)


def do_xml(raw):
    need(len(raw) < 100000 and b"<!" not in raw, "Unsupported native XML framing")
    return ET.fromstring(raw)


def read_index(raw):
    need(raw[:1] == b"\x86", "Missing native keyword prefix")
    root = do_xml(raw[1:])
    pattern, = root.findall('./Feature[@Type="LocalLPattern"]')
    dims = pattern.findall("./Dimension")
    values = {row.attrib["Name"]: float(row.text) for row in dims}
    need(len(dims) == 4 and values.keys() == {"D1", "D2", "D3", "D4"} and
         all(isfinite(x) and x > 0 for x in values.values()), "Unexpected LocalLPattern dimension index")
    refs = root.findall("./Reference")
    index = {row.attrib["Name"]: int(row.attrib["id"]) for row in refs}
    need(len(index) == len(refs), "Duplicate native Keywords occurrence alias")
    return int(pattern.attrib["id"]), pattern.attrib["Name"], values, index


def read_poses(raw, keyword_ids):
    root = do_xml(raw)
    all_refs = root.findall(".//{*}swReference")
    rows = {}
    for row in all_refs:
        alias = f"{row.get('swName')}-{row.get('swReferenceNumber')}"
        if alias not in keyword_ids:
            continue
        identifier = int(row.attrib["swID"])
        numbers = tuple(map(float, row.attrib["swTransform"].split()))
        need(alias not in rows and keyword_ids[alias] == identifier and len(numbers) == 16 and
             all(isfinite(value) for value in numbers) and numbers[3:12:4] == (0, 0, 0) and numbers[15] == 1,
             "Typed occurrence identity or transform disagrees with XML")
        rows[alias] = Occurrence(alias, identifier, row.attrib["swModelRef"], numbers)
    return rows


def read_history(raw, identifier, label, dimensions):
    cls = declaration("moLocalLPattern_c")
    start = unique(raw, cls) + len(cls)
    named = counted(label)
    need(raw.startswith(named, start + 2), "Native feature title disagrees with Keywords")
    owner = start + 2 + len(named)
    need(raw[owner:owner+8] == bytes.fromhex("00000000000000c0") and
         unpack_from("<I", raw, owner + 8)[0] == identifier, "Native pattern feature ID disagrees")

    candidates = tuple(raw.find(declaration(name), owner) for name in
                       ("moLocalCirPattern_c", "moDerivedLPattern_c", "moDerivedCirPattern_c"))
    end = min((offset for offset in candidates if offset >= 0), default=len(raw))
    span = raw[owner:end]
    arr = declaration("suObArray")
    data = declaration("moLPatternData_c")
    data_at = unique(span, data) + len(data)
    outer_at = span.find(arr)
    need(0 < outer_at < data_at, "Missing typed seed object array")
    first = outer_at + len(arr)
    seed_count = unpack_from("<H", span, first)[0]
    need(1 <= seed_count <= 8, "Unexpected measured seed count")
    seeds = unpack_from(f"<{seed_count}H", span, first + 2)
    need(0 not in seeds and len(set(seeds)) == seed_count, "Non-unique native seed identifiers")
    alias, repeated = unpack_from("<HH", span, data_at + 2)
    need(repeated == seed_count and unpack_from(f"<{seed_count}H", span, data_at + 6) == seeds,
         "Pattern data and seed owner array disagree")
    item = data_at + 6 + 2 * seed_count
    need(span[item:item+6] == pack("<HHH", alias, 0, 0x801A),
         "Unexpected native pattern parameter framing")
    counts = tuple(value + 1 for value in unpack_from("<2I", span, item + 6))

    driver_fields = {}
    for name in ("D1", "D2", "D3", "D4"):
        dim = counted(name) + DIM_COMMON
        pos = unique(span, dim) + len(dim)
        n = unpack_from("<I" if name in ("D1", "D2") else "<d", span, pos)[0]
        report = dimensions[name] if name in ("D1", "D2") else dimensions[name] / 1000.0
        need(isclose(n, report, abs_tol=1e-12, rel_tol=0), f"Pattern history disagrees with indexed {name}")
        driver_fields[name] = {"value": n, "offset": owner + pos}
    need(counts == tuple(driver_fields[name]["value"] for name in ("D1", "D2")) and
         all(2 <= count <= 50 for count in counts), "Unexpected measured two-axis instance counts")
    return counts, seeds, driver_fields


def find_items(raw, poses, feature_id, counts, seeds):
    item_class = declaration("moLPatternItemId_c")
    first = unique(raw, item_class)
    items = []
    seed_occurrences = {}
    declaration_used = False
    for alias, occurrence in poses.items():
        token = counted(alias)
        old = raw.find(token)
        if old < 0 or raw.count(token) != 2:
            continue
        begin = old + len(token)
        again = raw.find(token, begin)
        trailer = again + len(token) + 62
        stored = unpack_from("<I", raw, begin + 8)[0]
        if raw[begin:begin+8] != pack("<d", 2.0) or stored != occurrence.id:
            continue
        need(raw[again-6:again-2] == pack("<I", occurrence.id), "Second alias has a different occurrence ID")
        component_index = unpack_from("<H", raw, again + len(token))[0]
        if component_index in seeds:
            need(component_index not in seed_occurrences, "Two occurrences claim the same native seed")
            seed_occurrences[component_index] = occurrence
        if raw[trailer-8:trailer] != pack("<iI", -1, feature_id):
            continue
        if raw.startswith(item_class, trailer):
            payload = trailer + len(item_class)
            need(trailer == first and not declaration_used, "Unexpected pattern item class declaration")
            declaration_used = True
        elif raw.startswith(pack("<H", 0x801A), trailer) and trailer > first:
            payload = trailer + 2
        else:
            continue
        i, j, zero1, zero2, flag, seed = unpack_from("<4IBH", raw, payload)
        need((zero1, zero2, flag) == (0, 0, 0) and raw[payload+19:payload+27] == bytes(8) and
             (i, j) != (0, 0) and i < counts[0] and j < counts[1] and seed in seeds,
             "Out-of-range native pattern index or seed")
        items.append(Item(occurrence, (i, j), seed, trailer))
    full_grid = {(i, j) for i in range(counts[0]) for j in range(counts[1])} - {(0, 0)}
    found = {(row.logical_seed, row.index) for row in items}
    need(declaration_used and len(found) == len(items) and
         found == {(seed, index) for seed in seeds for index in full_grid},
         "Repeated, missing or skipped native pattern item")
    need(seed_occurrences.keys() == set(seeds) and
         {row.id for row in seed_occurrences.values()}.isdisjoint(item.occurrence.id for item in items),
         "Logical seeds do not bind to unique non-generated occurrences")
    return items, seed_occurrences


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b, strict=True))


def geometry(items, seeds, pitches):
    axes = None
    for seed, seed_occurrence in seeds.items():
        group = {item.index: item.occurrence for item in items if item.logical_seed == seed}
        a, b = group[(1, 0)], group[(0, 1)]
        corner = group[(1, 1)]
        directions = (sub(corner.pose[12:15], b.pose[12:15]), sub(corner.pose[12:15], a.pose[12:15]))
        for step, pitch in zip(directions, pitches, strict=True):
            need(isclose(dist(step, (0.0, 0.0, 0.0)), pitch, abs_tol=1e-10, rel_tol=0),
                 "Native occurrence geometry disagrees with driving pattern pitch")
        if axes is None:
            axes = directions
        else:
            need(all(dist(step, base) <= 1e-10 for step, base in zip(directions, axes, strict=True)),
                 "Seed groups do not share the same pattern directions")
        origin = seed_occurrence.pose[12:15]
        for index, row in group.items():
            expected = tuple(value + index[0] * dx + index[1] * dy for value, dx, dy in
                             zip(origin, *directions, strict=True))
            need(row.model == seed_occurrence.model and dist(row.pose[:12], seed_occurrence.pose[:12]) <= 1e-10 and
                 dist(row.pose[12:15], expected) <= 1e-10, "Native pose disagrees with indexed component pattern")
    return tuple(tuple(value / pitch for value in step) for step, pitch in zip(axes, pitches, strict=True))


def inspect(members):
    if declaration("moLocalLPattern_c") not in members.get(RF, b""):
        return None
    identifier, label, indexed, ref_ids = read_index(members[KEYS])
    counts, seeds, values = read_history(members[RF], identifier, label, indexed)
    rows = read_poses(members[TREE], ref_ids)
    items, seed_occurrences = find_items(members[CONFIG], rows, identifier, counts, seeds)
    pitches = values["D3"]["value"], values["D4"]["value"]
    axes = geometry(items, seed_occurrences, pitches)
    return {"label": label, "feature_id": identifier, "counts": counts, "pitches_m": pitches, "directions": axes,
            "native_dimensions": values, "logical_seed_ids": seeds,
            "seeds": {key: asdict(row) for key, row in seed_occurrences.items()},
            "generated": [asdict(row) for row in items]}
