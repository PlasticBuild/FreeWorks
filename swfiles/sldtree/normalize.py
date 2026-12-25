# SPDX-License-Identifier: LGPL-2.1-or-later
"""Project native history records into the FreeWorks tree-json contract."""

from __future__ import annotations

import math
import re
from typing import Any

from .model import NameRecord, ScalarRecord, SketchRecord, error as diagnostic


_IDENTITY = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
_TOP = [1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 1.0, 0.0]
_RIGHT = [0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0]
_METADATA = {
    "annotations", "surface bodies", "solid bodies", "material <not specified>",
    "ambient", "directional1", "directional2", "directional3", "equations",
    "notes", "notes1___endtag___", "markups", "sensors", "favorites", "history",
    "selection sets", "lights, cameras and scene", "design binder", "comments",
}
_PROFILE_KINDS = {"extrude", "revolve", "sweep", "loft", "hole", "rib"}
_ANGLE_WORDS = ("angle", "draft")


def _plane_holds(plane: dict, mirror_plane: dict) -> bool:
    """True when a reference plane row is the stored mirror plane (same normal up to sign, on it)."""
    rotation, origin = plane.get("rotation"), plane.get("origin")
    if not rotation or not origin:
        return False
    normal = (rotation[2], rotation[5], rotation[8])
    dot = sum(a * b for a, b in zip(normal, mirror_plane["normal"]))
    offset = sum((a - b) * n for a, b, n in zip(mirror_plane["origin"], origin, normal))
    return abs(abs(dot) - 1.0) <= 1e-9 and abs(offset) <= 1e-6


def _token(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def _feature_name(record: NameRecord | None) -> str | None:
    return record.value if record is not None else None


def _match_names(raw: list[dict], names: list[NameRecord]) -> dict[int, NameRecord]:
    """Bind history features to unique native object names."""

    result: dict[int, NameRecord] = {}
    for index, feature in enumerate(raw):
        candidates = []
        source = feature.get("source_id")
        if source is not None:
            candidates = [name for name in names if name.object_id == source]
        if len(candidates) != 1:
            candidates = [
                name for name in names
                if name.value == feature.get("name") and name.object_id is not None
            ]
        if len(candidates) == 1:
            result[index] = candidates[0]
    return result


def _owned_scalars(
    raw: list[dict],
    matches: dict[int, NameRecord],
    names: list[NameRecord],
    scalars: list[ScalarRecord],
) -> dict[int, dict[str, list[ScalarRecord]]]:
    names_by_offset = {name.offset: name for name in names}
    owners = sorted((record.offset, index) for index, record in matches.items())
    result: dict[int, dict[str, list[ScalarRecord]]] = {index: {} for index in range(len(raw))}
    for position, (start, index) in enumerate(owners):
        end = owners[position + 1][0] if position + 1 < len(owners) else payload_max(scalars, names)
        for scalar in scalars:
            if not start < scalar.name_offset < end:
                continue
            name = names_by_offset.get(scalar.name_offset)
            if name is not None:
                result[index].setdefault(name.value, []).append(scalar)
    return result


def payload_max(scalars: list[ScalarRecord], names: list[NameRecord]) -> int:
    """Return a stable end sentinel without retaining the native payload."""

    values = [name.offset for name in names] + [scalar.offset for scalar in scalars]
    return max(values, default=0) + 1


def _one_scalar(candidates: list[ScalarRecord] | None) -> ScalarRecord | None:
    candidates = [item for item in candidates or () if not item.retired]
    if not candidates:
        return None
    first = candidates[0]
    if any(not math.isclose(item.value, first.value, rel_tol=1.0e-12, abs_tol=0.0) for item in candidates[1:]):
        return None
    return first


def _display_body(text: str) -> str:
    body = text.strip()
    body = re.sub(r"^\d+[Xx]\s*", "", body)
    body = re.sub(r"^(?:<MOD-DIAM>|&lt;MOD-DIAM&gt;|<MOD-RHO>|&lt;MOD-RHO&gt;|[⌀ØRr])\s*", "", body)
    if "(" in body and body.rstrip().endswith(")"):
        body = body.split("(", 1)[0].rstrip()
    return body.strip()


def _display_number(text: str) -> float | None:
    try:
        value = float(_display_body(text))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _angle_text(text: str) -> float | None:
    body = _display_body(text).casefold().replace("°", "").strip()
    body = re.sub(r"(?:deg|degrees?|rad|radians?)$", "", body).strip()
    try:
        value = float(body)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return value if "rad" in text.casefold() else math.radians(value)


def _kind(feature: dict, operation: dict[str, Any]) -> str | None:
    tag = _token(feature["xml_tag"])
    kind = _token(feature["kind"])
    name = feature["name"].casefold()
    if operation.get("native_type") == "MirrorPattern":
        return "pattern"
    if operation.get("native_type") == "MirrorSolid" and operation.get("plane_parent") is not None:
        return "pattern"
    if operation.get("native_type") == "MirrorSolid" and _token(feature["kind"]) == "mirror":
        # a body mirror about a model face: no plane feature to name, so the rebuild tries the body's faces
        return "pattern"
    if tag == "sketch" and kind != "origin":
        return "sketch"
    if tag in {"plane", "referenceplane"} or kind in {"plane", "referenceplane"}:
        return "plane"
    if kind == "baseflange":
        # sheet metal Base Flange: its profile pulled by the sheet thickness (Sheet-Metal feature)
        return "extrude"
    if kind == "sheetmetal":
        return "sheet_metal"
    if kind == "flatpattern":
        return "flat_pattern"
    if tag in {"extrusion", "cut"} or kind in {"bossextrude", "extrude", "cutextrude", "extrusion", "boss"}:
        # a Cut feature keeps its class name ("Cut") under any name (bolts' "Head Cut", nut's "Through Hole")
        if operation.get("operation") == "cut" or kind in {"cutextrude", "cut"} or name.startswith("cut-"):
            return "cut"
        return "extrude"
    if tag in {"revolve", "revolution", "cutrevolve", "revcut"} or kind in {"revolve", "revolution", "revcut", "cutrevolve"}:
        return "revolve"
    if operation.get("thin_revolve"):
        return "revolve"
    if tag == "fillet" or kind in {"fillet", "varfillet"}:
        return "fillet"
    if tag == "chamfer" or kind == "chamfer":
        return "chamfer"
    if tag in {"shell", "thicken", "thickness"} or kind in {"shell", "thicken", "thickness"}:
        return "shell"
    if tag in {"hole", "holewizard"} or kind in {"hole", "holewizard", "holewzd"}:
        return "hole"
    if tag in {"sweep", "sweepcut"} or "sweep" in kind:
        return "sweep"
    if tag in {"loft", "blend", "boundary"} or kind in {"loft", "bossloft", "cutloft", "blend"}:
        return "loft"
    if tag in {"pattern", "mirror"} or kind in {"lpattern", "cirpattern", "mirrorpattern", "mirrorsolid", "linearpattern", "circularpattern"}:
        return "pattern"
    if tag == "draft" or kind == "draft":
        return "draft"
    if tag == "rib" or kind == "rib":
        return "rib"
    if tag == "dome" or kind == "dome":
        return "dome"
    if tag == "wrap" or kind in {"wrap", "emboss"}:
        return "wrap"
    if kind in {"imported", "multicadimported", "mbimport"}:
        return "imported"
    if kind.startswith("stock"):
        return "stock"
    if kind in {"basebody", "importedbody"}:
        return "body"
    return None


def _tree_order_on() -> bool:
    """Switch: Mod/FreeWorks/SolidWorksFiles TreeOrderAsSaved (default on); env FW_TREE_ORDER=0/1 wins.
    Off = features in the order they were first made."""
    import os
    env = os.environ.get("FW_TREE_ORDER")
    if env is not None:
        return env != "0"
    try:
        import FreeCAD
        return FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "TreeOrderAsSaved", True)
    except Exception:
        return True


