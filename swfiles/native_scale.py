# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the editable terminal Scale definition during supported native Save As."""

from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path

from .body_transform import UniformScale, matches_result


MARKER = "FreeWorksNativeScaleState"
SOURCE = "FreeWorksNativeScaleSource"


@lru_cache(maxsize=1)
def writer():
    directory = Path(__file__).resolve().with_name("native_trial") / "cylinder_core/part-configuration-suppression"
    return run_path(str(directory / "write_uniform_scale.py"))


def signature(body):
    from . import fctree

    tip = body.Tip
    if not isinstance(getattr(tip,"Proxy",None),UniformScale) or not getattr(tip,"BaseFeature",None):
        raise ValueError("Expected the original editable Scale and its source feature")
    data = fctree.body_data(body)
    data["features"][-1].pop("volume",None)
    locations = [(feature.Name,feature.Label,feature.TypeId,str(feature.Placement),list(feature.ExpressionEngine))
                 for feature in (body,*body.Group)]
    state = (data,locations,tip.Name,tip.BaseFeature.Name,bool(tip.Suppressed),bool(body.AllowCompound))
    return sha256(json.dumps(state,sort_keys=True).encode()).hexdigest()


def remember(doc, body, path):
    if not isinstance(getattr(body.Tip,"Proxy",None),UniformScale):
        return
    try:
        digest = sha256(Path(path).read_bytes()).hexdigest()
        if digest in writer()["SOURCES"]:
            doc.Meta = {**doc.Meta,MARKER:signature(body),SOURCE:digest}
    except (AttributeError,KeyError,OSError,TypeError,ValueError):
        return


def write(doc, body, target):
    from . import part
    from .sw2fc import xt

    if signature(body) != doc.Meta.get(MARKER):
        raise ValueError("Native Scale Save As supports edits to the scale factor only")
    source = Path(doc.Meta["FreeWorksSource"])
    source_bytes = source.read_bytes()
    digest = sha256(source_bytes).hexdigest()
    if digest != doc.Meta.get(SOURCE):
        raise ValueError("The native Scale source changed since opening")
    support = writer()
    previous = support["SOURCES"][digest].previous_factor
    factor = body.Tip.Factor
    if factor == previous:
        target.write_bytes(source_bytes)
    else:
        support["write"](source,target,factor,Path(xt.__file__))
    reference = part.reference_shape(part.exact_bodies(str(target),use_bridge=False))
    if not matches_result(body.Shape,reference,{"uniform_factor":factor}):
        raise ValueError("The native Scale output differs from the editable FreeCAD solid")
