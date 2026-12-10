# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compare pre-append model stamps across stock FreeCAD and FreeWorks GUI origin displays."""
from pathlib import Path


_PLANES = {"XY_Plane": "Top Plane", "XZ_Plane": "Front Plane", "YZ_Plane": "Right Plane"}


def _presentation(body, mode):
    """Only the Body and its own built-in origin objects may receive display substitutions."""
    origin = body.Origin
    children = list(origin.OriginFeatures)
    points = [o for o in children if o.TypeId == "App::Point" and o.Role == "Origin"]
    planes = {o.Role: o for o in children if o.TypeId == "App::Plane"}
    if origin.TypeId != "App::Origin" or len(points) != 1 or planes.keys() != _PLANES.keys():
        return {}
    visible = mode != "restored"
    result = {body.Name:(visible, None), origin.Name:(mode == "headless", None), points[0].Name:(visible, None)}
    for role, obj in planes.items():
        label = role.replace("_Plane", "-plane") if mode == "headless" else _PLANES[role]
        if mode == "restored":
            # On restore the imported native reference planes already own the unsuffixed labels.
            if not any(o.TypeId == "PartDesign::Plane" and o.Label == label for o in body.Group):
                return {}
            label += "001"
        result[obj.Name] = visible, label
    return result


def _normalize(previous, visible, label):
    def restore(root):
        if previous is not None:
            previous(root)
        value = root.find(".//Property[@name='Visibility'][@type='App::PropertyBool']/Bool")
        if value is not None:
            value.set("value", "true" if visible else "false")
        if label is not None:
            title = root.find(".//Property[@name='Label'][@type='App::PropertyString']/String")
            if title is not None:
                title.set("value", label)
    return restore


def append_signature(doc, body, calculate, options, expected=None, *, terminal_pattern=None):
    """Return the full original digest only when one measured display transition explains the difference."""
    current = calculate(doc, **options)
    if not expected or current == expected or Path(doc.FileName).suffix.lower() != ".fcstd":
        return current
    forms = []
    for mode in ("headless", "gui", "restored"):
        form = _presentation(body, mode)
        if (form and terminal_pattern is not None and terminal_pattern == body.Tip
                and terminal_pattern.TypeId == "PartDesign::LinearPattern"):
            # Stock GUI restores the terminal linear feature's display flag together with the Body.
            form[terminal_pattern.Name] = form[body.Name]
        forms.append(form)
    forms = [form for form in forms if form]
    def matches(form):
        return all(bool(doc.getObject(name).Visibility) == visible
                   and (label is None or doc.getObject(name).Label == label)
                   for name, (visible, label) in form.items())
    if not any(matches(form) for form in forms):
        return current
    for form in forms:
        if matches(form):
            continue
        normalizers = options["property_normalizers"].copy()
        for name, (visible, label) in form.items():
            normalizers[name] = _normalize(normalizers.get(name), visible, label)
        if calculate(doc, **{**options,"property_normalizers":normalizers}) == expected:
            return expected
    return current
