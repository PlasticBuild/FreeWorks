# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a stock-corner fillet after Combine in a newly modeled part."""

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from . import native_body_combine_save as combine
from . import native_combine_fillet_save as fillet
from . import native_fresh_combine as fresh
from .body_combine import stock_corner_edge

_RECORDS = Path(__file__).with_name("native_trial") / "combine-fillet-author-records.zip"
_RECORDS_HASH = "1069a2f91400e350da1607bb261835f44f9693372b5a047cfd41863a9660a28f"
_LAYOUTS = {"Add": "CombineAdd", "Subtract": "CombineSubtract"}


@lru_cache(maxsize=len(_LAYOUTS))
def _starter(mode):
    payload = _RECORDS.read_bytes()
    combine.require(sha256(payload).hexdigest() == _RECORDS_HASH,
                    "The packaged Combine fillet records failed their integrity check")
    with ZipFile(BytesIO(payload)) as records:
        manifest = (line.split("\t") for line in records.read("records.tsv").decode("ascii").splitlines())
        streams = {name: records.read(digest) for operation, name, digest in manifest if operation == mode}
    info = fillet._read(streams)
    combine.require(info.mode == mode, "The packaged Combine operation differs")
    return streams


def build(leaf, depths, mode, radius, *, outline=None, inset=None, stock=None):
    from .native_loft_author import _check_leaf, _encoders, _envelope

    _check_leaf(leaf)
    combine.require(not any(ord(ch) < 32 or ch in '\\/:*?"<>|' for ch in leaf),
                    "Choose a valid SOLIDWORKS part filename")
    records = _starter(mode)
    codec = _encoders()
    streams = {**records, **_envelope(codec), "Header2": records[combine.HEADER]}
    streams["swXmlContents/Features"] = codec["index"]["generate_index"](
        leaf, revision=179, configuration_reference=_LAYOUTS[mode])
    initial = codec["build"](dict(sorted(streams.items())))
    return fillet.rewrite(initial, radius, depths=depths, outline=outline, inset=inset, stock=stock)


def write(doc, target):
    results = fresh.result_bodies(doc, fillet=True)
    combine.require(len(results) == 1, "Use one fillet directly after Combine in a new document")
    body, = results
    feature = body.Tip
    base, edges = feature.Base
    pads, depths, selection, outline, inset, stock = fresh._model(doc, body, base)
    mode = selection[0]
    combine.require(mode in _LAYOUTS and selection[1:] == (101, 102) and stock is not None,
                    "Use Combine Add or Subtract with the lower-left stock body retained")
    combine.require(not getattr(feature, "UseAllEdges", False) and
                    edges == [stock_corner_edge(pads[0], base.Shape, independent=True)],
                    "Select only the full-height vertical edge at the stock's lower-left corner")
    radius = feature.Radius.Value / 1000
    payload = build(target.name, depths, mode, radius, outline=outline, inset=inset, stock=stock)
    with target.open("xb") as output:
        output.write(payload)
    fillet.verify_saved(body, target, radius, depths, mode=mode)
