# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read-only checks for imported converted profiles. No geometry-based inference."""
_SKETCH = "Sketcher::SketchObject"


def _profile(obj):
    if obj is None:
        return None
    if obj.TypeId == _SKETCH:
        return obj
    if obj.TypeId in ("PartDesign::Pad", "PartDesign::Pocket"):
        profile = obj.Profile
        if isinstance(profile, (tuple, list)):
            profile = profile[0] if profile else None
        if getattr(profile, "TypeId", None) == _SKETCH:
            if obj.TypeId != "PartDesign::Pocket" or hasattr(profile, "FwSlotEquations"):
                return profile
    return None


def _on_edge_problem(sketch):
    """FreeCAD can keep solving against a cached projection after its link vanishes."""
    if not getattr(sketch, "ExternalTypes", ()):
        return ""
    from .rebuilderrors import _ext_flag
    refs = None
    for constraint in sketch.Constraints:
        if (not (constraint.Name or "").startswith("FWOnEdge_")
                or not getattr(constraint, "IsActive", True)
                or not getattr(constraint, "Driving", True)):
            continue
        for index in (constraint.First, constraint.Second, constraint.Third):
            if -2000 < index <= -3:
                # ExternalGeo includes the axes. Its indices remain stable when
                # ExternalGeometry has compacted away a missing edge.
                if refs is None:
                    refs = sketch.ExternalGeo
                slot = -index - 1
                if slot >= len(refs) or _ext_flag(refs[slot], "Missing") is not False:
                    return ("A converted edge is missing. Repair the On Edge relation "
                            "in Display/Delete Relations before export.")
    return ""


def dependent_rim_error(obj):
    """Mirror the marked sketch checks for body exports and a fillet's own history."""
    if obj.TypeId == "App::FeaturePython":
        # A Solid Bodies entry is a presentation object, not the feature
        # producing the shape. Never resolve it by label or index alone.
        if getattr(getattr(obj, "Proxy", None), "Type", None) != "SWStyle::SolidBody":
            return ""
        from . import multibody
        body = obj.Document.getObject(obj.Body)
        if body is None or body.TypeId != "PartDesign::Body" or obj.Index != 0:
            return ""
        tip = body.Tip
        if (tip is None or tip.TypeId != "PartDesign::Fillet"
                or tip != multibody._listed_feature(body)
                or tip.Label != obj.SolidName or tip.Shape.countElement("Solid") != 1):
            return ""
        obj = tip
    if obj.TypeId == "PartDesign::Body":
        profiles = (item for item in obj.Group if item.TypeId == _SKETCH)
    elif obj.TypeId == "PartDesign::Fillet":
        profiles = _base_profiles(obj)
    else:
        return ""
    for sk in profiles:
        if hasattr(sk, "FwRimBound") or hasattr(sk, "FwRimEvidence"):
            if not hasattr(sk, "FwRimBound") or reason(sk):
                return ("The pattern reference in %s is missing or unverified. "
                        "Repair the original sketch before export." % sk.Label)
    return ""


def _base_profiles(obj):
    # The tool and sibling features can share a body. Follow only the base chain.
    seen = set()
    while obj is not None and obj.Name not in seen:
        seen.add(obj.Name)
        profile = _profile(obj)
        if profile is not None:
            yield profile
        obj = getattr(obj, "BaseFeature", None)


def reason(obj):
    """An empty result permits a detached sketch. A marked profile must validate now."""
    sketch = _profile(obj)
    if sketch is None:
        return ""
    if hasattr(sketch, "FwSlotEquations"):
        try:
            from swfiles import converted_cap_link
            if (not sketch.isValid() or not sketch.FullyConstrained or "Touched" in sketch.State
                    or not obj.isValid() or "Touched" in obj.State):
                return "Rebuild the slot sketch and cut before export."
            converted_cap_link._require_slot_equations(sketch)
        except Exception as exc:
            return "Repair the slot width and center equations before export. " + str(exc)
    if hasattr(sketch, "FwRimBound") or hasattr(sketch, "FwRimEvidence"):
        try:
            from swfiles import rim_link
            return rim_link.reason(sketch)
        except Exception:
            return 'Pattern rim could not be verified.'
    if not hasattr(sketch, "FwConvertedCap"):
        return _on_edge_problem(sketch)
    message = "Rebuild the converted profile in %s from its original cut before export. " % sketch.Label
    try:
        # This property identifies imported point relations. The saved
        # document supplies no display text and cannot clear the warning
        # by changing the converted-curve marker to "linked".
        if hasattr(sketch, "FwExternalVertexIssue"):
            return ("External sketch vertices could not be linked. "
                    "Rebuild the sketch references before export.")
        if sketch.FwConvertedCap != "linked":
            # A loose copy of the edges. It is right as long as what it was made from is as it was opened.
            if not _as_opened(sketch):
                return message + "The original edge connection is unresolved."
            if obj is not sketch and (not obj.isValid() or "Touched" in obj.State or obj.Shape.isNull()):
                return message + "The extrusion has not rebuilt."
            return ""
        cut = getattr(sketch, "FwConvertedSupport", None)
        if (getattr(cut, "TypeId", None) != "PartDesign::Pocket"
                or cut.Document != sketch.Document or not cut.isValid()
                or "Touched" in cut.State or cut.Shape.isNull()):
            return message + "The original cut is missing or needs a rebuild."
        if not sketch.isValid() or "Touched" in sketch.State:
            return message + "The sketch has not rebuilt."
        from swfiles import converted_cap_link
        problem = converted_cap_link.validate(sketch)
        if not isinstance(problem, str):
            return message + "The connection could not be verified."
        if problem:
            return message + problem
        if obj is not sketch and (not obj.isValid() or "Touched" in obj.State or obj.Shape.isNull()):
            return message + "The extrusion has not rebuilt."
    except Exception:
        return message + "The connection could not be verified. Reopen in a compatible FreeWorks build."
    return ""


