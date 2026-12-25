# SPDX-License-Identifier: LGPL-2.1-or-later
"""Parts changed inside an assembly or a drawing opened from a SOLIDWORKS file.

The native assembly writer writes places, mates and states into a copy of the .sldasm and copies the part files beside
it. It never writes a part, so a feature added to a part was lost at Save As without a word. remember() keeps what every
part was when the assembly was opened; changed() names the parts that are something else now, and the save stops on them.
A drawing (slddrw/fcbridge.py) does the same for its models with keep() and changed().

What a part was is kept in the Meta of the document that holds it, under the part's internal name: it stays with the
document through a FreeCAD file and back. A part is compared by its shapes (volume, area, centre) and by its features,
sketches and datums (save_guard's two fingerprints, one object at a time). An assembly document holds the sketches of
every part, so save_guard.fingerprint(body), which looks at all sketches of the document, can't be used on it as it is.
"""

import base64
import json
import re
import zlib
from types import SimpleNamespace

import FreeCAD as App

META = "FreeWorksPartsAsOpened"
REASON = ("Cannot export %s. These parts were changed after the %s was opened, and FreeCAD can't write %s to SOLIDWORKS "
          "files yet: %s.\n\nUndo these changes, or save the %s as a FreeCAD file (.FCStd), which keeps them.")
OWN_REASON = ("Cannot export %s. These were made or changed in the assembly itself after it was opened, and FreeCAD can't write "
              "them to SOLIDWORKS files yet: %s.\n\nUndo these changes, or save the assembly as a FreeCAD file (.FCStd), "
              "which keeps them.")
KINDS = {"assembly": "changed parts of an assembly", "drawing": "these changes"}
SHOWN = 8       # names in the message


def _walk(asm):
    """(assemblies, parts) an assembly shows, once each, itself and its subassemblies included."""
    found, seen = [], set()
    waiting, assemblies = [asm], []
    while waiting:
        assemblies.append(waiting.pop())
        for item in assemblies[-1].Group:
            target = getattr(item, "LinkedObject", None)
            target = target.getLinkedObject(True) if target is not None else None
            if target is None or (target.Document.Name, target.Name) in seen:
                continue
            seen.add((target.Document.Name, target.Name))
            if target.TypeId == "Assembly::AssemblyObject":
                waiting.append(target)
            else:
                found.append(target)
    return assemblies, found


def parts(asm):
    """The parts an assembly shows, once each, also those of its subassemblies."""
    return _walk(asm)[1]


def _own(asm):
    """What was made in the assembly itself: sketches, planes, axes, points and solids. Not what FreeWorks draws for
    itself (Part::FeaturePython), and not components, mates and assembly features: the writer judges those."""
    return [o for o in [*asm.Group, *asm.Document.RootObjects]
            if o.TypeId.startswith(("Part::", "PartDesign::", "Sketcher::")) and o.TypeId != "Part::FeaturePython"]


def _pieces(part):
    """(shapes, features): the bodies and loose shapes of a part, and every object they are made of."""
    if part.TypeId == "Assembly::AssemblyObject":
        return _own(part), _own(part)
    if part.TypeId == "PartDesign::Body":
        return [part], list(part.Group)
    if not hasattr(part, "Group"):
        return [part], [part]
    shapes, features = [], []
    for child in part.Group:
        if child.TypeId == "App::Origin":
            continue
        if child.TypeId == "PartDesign::Body" or hasattr(child, "Group"):
            more = _pieces(child)
            shapes += more[0]
            features += more[1]
            continue
        features.append(child)
        if child.isDerivedFrom("Part::Feature") and not child.isDerivedFrom("Part::Part2DObject"):
            shapes.append(child)
    return shapes, features


def _size(shape):
    """Volume, area, centre and number of faces. Not the box: that of a curved face follows its display mesh, which a
    FreeCAD file does not keep."""
    if shape is None or shape.isNull():
        return None
    try:
        centre = shape.CenterOfGravity
    except Exception:       # nothing with a mass
        centre = (0.0, 0.0, 0.0)
    return [shape.Volume, shape.Area, *centre, len(shape.Faces)]


def _row(obj):
    """[name, type, label, main values and sketch as one text, {other property: value}] of one feature."""
    from . import save_guard
    alone = SimpleNamespace(Group=[obj], Document=None, Shape=None)
    others = save_guard.props_fingerprint(alone)
    others = others[others.index("[") + 1:-1] if "[" in others else ""
    return [save_guard.fingerprint(alone), dict(text.partition("=")[::2] for text in others.split(";") if text)]


def take(part):
    """What a part is now."""
    shapes, features = _pieces(part)
    return {"shapes": {o.Name: _size(getattr(o, "Shape", None)) for o in shapes},
            "rows": {o.Name: _row(o) for o in features}}


