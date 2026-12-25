"""Narrow standalone Save As for a single unchanged, independently imported body."""
import hashlib
import json
import os
import uuid

TOKEN = "FwCleanPartId"
PREFIX = "FreeWorksCleanPart_"


def _digest(body):
    from . import save_guard
    group = list(body.Group)
    shape = body.Shape
    if (not group or len(shape.Solids) != 1 or not shape.isValid()
            or any("Invalid" in o.State or "Touched" in o.State for o in [body] + group)):
        raise ValueError("Incomplete or invalid part")
    if not body.Tip or body.Tip not in group:
        raise ValueError("Missing tip")
    fields = [body.Name, body.Label, body.Tip.Name, body.FwSourceFile, body.FwSourceSha,
              body.FwSourceTree, body.FwSourceProps,
              save_guard.fingerprint(body, canonical_axes=True), save_guard.props_fingerprint(body),
              save_guard.datum_fingerprint(body)]
    for obj in [body] + group:
        fields.append([obj.Name, obj.Label, list(obj.ExpressionEngine)])
        if hasattr(obj, "Placement"):
            p = obj.Placement
            fields.append([round(v, 9) for v in (*p.Base, *p.Rotation.Q)])
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()


def _require_root(body):
    # A local shape may still be identical after a parent or link moves.
    # Decline even identity containers and any other incoming dependency.
    if body not in body.Document.RootObjects or body.InList:
        raise ValueError("Selected body is nested or referenced")
    local = body.Placement
    world = body.getGlobalPlacement()
    if (*world.Base, *world.Rotation.Q) != (*local.Base, *local.Rotation.Q):
        raise ValueError("Selected body has an external transform")


def remember(body):
    """Separate positive admission from legacy FwSourceFile on imported solids."""
    doc = body.Document
    if hasattr(body, TOKEN):
        return
    _require_root(body)
    token = uuid.uuid4().hex
    body.addProperty("App::PropertyString", TOKEN, "Source file")
    setattr(body, TOKEN, token)
    body.setEditorMode(TOKEN, 2)
    doc.recompute()
    doc.Meta = {**doc.Meta, PREFIX + token: _digest(body)}


def export_clean(objs, path, year):
    from . import save, save_guard
    refusal = "Select one unchanged, verified part and a new SLDPRT file, or save as FCStd."
    if (len(objs) != 1 or objs[0].TypeId != "PartDesign::Body"
            or os.path.splitext(path)[1].lower() != ".sldprt"
            or year not in (None, "", "source") or os.path.lexists(path)):
        raise save.SaveError(refusal)
    body = objs[0]
    doc = body.Document
    try:
        token = getattr(body, TOKEN, "")
        if (not token or doc.getObject(body.Name) is not body or getattr(doc, "Partial", False)
                or sum(getattr(o, TOKEN, "") == token for o in doc.Objects) != 1
                or not doc.Meta.get(PREFIX + token)):
            raise save.SaveError(refusal)
        doc.recompute()
        _require_root(body)
        if (doc.Meta[PREFIX + token] != _digest(body)
                or not body.FwSourceTree or not body.FwSourceProps
                or save.source_configurations(body) != 1):
            raise save.SaveError(refusal)
        # Digest above covers the current tree and the unmodified import records.
        # The ordinary unchanged-source check remains exact on all other routes.
        if save_guard.datums_moved(body) or save_guard.props_changed(body):
            raise save.SaveError(refusal)
        _require_root(body)
        source, data = save_guard.checked_part(body.FwSourceFile, body.FwSourceSha, capture=True)
        if source != body.FwSourceFile or hashlib.sha256(data).hexdigest() != body.FwSourceSha:
            raise save.SaveError(refusal)
    except save.SaveError:
        raise
    except Exception as exc:
        raise save.SaveError(refusal) from exc
    # Exclusive create also prevents a late collision with an input or another export.
    try:
        with open(path, "xb") as stream:
            if stream.write(data) != len(data):
                raise OSError("Incomplete part export")
    except OSError as exc:
        raise save.SaveError("Native part export failed. Check the new destination.") from exc