def _linked_ids(feature: dict) -> list[int]:
    """Ids of the sketches a feature names as its own (Profile / DissectableChildren)."""
    out = []
    for key in ("Profile", "DissectableChildren"):
        for part in str((feature.get("properties") or {}).get(key) or "").split(","):
            if part.strip().isdigit():
                out.append(int(part))
    return out


def _tree_order(raw: list[dict], matches: dict[int, NameRecord], operations: dict[int, dict[str, Any]]) -> list[dict]:
    """The history rows, each with its place in the FeatureManager tree (see _place).

    The Keywords stream groups the features by kind and numbers them in the order they were first made. A
    feature that was dragged, or added above the rollback bar, keeps its late number, so number order rebuilt
    it at the end (ValveBluePart1: a cut through all, made last but placed early, removed what later bosses
    add; 5.6 % off). The ResolvedFeatures stream stores the features in tree order. "tree_place" deals the
    same numbers out again in that order; the rows of a part in number order come back as they are.

    A hole's sketches are stored after the hole: a sketch that a feature names as its own goes before it."""
    rows = []
    for index, feature in enumerate(raw):
        match = matches.get(index)
        if feature.get("source_id") is None or feature.get("name", "").casefold() in _METADATA:
            continue
        if _token(feature["kind"]) == "origin":
            continue
        if _kind(feature, operations.get(match.offset, {}) if match is not None else {}) is None:
            continue
        rows.append((index, feature["source_id"], match.place if match is not None and (match.listed or not match.held) else None))
    ids = [number for _, number, _ in rows]
    if len(set(ids)) != len(ids):
        return raw
    rows.sort(key=lambda row: row[1])
    # a row without a stored place stays behind the row that was made just before it
    placed, last = [], ((-1, 0), 0)
    for index, number, place in rows:
        last = (place, 0) if place is not None else (last[0], last[1] + 1)
        placed.append((last, number, index))
    placed.sort()
    order = [index for _, _, index in placed]
    where = {raw[index]["source_id"]: index for index in order}
    for user in list(order):
        for number in _linked_ids(raw[user]):
            sketch = where.get(number)
            if sketch is not None and _token(raw[sketch].get("xml_tag", "")) == "sketch" \
                    and order.index(sketch) > order.index(user):
                order.remove(sketch)
                order.insert(order.index(user), sketch)
    numbers = sorted(ids)
    if [raw[index]["source_id"] for index in order] == numbers:
        return raw
    out = [dict(feature) for feature in raw]
    for index, number in zip(order, numbers):
        out[index]["tree_place"] = number
    return out


def _place(feature: dict) -> int | None:
    """Where a history row stands in the tree: its number, unless _tree_order gave it another place."""
    return feature.get("tree_place", feature.get("source_id"))


def row_position(features: list[dict], raw: list[dict], names: list[NameRecord], operation: dict) -> int:
    """Where in the tree a history row goes that build_tree left out (Body-Move/Copy, Combine)."""
    if _tree_order_on():
        stored = {raw[index]["name"]: record.place for index, record in _match_names(raw, names).items()
                  if record.listed or not record.held}
        if operation["name"] in stored:
            for index, item in enumerate(features):
                if stored.get(item.get("name"), (-1, 0)) > stored[operation["name"]]:
                    return index
            return len(features)
    order = {row["name"]: row["source_id"] for row in raw}
    for index, item in enumerate(features):
        if (order.get(item.get("name")) or -1) > operation["source_id"]:
            return index
    return len(features)