def _same_size(a, b):
    if a is None or b is None:
        return a is b
    (volume, area, *centre, faces), (volume_b, area_b, *centre_b, faces_b) = a, b
    return (faces == faces_b and abs(area - area_b) <= 1e-7 * abs(area) + 1e-9
            and abs(volume - volume_b) <= 1e-7 * abs(volume) + 1e-9
            and all(abs(x - y) <= 1e-5 + 1e-7 * abs(x) for x, y in zip(centre, centre_b)))


_NUMBER = re.compile(r"-?\d+\.?\d*(?:e[-+]?\d+)?")
_EMPTY = ("", "0", "[]", "[0]", "None", "False")     # a restored Linear Pattern has [0] where it had []


def _same_text(a, b):
    """Equal but for the last digits of its numbers: a sketch that is solved again, or restored, differs in those."""
    if a == b:
        return True
    return (_NUMBER.sub("#", a) == _NUMBER.sub("#", b)
            and all(abs(float(x) - float(y)) <= 1e-6 + 1e-8 * abs(float(x))
                    for x, y in zip(_NUMBER.findall(a), _NUMBER.findall(b))))


def same(before, now):
    if before["shapes"].keys() != now["shapes"].keys() or before["rows"].keys() != now["rows"].keys():
        return False
    if not all(_same_size(before["shapes"][n], now["shapes"][n]) for n in before["shapes"]):
        return False
    for name, (main, others) in before["rows"].items():
        main_now, others_now = now["rows"][name]
        if not _same_text(main, main_now):
            return False
        for prop, value in others_now.items():
            old = others.get(prop, "")      # a newer FreeWorks can give a feature a property it did not have
            if not _same_text(old, value) and not (old in _EMPTY and value in _EMPTY):
                return False
    return True


def _packed(rows):
    return base64.b64encode(zlib.compress(json.dumps(rows).encode("utf-8"), 6)).decode("ascii")


def _kept(doc):
    text = doc.Meta.get(META)
    return json.loads(zlib.decompress(base64.b64decode(text)).decode("utf-8")) if text else {}


def remember(doc):
    """Keep what every part of the assemblies in doc is, right after they were opened from the file, and what stands in
    the assemblies themselves."""
    tops = [asm for asm in doc.Objects if asm.TypeId == "Assembly::AssemblyObject"]
    keep([part for asm in tops for part in parts(asm)] + tops)


def keep(found):
    """Keep what these parts are, each in its own document. A part that is kept already stays as it is there."""
    new = {}
    for part in found:
        new.setdefault(part.Document.Name, {})[part.Name] = part
    for held in new.values():
        holder = next(iter(held.values())).Document
        kept, missing = _kept(holder), {}
        for name, part in held.items():
            if name not in kept:
                try:
                    missing[name] = take(part)
                except Exception as exc:        # never in the way of opening the file
                    App.Console.PrintWarning("FreeCAD files: %s could not be recorded as opened (%s)\n"
                                             % (part.Label, exc))
        if missing:     # written only then: a change of Meta marks a file as changed
            holder.Meta = dict(holder.Meta, **{META: _packed({**kept, **missing})})


def changed(found):
    """Labels of those of these parts that are not what they were when their file was opened. A part put in later is not
    judged here: the writers look at added components themselves."""
    out, kept = [], {}
    for part in found:
        doc = part.Document
        if doc.Name not in kept:
            kept[doc.Name] = _kept(doc)
        before = kept[doc.Name].get(part.Name)
        if before is not None:
            differs = not same(before, take(part))
        else:       # a FreeCAD file from before this was kept: volume and area are in the body's own mark
            from .part import shape_key
            shape = getattr(part, "FwSourceShape", "")
            differs = bool(shape) and shape.split("|")[:2] != shape_key(part.Shape).split("|")[:2]
        if differs:
            out.append(part.Label)
    return out


def _own_changes(asm):
    """Names of what was made, changed or deleted in the assembly itself since it was opened."""
    before = _kept(asm.Document).get(asm.Name)
    if before is None:          # not opened from a file, or by an older version
        return []
    now, out = take(asm), []
    for name in {**before["rows"], **now["rows"]}:
        was, is_now = ({k: {name: rec[k][name]} if name in rec[k] else {} for k in rec} for rec in (before, now))
        if not same(was, is_now):
            obj = asm.Document.getObject(name)
            out.append(obj.Label if obj is not None else name)
    return out


def reason(asm):
    """Why an assembly can't be written because of its parts or of what was made in it, or None."""
    assemblies, found = _walk(asm)
    labels = changed(found)
    if labels:
        return refusal(asm.Document.Label, "assembly", labels)
    own = [label for a in assemblies for label in _own_changes(a)]
    return OWN_REASON % (asm.Document.Label, _names(own)) if own else None


def _names(labels):
    more = " and %d more" % (len(labels) - SHOWN) if len(labels) > SHOWN else ""
    return ", ".join(labels[:SHOWN]) + more


def refusal(name, kind, labels):
    return REASON % (name, kind, KINDS[kind], _names(labels), kind)
