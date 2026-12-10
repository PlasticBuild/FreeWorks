"""Assemble the measured Detail A child around its label encoder."""

from struct import unpack

from .detail_child_model import author_model_occurrence
from .detail_child_planes import author_late_planes, author_pretransform
from .detail_child_producer import author_child_producer
from .detail_child_transform import author_child_transform
from .detail_history import CHILD_OUTLINE, require
from .detail_nodes import CHILD_CENTER


LABEL_END = 3765
MODEL_OUTLINE = (.1828152860540564, .043256603132281995, .25961528537451495, .12005653972486088)
VIEW_REFERENCES = (331, 341, 326, 267, 270)


def author_child(context, build_label, *, resaved=False):
    """Construct native child records from the authored Front and a label encoder."""
    label = build_label(context)
    require(type(label) is bytes and len(label) == LABEL_END, "Unexpected Detail label boundary")
    front = context.front_definition
    when = {"creation_stamp": context.creation_stamp, "fraction_ticks": context.fraction_ticks}
    crop_id, stamp = unpack("<II", context.producer_token)
    require(crop_id == 18 and stamp == context.creation_stamp, "The child must reference its own parent crop")

    occurrence = author_model_occurrence(front, **when, resaved=resaved)
    planes = author_late_planes(front, context.front_body_at, **when, resaved=resaved).result
    pretransform = author_pretransform(front, context.front_body_at, **when).result
    transform = author_child_transform(front, xy=CHILD_CENTER, outline=CHILD_OUTLINE,
                                       model_outline=MODEL_OUTLINE, references=VIEW_REFERENCES)
    producer = author_child_producer(crop_id=crop_id, creation_stamp=stamp, component_alias=0x806b,
                                     terminal_ref=0xb9, child_xy=CHILD_CENTER, projection_flag=3 if resaved else 1)
    return label + occurrence + planes + pretransform + transform + producer