def _sheet_metal_order(features: list[dict]) -> None:
    """SOLIDWORKS lists the Flat-Pattern (and its Bend-Lines sketch) after the folded features: move them to the
    end, in place (their ids are older than the Base Flange's)."""
    flats = [f for f in features if f.get("kind") == "flat_pattern"]
    if not flats:
        return
    owned = {n.casefold() for f in flats for n in f.get("bend_lines", [])}
    tail = [f for f in features if f in flats or f.get("name", "").casefold() in owned]
    tail.sort(key=lambda f: f.get("kind") == "flat_pattern")
    features[:] = [f for f in features if f not in tail] + tail


def _sheet_metal_settings(raw: list[dict]) -> dict[str, Any]:
    """Thickness, bend radius and K-factor of the part's Sheet-Metal feature, from its displayed parameters
    (Thickness, D1 = bend radius as "R0.74", D2 = K-factor)."""
    for feature in raw:
        if _token(feature.get("kind", "")) != "sheetmetal":
            continue
        params = feature.get("parameters", {})
        out: dict[str, Any] = {}
        for key, name in (("thickness", "Thickness"), ("bend_radius", "D1"), ("k_factor", "D2")):
            text = params.get(name)
            value = _display_number(str(text).lstrip("Rr")) if text is not None else None
            if value is not None:
                out[key] = value
        return out
    return {}


def _quantity(feature: dict, kind: str | None, name: str, text: str) -> str:
    upper = name.upper()
    if "TOTALINSTANCES" in upper or upper.endswith("COUNT"):
        return "count"
    native_kind = _token(feature["kind"])
    if native_kind in {"lpattern", "linearpattern"}:
        if upper in {"D1", "D2"}:
            return "count"
        if upper in {"D3", "D4"}:
            return "length"
    if native_kind in {"cirpattern", "circularpattern"}:
        if upper == "D1":
            return "count"
        if upper == "D3":
            return "angle"
    if "thin" in native_kind and upper in {"D5", "D6", "D7"}:
        return "length"
    if kind == "revolve" and (upper in {"D1", "ANGLE"} or (upper == "D2" and "°" in text)):
        return "angle"
    if any(word in upper.casefold() for word in _ANGLE_WORDS):
        return "angle"
    if kind in {"extrude", "cut"} and upper in {"D1", "D2", "DEPTH", "DEPTH2"}:
        return "length"
    if kind in {"fillet", "chamfer", "shell", "hole", "draft", "rib", "dome"}:
        if kind == "chamfer" and upper == "D2" and _angle_text(text) is not None and "°" in text:
            return "angle"
        return "length"
    if kind == "sketch":
        if "°" in text or re.search(r"(?:deg|degrees?)\s*$", text, re.IGNORECASE):
            return "angle"
        return "length"
    return "native"


def _dimensions(feature: dict, kind: str | None, owned: dict[str, list[ScalarRecord]]) -> list[dict]:
    result = []
    for name, text in feature.get("parameters", {}).items():
        if not name.strip():
            continue
        quantity = _quantity(feature, kind, name, text)
        dimension = {
            "name": f"{name}@{feature['name']}" if feature["name"] else name,
            "text": text,
        }
        scalar = _one_scalar(owned.get(name))
        if quantity == "count":
            count = _display_number(text)
            if count is not None and count >= 0:
                dimension["system_value"] = count
                dimension["type"] = 13
        elif scalar is not None:
            dimension["system_value"] = scalar.value
            if quantity == "length":
                dimension["type"] = 2
            elif quantity == "angle":
                dimension["type"] = 3
            if kind == "sketch" and scalar.radial_driving is not None:
                dimension["driving"] = scalar.radial_driving
            if kind == "sketch" and scalar.linear_axis is not None:
                dimension["axis"] = scalar.linear_axis
                dimension["driving"] = scalar.linear_driving
        result.append(dimension)
    return result


def _length(feature: dict, owned: dict[str, list[ScalarRecord]], *names: str) -> float | None:
    for name in names:
        scalar = _one_scalar(owned.get(name))
        if scalar is not None:
            return scalar.value * 1000.0
    return None


def _profile_parents(feature: dict, raw: list[dict], by_source: dict[int, dict], *, infer: bool = True) -> list[str]:
    properties = feature.get("properties", {})
    source_values: list[str] = []
    for key in ("Profile", "DissectableChildren"):
        value = properties.get(key)
        if value:
            source_values.extend(part.strip() for part in value.split(",") if part.strip())
    parents = []
    for value in source_values:
        try:
            parent = by_source.get(int(value))
        except ValueError:
            continue
        if parent is not None and parent["name"] and parent["name"] not in parents:
            parents.append(parent["name"])
    if parents or not infer:
        return parents
    source = _place(feature)
    candidates = [
        candidate for candidate in raw
        if _token(candidate["xml_tag"]) == "sketch"
        and _token(candidate["kind"]) != "origin"
        and candidate["name"]
        and (source is None or _place(candidate) is not None and _place(candidate) < source)
    ]
    candidates.sort(key=lambda candidate: (_place(candidate) is None, _place(candidate) or candidate["ordinal"]))
    if candidates and _claimed_skip_on():
        # sgprofile r1: no Profile link stored (shaft gear "tooth profile", a 2025 Boss-Extrude). The latest
        # earlier sketch was Sketch2, which "gear body" names as its own (DissectableChildren 17), so both
        # pads were built from the gear circle, the tooth sketch Sketch1 stayed unused and "tooth copies"
        # fused 78 copies of the disc (192 s, then out of time: 8.6 % off). A sketch another feature names
        # explicitly is not this feature's; the guess takes the latest earlier sketch no one else names.
        # A sketch that another unlinked feature would take by the same guess stays that feature's (saddle:
        # Extrude1 guesses Sketch1, so Loft1 keeps Sketch2 although Extrude2 names Sketch2 too).
        claimed = _claimed_sketches(raw, by_source, feature)
        if candidates[-1]["name"] in claimed:
            taken = claimed | _guessed_by_others(raw, feature)
            free = [candidate for candidate in candidates if candidate["name"] not in taken]
            if free:
                candidates = free
    if candidates:
        candidates.sort(key=lambda candidate: (_place(candidate) is None, _place(candidate) or candidate["ordinal"]))
        return [candidates[-1]["name"]]
    return []


