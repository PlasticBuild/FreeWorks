# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add the measured editable Detail A to a freshly encoded Front sheet."""

from time import time_ns

from .detail_child import author_child
from .detail_definition import assemble_definition
from .detail_label import author_label


KEYS = ("Contents/Definition", "Header2", "swXmlContents/KeyWords")


def add_detail(streams):
    stamp, nanoseconds = divmod(time_ns(), 1_000_000_000)
    detail = assemble_definition(
        *(streams[key] for key in KEYS), creation_stamp=stamp, fraction_ticks=nanoseconds // 100,
        build_child=lambda context: author_child(context, lambda item: author_label(item.front_definition)),
    )
    return {**streams, **dict(zip(KEYS, (detail.definition, detail.header2, detail.keywords), strict=True))}
