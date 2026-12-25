"""Conservative admission checks. Do not enable additional geometry decoders."""
from bisect import bisect_right


class AmbiguousOwnership(ValueError):
    pass


def check_history(rows):
    """Return explicit sketch claims only where Hole Wizard ownership matters."""
    if not any(row.get("kind") == "HoleWizard" for row in rows):
        return {}
    error = "Hole Wizard sketch ownership is missing or inconsistent."
    by_id = {}
    for row in rows:
        key = row.get("source_id")
        if type(key) is not int or key in by_id:
            raise AmbiguousOwnership(error)
        by_id[key] = row

    claims = {}
    for owner, row in by_id.items():
        props = row.get("properties", {})
        wizard = row.get("kind") == "HoleWizard"
        if not isinstance(props, dict) or (wizard and (owner <= 0 or not props.get("DissectableChildren"))):
            raise AmbiguousOwnership(error)
        children = set()
        for field in ("DissectableChildren", "Profile"):
            if field not in props:
                continue
            if not isinstance(props[field], str) or (wizard and field == "Profile"):
                raise AmbiguousOwnership(error)
            for raw in props[field].split(","):
                token = raw.strip()
                if not (token.isascii() and token.isdecimal() and len(token) <= 10):
                    raise AmbiguousOwnership(error)
                child = int(token)
                target = by_id.get(child)
                if child <= 0 or child in claims or not target or target.get("kind") != "Sketch":
                    raise AmbiguousOwnership(error)
                if target.get("parent_id") not in (None, owner):
                    raise AmbiguousOwnership(error)
                claims[child] = owner
                children.add(child)
        if wizard and row.get("child_ids") and sorted(children) != sorted(row["child_ids"]):
            raise AmbiguousOwnership(error)
    for child, row in by_id.items():
        parent = row.get("parent_id")
        if by_id.get(parent, {}).get("kind") == "HoleWizard" and claims.get(child) != parent:
            raise AmbiguousOwnership(error)
    return claims


def check_origins(payload, names, claims):
    """Recognize origin rosters for admission only. Leave normal decoding untouched."""
    from . import legacy_markers as lm

    def origin(data, offset):
        fields = lm._record_fields(data, offset)
        return (fields is not None and fields + 2 <= len(data)
                and lm._u16(data, fields) in (0x17, 0x1B)
                and lm._curve_fields(data, offset) is None)

    def audit_point(data, offset):
        return lm._point_record(data, offset) or origin(data, offset)

    owners = {n.offset: n.object_id for n in names}
    offsets = sorted(owners)
    heads = lm._record_heads(payload)
    for index, head in enumerate(heads):
        if not origin(payload, head):
            continue
        group = (lm._sketch_at(payload, heads, index, point_test=audit_point)
                 or lm._raw_sketch_at(payload, heads, index, point_test=audit_point))
        if not group:
            continue
        owner = bisect_right(offsets, head) - 1
        if (owner < 0 or owners[offsets[owner]] not in claims
                or bisect_right(offsets, group.curves[-1]) != owner + 1):
            raise AmbiguousOwnership("An origin sketch has no unambiguous declared owner.")