def _claimed_skip_on() -> bool:
    """sgprofile r1 switch: Mod/FreeWorks/SolidWorksFiles ProfileGuessSkipsClaimed (default on);
    env FW_PROFILE_SKIP_CLAIMED=0/1 wins. Off = the old guess (latest earlier sketch)."""
    import os
    env = os.environ.get("FW_PROFILE_SKIP_CLAIMED")
    if env is not None:
        return env != "0"
    try:
        import FreeCAD
        return FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "ProfileGuessSkipsClaimed", True)
    except Exception:
        return True


_GUESS_KINDS = ("extru", "boss", "cut", "revol", "sweep", "loft", "rib", "hole", "blend")


def _guessed_by_others(raw: list[dict], feature: dict) -> set:
    """The sketch each other unlinked profile feature (no Profile / DissectableChildren) takes by the plain
    guess: the latest sketch saved before it."""
    sketches = sorted((row for row in raw if _token(row.get("xml_tag", "")) == "sketch"
                       and _token(row.get("kind", "")) != "origin" and row.get("name")
                       and _place(row) is not None), key=lambda row: _place(row))
    out = set()
    for other in raw:
        if other is feature or _place(other) is None or _token(other.get("xml_tag", "")) == "sketch":
            continue
        properties = other.get("properties") or {}
        if properties.get("Profile") or properties.get("DissectableChildren"):
            continue
        tag, kind = _token(other.get("xml_tag", "")), _token(other.get("kind", ""))
        if not (tag in ("extrusion", "cut") or any(kind.startswith(k) for k in _GUESS_KINDS)):
            continue
        before = [row for row in sketches if _place(row) < _place(other)]
        if before:
            out.add(before[-1]["name"])
    return out


def _claimed_sketches(raw: list[dict], by_source: dict[int, dict], feature: dict) -> set:
    """Names of the sketches that features other than this one link explicitly (Profile / DissectableChildren)."""
    claimed = set()
    for other in raw:
        if other is feature or _token(other.get("xml_tag", "")) == "sketch":
            continue
        properties = other.get("properties") or {}
        for key in ("Profile", "DissectableChildren"):
            for part in str(properties.get(key) or "").split(","):
                try:
                    parent = by_source.get(int(part.strip()))
                except ValueError:
                    continue
                if parent is not None and parent.get("name") and _token(parent.get("xml_tag", "")) == "sketch":
                    claimed.add(parent["name"])
    return claimed


def _plane(feature: dict) -> dict:
    source = feature.get("source_id")
    rotation = {2: _IDENTITY, 3: _TOP, 4: _RIGHT}.get(source, _IDENTITY)
    return {
        "name": feature["name"], "type": "RefPlane", "kind": "plane",
        "rotation": list(rotation), "origin": [0.0, 0.0, 0.0],
        "suppressed": feature["suppressed"], "parents": [], "dimensions": [],
    }


def _previous_model_parent(feature: dict, raw: list[dict]) -> list[str]:
    source = _place(feature)
    if source is None:
        return []
    candidates = []
    for candidate in raw:
        other = _place(candidate)
        if other is None or other >= source or not candidate["name"]:
            continue
        if _kind(candidate, {}) in {"extrude", "cut", "revolve", "sweep", "loft", "fillet", "chamfer", "shell", "hole", "pattern", "draft", "rib", "dome", "body"}:
            candidates.append(candidate)
    if not candidates:
        return []
    candidates.sort(key=lambda candidate: _place(candidate))
    return [candidates[-1]["name"]]


def _dressup_parents(value: dict | None, names: list[NameRecord]) -> list[str]:
    if not value:
        return []
    by_offset = {name.offset: name.value for name in names}
    parents = []
    for reference in value.get("references", []):
        owner = reference.get("owner_offset")
        name = by_offset.get(owner)
        if name and name not in parents:
            parents.append(name)
    return parents


def _edge_paths(value: dict | None) -> list:
    """filletedges r1: each edge reference's components as (source, stamp, local id, class of the name), and from a
    file with full names (face_names.py) also their hops, numbers and whether these numbers run on.
    r3: only when the FilletDecodedEdges switch is on."""
    try:
        from ..fwedges import enabled
        if not enabled():
            return []
    except Exception:
        return []
    out = []
    for reference in (value or {}).get("references", []):
        if "names" in reference:
            out.append([(*name["hops"][-1], name["numbers"][0], name["classes"][-1], name["hops"], name["numbers"], name["open"])
                        for name in reference["names"]])
            continue
        try:
            paths = reference["paths"]
            # filletedges r4: some references keep each component as its own one-component path
            # (PhoneStand Fillet1: 22 of 24); join them, else the first path holds all components
            use = paths if paths and all(len(path) == 1 for path in paths) else paths[:1]
            comps = [(c["source"], c["identity"], c["local_id"], c.get("instance")) for path in use for c in path]
        except (KeyError, TypeError):
            return []
        out.append(comps)
    return out


