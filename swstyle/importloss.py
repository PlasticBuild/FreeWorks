"""A converter-confirmed missing face is distinct from an intentional sheet."""

MESSAGE = ("The source import lost one or more faces. Reimport the complete "
           "geometry before exporting.")


def _marked(obj):
    return obj is not None and getattr(obj, "FwIncompleteImport", False) is True


def incomplete(obj):
    """Check direct objects, Body wrappers and their generated base features."""
    if obj is None:
        return False
    if _marked(obj):
        return True
    kind = getattr(obj, "TypeId", "")
    if kind == "PartDesign::Body":
        return _marked(getattr(obj, "BaseFeature", None)) or _marked(getattr(obj, "Tip", None))
    if kind in ("PartDesign::FeatureBase", "PartDesign::Feature", "PartDesign::FeaturePython"):
        if _marked(getattr(obj, "BaseFeature", None)):
            return True
        if kind == "PartDesign::FeatureBase":
            return any(_marked(source) for source in obj.OutList)
    return False


def require_complete(obj):
    if incomplete(obj):
        raise RuntimeError("Cannot export %s. %s" % (obj.Label, MESSAGE))