def _as_opened(sketch):
    from swfiles import converted_cap_link
    return converted_cap_link.as_opened(sketch)


def _epoch():
    # Reuse the tree observer, which also notices same-turn recompute and Undo.
    from . import fmtree
    return fmtree._reference_epoch


def paint_failure(obj):
    """Only tree painting may reuse a result, and only for this event-loop turn."""
    sketch = _profile(obj)
    if sketch is None:
        return False
    if hasattr(sketch, "FwSlotEquations"):
        return bool(reason(obj))
    if hasattr(sketch, "FwRimBound") or hasattr(sketch, "FwRimEvidence"):
        return bool(reason(sketch))
    if not hasattr(sketch, "FwConvertedCap"):
        if not getattr(sketch, "ExternalTypes", ()):
            return False
        from . import tickcache
        key = ("on_edge_missing", _epoch(), sketch.Document.Name, sketch.Name,
               sketch.ConstraintCount, tuple(sketch.State),
               tuple((getattr(src, "Name", None), tuple(names))
                     for src, names in sketch.ExternalGeometry))
        return tickcache.get(key, lambda: bool(_on_edge_problem(sketch)))
    # A validator or a support can disappear within one GUI callback. Never
    # let a previously healthy result hide either failure until the next turn.
    support = getattr(sketch, "FwConvertedSupport", None)
    if sketch.FwConvertedCap != "linked" and not hasattr(sketch, "FwExternalVertexIssue"):
        if obj is not sketch and (not obj.isValid() or "Touched" in obj.State or obj.Shape.isNull()):
            return True
        base = getattr(sketch, "FwConvertedFrom", None)
        from . import tickcache
        key = ("as_opened", _epoch(), sketch.Document.Name, sketch.Name, getattr(base, "Name", None),
               tuple(getattr(base, "State", ())))
        return tickcache.get(key, lambda: not _as_opened(sketch))
    if support is None or hasattr(sketch, "FwExternalVertexIssue"):
        return True
    try:
        from swfiles import converted_cap_link
        validator = converted_cap_link.validate
        if not callable(validator):
            return True
        # A tangent cut can remove external vertices and finish recompute
        # before the next paint. The stored binding and State can both stay
        # unchanged, so include the live links in the per-turn lookup.
        links = tuple((source.Name, tuple(names))
                      for source, names in getattr(sketch, "ExternalGeometry", ()))
        # Validate the profile once when both rows paint. Pad health is
        # independent of the sketch and must never be shared with another Pad.
        if obj is not sketch and (not obj.isValid() or "Touched" in obj.State or obj.Shape.isNull()):
            return True
        snapshot = getattr(converted_cap_link, "paint_snapshot", None)
        token = snapshot(sketch) if snapshot is not None else ()
        if token is None or (snapshot is None and hasattr(sketch, "FwCapAssociation")):
            return bool(reason(obj))
        key = ("converted_profile", _epoch(), obj.Document.Name, sketch.Name,
               snapshot, token, getattr(sketch, "FwCapAssociation", None),
               links, getattr(sketch, "ConstraintCount", None),
               validator, support.Name, tuple(support.State), tuple(sketch.State),
               getattr(sketch, "FwConvertedBindings", ""))
    except Exception:
        return bool(reason(obj))
    from . import tickcache
    return tickcache.get(key, lambda: bool(reason(sketch)))