def build_tree(
    source: str,
    raw: list[dict],
    names: list[NameRecord],
    scalars: list[ScalarRecord],
    sketches: list[SketchRecord],
    frames: dict[int, dict],
    operations: dict[int, dict[str, Any]],
    errors: list[dict],
    dressups: dict[int, dict] | None = None,
) -> dict:
    """Combine independently witnessed native lanes into one public tree."""

    dressups = dressups or {}
    matches = _match_names(raw, names)
    owned = _owned_scalars(raw, matches, names, scalars)
    if _tree_order_on():
        raw = _tree_order(raw, matches, operations)
    sketches_by_owner = {sketch.owner_offset: sketch for sketch in sketches}
    by_source = {
        feature["source_id"]: feature for feature in raw
        if feature.get("source_id") is not None
    }
    features = []
    ordered = [feature for feature in raw if feature.get("name", "").casefold() not in _METADATA]
    ordered.sort(key=lambda feature: (
        _place(feature) is None,
        _place(feature) if _place(feature) is not None else feature["ordinal"],
        feature["ordinal"],
    ))
    raw_indices = {id(feature): index for index, feature in enumerate(raw)}
    for feature in ordered:
        index = raw_indices[id(feature)]
        match = matches.get(index)
        operation = operations.get(match.offset, {}) if match is not None else {}
        dressup = dressups.get(match.offset, {}) if match is not None else {}
        kind = _kind(feature, operation)
        if kind is None or _token(feature["kind"]) == "origin":
            continue
        item: dict[str, Any] = {
            "name": feature["name"],
            "suppressed": feature["suppressed"],
            "parents": [],
            "dimensions": _dimensions(feature, kind, owned.get(index, {})),
        }
        if kind == "plane":
            plane = _plane(feature)
            plane["dimensions"] = item["dimensions"]
            frame = frames.get(match.offset) if match is not None else None
            loft_frame = operation.get("loft_offset_frame")
            if loft_frame is not None:
                plane["rotation"] = list(loft_frame["rotation"])
                plane["origin"] = list(loft_frame["origin"])
                plane["native_z_offset"] = loft_frame["origin"][2]
            elif frame is not None and frame.get("offset_plane"):
                # A datum plane read from its own record and its offset (40-plane-offset Plane1
                # = Front + 28): placed there, not on the plane it was offset from.
                plane["rotation"] = list(frame["to_model"]["rotation"])
                plane["origin"] = list(frame["to_model"]["origin"])
            elif frame is not None and not frame.get("support_record") and any(
                candidate.get("native_type") == "MirrorSolid"
                and candidate.get("plane_parent") == feature["name"]
                for candidate in operations.values()
            ):
                plane["rotation"] = list(frame["to_model"]["rotation"])
                plane["origin"] = list(frame["to_model"]["origin"])
                plane["parents"] = list(frame.get("parents", []))
            item = plane
        elif kind == "sketch":
            item["type"] = "ProfileFeature"
            frame = frames.get(match.offset) if match is not None else None
            native_sketch = sketches_by_owner.get(match.offset) if match is not None else None
            if frame is not None:
                item["parents"] = list(frame.get("parents", []))
                sketch_data: dict[str, Any] = {
                    "to_model": frame["to_model"],
                    "segments": native_sketch.segments if native_sketch is not None else [],
                    "points": native_sketch.points if native_sketch is not None else [],
                    "relations": native_sketch.relations if native_sketch is not None else [],
                    "dimensions": item["dimensions"],
                }
                if frame.get("attach_to_plane"):
                    sketch_data["native_plane_support"] = frame["attach_to_plane"]
                if frame.get("native_circle_center_on_origin"):
                    sketch_data["native_circle_center_on_origin"] = True
                if frame.get("native_loft_driving_radius"):
                    for dimension in item["dimensions"]:
                        if dimension["name"] == f"D1@{item['name']}" and dimension.get("text", "").startswith("R"):
                            dimension["driving"] = True
                if native_sketch is not None and native_sketch.corner_on_origin:
                    sketch_data["corner_on_origin"] = True
                if native_sketch is not None and native_sketch.slots:
                    sketch_data["slots"] = native_sketch.slots
                    for slot in native_sketch.slots:
                        for kind, bound in slot["dimensions"].items():
                            qualified = f"{bound['name']}@{item['name']}"
                            parameters = [d for d in item["dimensions"] if d["name"] == qualified]
                            if len(parameters) == 1 and "system_value" not in parameters[0]:
                                parameters[0].update(system_value=bound["system_value"], driving=True, slot_role=kind)
                item["sketch"] = sketch_data
                if native_sketch is None or not native_sketch.segments:
                    errors.append(diagnostic(item["name"], "sketch geometry uses unsupported or unresolved native records"))
                if native_sketch is not None:
                    for warning in native_sketch.warnings:
                        errors.append(diagnostic(item["name"], warning))
            elif native_sketch is not None and native_sketch.segments:
                # No frame for this sketch (a sketch on a model face): keep its geometry and let the
                # rebuilder find the face, as for 2025 face sketches. The diagnostic stays, so the
                # readers that can find the real frame later still replace this sketch.
                item["sketch"] = {"segments": native_sketch.segments, "points": native_sketch.points,
                                  "relations": native_sketch.relations, "dimensions": item["dimensions"],
                                  "face_plane_search": True}
                errors.append(diagnostic(item["name"], "sketch support plane is unresolved"))
            else:
                errors.append(diagnostic(item["name"], "sketch support plane is unresolved"))
        else:
            if kind in _PROFILE_KINDS:
                item["parents"] = _profile_parents(feature, raw, by_source)
                # SolidWorks also links a later solid operation to the preceding
                # model feature. Pattern rebuilding uses this to separate a seed
                # from the base solid on which that seed sits.
                for parent in _previous_model_parent(feature, raw):
                    if parent not in item["parents"]:
                        item["parents"].append(parent)
            elif kind == "cut":
                item["parents"] = _profile_parents(feature, raw, by_source, infer=False)
            if kind in {"extrude", "cut"}:
                native_kind = _token(feature["kind"])
                wall = operation.get("thin")        # from the record; the feature list may just say "Extrusion"
                thin = wall is not None or native_kind in {"extrudethin", "extruthin", "extrusionthin", "cutthin",
                                                           "cutextrudethin"}
                feature_type = (
                    "SMBaseFlange" if native_kind == "baseflange"
                    else "CutThin" if native_kind in {"cutthin", "cutextrudethin"} or wall and wall.get("cut", kind == "cut")
                    else "ExtruThin" if thin
                    else "Cut" if kind == "cut"
                    else "Extrusion"
                )
                item.update({
                    "type": feature_type,
                    "kind": "extrude",
                    "end": operation.get("end", "blind" if _length(feature, owned.get(index, {}), "D1", "Depth") is not None else None),
                    "both_directions": operation.get("both_directions", False),
                    "reverse": operation.get("reverse", False),
                    "draft": 0.0,
                })
                if thin:
                    thickness = _length(feature, owned.get(index, {}), "D5", "Thickness")
                    if thickness is not None:
                        item["thin"] = {"thickness": thickness}
                        if wall and "points" in wall and abs(wall["thickness"] - thickness) < 1e-6:
                            item["thin"]["points"] = wall["points"]
                if item["end"] is None:
                    del item["end"]
                depth = operation.get("depth")
                if native_kind == "baseflange":
                    # the profile is the last ordinary sketch before it (never the Flat-Pattern's Bend-Lines)
                    item["parents"] = [p for p in item["parents"] if not p.casefold().startswith("bend-lines")]
                    if not any(_token(f.get("xml_tag", "")) == "sketch" and f.get("name") == p for p in item["parents"] for f in raw):
                        own = _place(feature)
                        sketches_before = [f for f in raw if _token(f.get("xml_tag", "")) == "sketch"
                                           and _token(f.get("kind", "")) != "origin"
                                           and not f.get("name", "").casefold().startswith("bend-lines")
                                           and _place(f) is not None and own is not None
                                           and _place(f) < own]
                        if sketches_before:
                            item["parents"].insert(0, max(sketches_before, key=lambda f: _place(f))["name"])
                    sheet = _sheet_metal_settings(raw)
                    item["end"] = "blind"
                    if sheet.get("thickness") is not None:
                        depth = sheet["thickness"]
                        item["sheet_metal"] = sheet
                if depth is None and item.get("end") in (None, "blind"):
                    depth = _length(feature, owned.get(index, {}), "D1", "Depth")
                if depth is None and item.get("end") in (None, "blind"):
                    for parameter in ("D1", "Depth"):
                        text = feature.get("parameters", {}).get(parameter)
                        if text is not None and _display_number(text) is not None and _display_number(text) > 0:
                            depth = _display_number(text)
                            break
                if depth is not None:
                    item["depth"] = depth
                if "depth2" in operation:
                    item["depth2"] = operation["depth2"]
                if "end2" in operation:
                    item["end2"] = operation["end2"]
                for key in ("end_offset", "end_length", "end_on_face", "translate_surface", "reverse_offset", "end_face"):
                    if key in operation:
                        item[key] = operation[key]
                if kind == "cut" and "flip_side_to_cut" in operation:
                    item["flip_side_to_cut"] = operation["flip_side_to_cut"]
                if operation.get("start") == 0:
                    item["start"] = 0
                elif operation.get("start") == 5 and "start_offset" in operation:
                    item["start"] = 3
                    item["start_offset"] = operation["start_offset"]
                    if "start_reverse" in operation:
                        item["start_reverse"] = operation["start_reverse"]
                elif "start" in operation:
                    item["native_start"] = operation["start"]
                    errors.append(diagnostic(item["name"], f"extrusion start type {operation['start']} requires an offset/reference projection"))
                elif "from_offset" in operation:
                    item["start"] = 3
                    item["start_offset"], turned = operation["from_offset"]
                    if turned is not None:
                        item["start_reverse"] = turned
                if "vertex" in operation:
                    item["vertex_ref"] = operation["vertex"]
                if "operation" in operation:
                    item["operation"] = operation["operation"]
            elif kind == "revolve":
                boolean = operation.get("operation")
                is_cut = boolean == "cut" or (boolean is None and _token(feature["kind"]) in {"revcut", "cutrevolve"})
                item.update({"type": "RevCut" if is_cut else "Revolution", "kind": "revolve",
                             "reverse": operation.get("reverse", False)})
                if boolean is not None:
                    item["operation"] = boolean
                if operation.get("thin_revolve"):
                    item.update(type="RevolutionThin", thin_revolve=operation["thin_revolve"])
                if operation.get("revolution_axis_error"):
                    item["revolution_axis_error"] = operation["revolution_axis_error"]
                if operation.get("turn_axis"):
                    item["turn_axis"] = operation["turn_axis"]
                axis = operation.get("revolution_axis")
                axis_profile = by_source.get(axis["profile_id"]) if axis else None
                if axis_profile is not None and _kind(axis_profile, {}) == "sketch" and axis_profile["name"] == axis["profile"]:
                    item["parents"] = [axis["profile"], *(parent for parent in item["parents"] if parent != axis["profile"])]
                    item["revolution_axis"] = axis
                elif axis and operation.get("stock_revolution_axis_points"):
                    issue = "The selected native Revolution axis disagrees with the indexed sketch owner"
                    item["revolution_axis_error"] = issue
                    errors.append(diagnostic(item["name"], issue))
                if operation.get("angle2") is not None:
                    item["both_directions"], item["angle2"] = True, operation["angle2"]
                    item["turn_points"] = operation.get("turn_points")
                angle = _one_scalar(owned.get(index, {}).get("D1"))
                if angle is not None:
                    item["angle"] = angle.value
                else:
                    text = feature.get("parameters", {}).get("D1")
                    parsed = _angle_text(text) if text is not None else None
                    if parsed is not None:
                        item["angle"] = parsed
            elif kind == "fillet":
                item.update({"type": "Fillet", "kind": "fillet", "edges": dressup.get("edges", [])})
                paths = _edge_paths(dressup)
                if paths:
                    item["edge_paths"] = paths   # filletedges r1: read by swfiles/fwedges.py
                radius = _length(feature, owned.get(index, {}), "D1", "Radius")
                if radius is not None:
                    item["radius"] = radius
                item["parents"] = _dressup_parents(dressup, names) or _previous_model_parent(feature, raw)
            elif kind == "chamfer":
                item.update({"type": "Chamfer", "kind": "chamfer", "edges": dressup.get("edges", [])})
                paths = _edge_paths(dressup)
                if paths:
                    item["edge_paths"] = paths
                distance = _length(feature, owned.get(index, {}), "D1", "Distance")
                if distance is not None:
                    item["distance"] = distance
                angle = _one_scalar(owned.get(index, {}).get("D2"))
                if angle is not None and _quantity(feature, kind, "D2", feature.get("parameters", {}).get("D2", "")) == "angle":
                    item["angle"] = angle.value
                item["parents"] = _dressup_parents(dressup, names) or _previous_model_parent(feature, raw)
                if "end_cap_owner" in dressup and "angle" in item and "distance" in item:
                    cap = dressup["end_cap_owner"]
                    if cap["name"] in item["parents"]:
                        item["end_cap_owner"] = cap["name"]
            elif kind == "shell":
                item.update({"type": "Shell", "kind": "shell", "faces": []})
                thickness = _length(feature, owned.get(index, {}), "D1", "Thickness")
                if thickness is not None:
                    item["thickness"] = thickness
                item["parents"] = _previous_model_parent(feature, raw)
            elif kind == "draft" and operation.get("native_draft"):
                item.update({"type": "Draft", "kind": "draft", "native_draft": operation["native_draft"]})
            elif kind == "hole":
                item.update({"type": "HoleWzd", "kind": "hole"})
            elif kind == "sweep":
                item.update({"type": feature["xml_tag"], "kind": "sweep"})
            elif kind == "loft":
                profiles = operation.get("native_loft_profiles")
                if profiles is not None:
                    item.update({"type": "Blend", "kind": "loft", "parents": profiles,
                                 "native_loft_profiles": True})
                else:
                    item.update({"type": feature["xml_tag"], "kind": "loft"})
            elif kind == "pattern":
                native_kind = _token(feature["kind"])
                native_type = operation.get("native_type") or {
                    "lpattern": "LPattern", "linearpattern": "LPattern",
                    "cirpattern": "CirPattern", "circularpattern": "CirPattern",
                    "mirrorpattern": "MirrorPattern", "mirrorsolid": "MirrorSolid",
                }.get(native_kind, feature["xml_tag"] if _token(feature["xml_tag"]) in {"pattern", "mirror"} else feature["kind"])
                item.update({"type": native_type, "kind": native_type})
                # Keywords stores linear count/spacing pairs as D1/D3 and D2/D4.
                # The history order supplies candidate seeds until native selection
                # references are decoded; newest first matches the API parent order.
                pattern_source = _place(feature)
                candidates = [
                    candidate for candidate in raw
                    if candidate["name"]
                    and (pattern_source is None or _place(candidate) is not None and _place(candidate) < pattern_source)
                    and _kind(candidate, {}) in {
                        "extrude", "cut", "revolve", "sweep", "loft", "fillet",
                        "chamfer", "shell", "hole", "pattern", "draft", "rib", "dome",
                    }
                ]
                candidates.sort(key=lambda candidate: (
                    _place(candidate) is None,
                    -(_place(candidate) or 0),
                    -candidate["ordinal"],
                ))
                item["parents"] = [candidate["name"] for candidate in candidates]
                item["seed_candidates"] = list(item["parents"])
                plane_parent = operation.get("plane_parent")
                if native_type in {"MirrorSolid", "MirrorPattern"} and plane_parent is not None:
                    item["parents"] = [plane_parent] + [
                        parent for parent in item["parents"] if parent != plane_parent
                    ]
                mirror_plane = operation.get("mirror_plane")
                if native_type in {"MirrorSolid", "MirrorPattern"} and plane_parent is None and mirror_plane:
                    item["mirror_plane"] = mirror_plane
                    planes = [row["name"] for row in features if row.get("kind") == "plane"
                              and _plane_holds(row, mirror_plane)]
                    if len(planes) == 1:
                        item["parents"] = planes + [parent for parent in item["parents"] if parent != planes[0]]
                parameters = feature.get("parameters", {})
                owned_scalars = owned.get(index, {})
                if native_type == "LPattern":
                    for direction, count_name, spacing_name in ((1, "D1", "D3"), (2, "D2", "D4")):
                        count = _display_number(parameters.get(count_name, ""))
                        if count is not None and count >= 1 and count.is_integer():
                            item[f"D{direction}TotalInstances"] = int(count)
                        spacing = _length(feature, owned_scalars, spacing_name)
                        if spacing is None:
                            spacing = _display_number(parameters.get(spacing_name, ""))
                        if spacing is not None and spacing > 0:
                            item[f"D{direction}Spacing"] = spacing
                    item.setdefault("D2TotalInstances", 1)
                elif native_type == "CirPattern":
                    count = _display_number(parameters.get("D1", ""))
                    if count is not None and count >= 1 and count.is_integer():
                        item["TotalInstances"] = int(count)
                    # D3 is the total angle of equally spaced instances; D2, the angle between two, is taken
                    # by the rebuild. Spacing is in thousandths, as SOLIDWORKS' own export gives it.
                    total = _one_scalar(owned_scalars.get("D3"))
                    total = total.value if total is not None else _angle_text(parameters.get("D3", ""))
                    if total:
                        item["Spacing"] = total * 1000.0
                        item["EqualSpacing"] = True
            elif kind == "sheet_metal":
                item.update({"type": "SheetMetal", "kind": "sheet_metal", **_sheet_metal_settings([feature])})
            elif kind == "flat_pattern":
                # SOLIDWORKS keeps the Flat-Pattern suppressed while the part is folded; its Bend-Lines sketch
                # belongs to it
                item.update({"type": "FlatPattern", "kind": "flat_pattern", "suppressed": True,
                             "bend_lines": [f["name"] for f in raw if _token(f.get("xml_tag", "")) == "sketch"
                                            and f.get("name", "").casefold().startswith("bend-lines")]})
            elif kind == "body":
                item.update({"type": feature["kind"], "kind": "body"})
            elif kind == "stock":
                operation_kinds = _PROFILE_KINDS | {
                    "fillet", "chamfer", "shell", "pattern", "draft", "dome", "wrap", "body",
                }
                has_history = any(
                    candidate is not feature and _kind(candidate, {}) in operation_kinds
                    for candidate in raw
                )
                item.update({"type": feature["kind"], "kind": "stock" if has_history else "imported"})
            elif kind == "imported":
                item.update({"type": feature["kind"], "kind": "imported"})
            else:
                item.update({"type": feature["xml_tag"], "kind": kind})
        features.append(item)
    features, errors = _shared_sketch_copies(features, errors, _guessed_profiles(raw, by_source))
    _turned_sketches(features, by_source)
    _sheet_metal_order(features)
    return {"source": source, "units": "mm", "errors": errors, "features": features}


