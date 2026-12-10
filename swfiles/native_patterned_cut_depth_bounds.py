# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the model and saved orthographic bounds of the patterned boss."""

from math import hypot, isclose, sqrt
from struct import pack_into, unpack_from

from .native_formed_recipient_metadata import HEADER_BOX_FROM_END, HEADER_BOX_PREFIX, HEADER_BOX_SUFFIX
from .native_formed_recipient_metadata import HEADER_CLASS, PLANE, VIEW_CLASS


CONFIG = "Contents/Config-0"
MODEL_HEADER = CONFIG + "-ModelHeader"
HEADER = "Header2"
LIGHTWEIGHT = CONFIG + "-LWDATA"


def close(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=2e-14)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def solid_box(outer, depth):
    half = depth / 2
    return (0., 0., half, outer, outer, depth, -outer, -outer, 0.,
            sqrt(outer * outer + outer * outer + half * half))


def view_boxes(outer, depth):
    width = outer + outer * .1
    half = depth / 2
    span = half + half * .1
    high, low = half + span, half - span
    center = (high + low) / 2
    radius = hypot(width, span)
    top = (0., 0., 0., width, width, 0., -width, -width, 0., sqrt(width * width + width * width))
    front = (0., 0., center, width, 0., high, -width, 0., low, radius)
    right = (0., 0., center, 0., width, high, 0., -width, low, radius)
    return top, front, right, (span, -span)


def patch_box(payload, at, before, after):
    actual = unpack_from(f'<{len(before)}d', payload, at)
    require(all(close(a, b) for a, b in zip(actual, before, strict=True)),
            f'The saved boss bounds disagree at {at}')
    for index, (old, new) in enumerate(zip(before, after, strict=True)):
        if old != new:
            pack_into('<d', payload, at + index * 8, new)


def bounds_replacements(streams, outer, before, after, *, outer_after=None):
    """Retarget the aligned Config, ModelHeader, and lightweight view boxes."""
    outer_after = outer if outer_after is None else outer_after
    if before == after and outer == outer_after:
        return {}
    config, model, header, light = (streams[name] for name in (CONFIG, MODEL_HEADER, HEADER, LIGHTWEIGHT))
    plane = config.find(PLANE, 2300, 2500)
    require(plane >= 0 and config.find(PLANE, plane + 1, 2500) < 0, 'Expected the original model bounds carrier')
    config_at = plane + 52
    model_at = len(model) - HEADER_BOX_FROM_END
    require(model == header and model.startswith(HEADER_CLASS) and model_at >= len(HEADER_BOX_PREFIX) and
            model[model_at-len(HEADER_BOX_PREFIX):model_at] == HEADER_BOX_PREFIX and
            model[model_at+80:].startswith(HEADER_BOX_SUFFIX), 'The patterned boss header bounds are not framed')
    require(len(light) == 1437 and light[92:].startswith(VIEW_CLASS) and
            config[config_at-8:config_at] == bytes(7) + b'\x01' and
            config[config_at:config_at+80] == model[model_at:model_at+80] == light[4:84],
            'The three native boss bounds copies disagree')
    updated_config, updated_header, updated_light = map(bytearray, (config, model, light))
    old_box, new_box = solid_box(outer, before), solid_box(outer_after, after)
    for data, position in ((updated_config, config_at), (updated_header, model_at), (updated_light, 4)):
        patch_box(data, position, old_box, new_box)
    old_views, new_views = view_boxes(outer, before), view_boxes(outer_after, after)
    for position, old, new in zip((341, 735, 1133, 955), old_views, new_views, strict=True):
        patch_box(updated_light, position, old, new)
    patch_box(updated_light, 1337, old_views[-1], new_views[-1])
    if outer != outer_after:
        width, new_width = old_views[0][3], new_views[0][3]
        for position, count in ((545, 2), (939, 1), (1353, 1)):
            patch_box(updated_light, position, (width, -width) * count, (new_width, -new_width) * count)
    after_header = bytes(updated_header)
    return {CONFIG: bytes(updated_config), MODEL_HEADER: after_header, HEADER: after_header,
            LIGHTWEIGHT: bytes(updated_light)}