def _turned_sketches(features: list[dict], by_source: dict[int, dict]) -> None:
    """A Revolve whose own sketch has no curves in the file (cad-000032/2, Szkic10) turns the sketch its axis is drawn in."""
    curves = {item["name"]: bool((item.get("sketch") or {}).get("segments")) for item in features
              if item.get("type") == "ProfileFeature"}
    for item in features:
        drawn = by_source.get((item.get("turn_axis") or {}).get("sketch_id"))
        own = [parent for parent in item.get("parents", ()) if parent in curves]
        if drawn and own and not any(curves[name] for name in own) and curves.get(drawn["name"]):
            item["parents"] = [drawn["name"], *(parent for parent in item["parents"] if parent not in own)]


_COPY_NAME = re.compile(r"^(?P<base>.+)<\d+>$")


def _guessed_profiles(raw: list[dict], by_source: dict[int, dict]) -> dict[str, str]:
    """{feature: the object numbered right after it}, for features whose sketch the file does not name. Their
    sketch parent is then only the latest sketch before them (_profile_parents)."""
    following = {item["name"]: by_source.get((item.get("source_id") or 0) + 1) for item in raw if item.get("name")}
    return {item["name"]: following[item["name"]]["name"] for item in raw
            if following.get(item.get("name")) and not _profile_parents(item, raw, by_source, infer=False)}


def _shared_sketch_copies(features: list[dict], errors: list[dict], guessed: dict[str, str] | None = None,
                          ) -> tuple[list[dict], list[dict]]:
    """SOLIDWORKS stores a hidden copy, named "Sketch2<3>", when a second feature uses an
    already consumed sketch. The copy is not in SOLIDWORKS' own tree and has no support frame of
    its own. It directly follows the feature that uses it; that feature is given the original
    sketch as its profile (when it names none) and the copy is left out."""
    sketches = {item["name"]: item for item in features
                if item.get("type") == "ProfileFeature" and item.get("sketch")}
    dropped = set()
    for index, item in enumerate(features):
        match = _COPY_NAME.match(item.get("name", ""))
        if (match is None or item.get("type") != "ProfileFeature" or (item.get("sketch") or {}).get("segments")
                or match["base"] not in sketches or index == 0):
            continue
        user = features[index - 1]
        own = (guessed or {}).get(user.get("name")) == item["name"]     # created with this feature, for its sketch
        if (user.get("kind") not in (("extrude", "cut", "revolve") if own else ("extrude", "cut"))
                or user.get("type") == "ProfileFeature"):
            continue
        base = match["base"]
        if not user.get("parents"):
            user["parents"] = [base]
        elif base not in user["parents"]:
            if not own:
                continue
            drawn = {row["name"] for row in features if row.get("type") == "ProfileFeature"}
            user["parents"] = [base, *(parent for parent in user["parents"] if parent not in drawn)]
        user["native_shared_sketch"] = base
        user["native_sketch_copy"] = item["name"]       # taken out again by picked_areas
        dropped.add(item["name"])
    if not dropped:
        return features, errors
    return ([item for item in features if item.get("name") not in dropped],
            [error for error in errors if not (error.get("where") in dropped
                                               and error.get("error") == "sketch support plane is unresolved")])


__all__ = ["build_tree", "row_position"]
