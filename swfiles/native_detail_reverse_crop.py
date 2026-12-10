# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore the 16 mm paper crop on the measured authored Detail A native returns."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from

from . import native_detail_crop as common
from .native_detail_reverse_crop_cache import read_cache, rewrite_cache


CODEC = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"
MODEL_SHA256 = "e226343a00019e2a43e37e8dbfdf621cf49468f7fa7cdebe62c7c3384da765ed"
SOURCE_LAYOUTS = {
    "ce05db2dcc6dcad4b05d45e58d64a1f22fec0681a279b2e1450d8821fcbe69cb": (49826, 2633, 7305),
    "79229cbb6c27333316ad5de888473485511a2066e3147f724cd6a059d5ff1451": (50040, 2633, 7305),
    "d007be26f96632dc4b52272158c58924bc4e1914ebffc769f6072044d8cc0c3d": (49828, 2633, 7305),
}
LAYOUTS = {
    (49826, 2633, 7305): (-174, -8),
    (49828, 2633, 7305): (-172, -8),
    (50040, 2633, 7305): (40, -8),
    (50088, 2665, 7305): (88, 24),
}


@dataclass(frozen=True)
class Crop:
    radius_mm: int
    detail_shift: int
    aggregate_shift: int

    def at(self, member, offset):
        if member == common.HEADER or (member == common.DEFINITION and offset < 2700):
            return offset + self.aggregate_shift
        if member == common.DEFINITION:
            return offset + self.detail_shift
        return offset


def structure(streams):
    require = common.require
    members = (common.DEFINITION, common.HEADER, common.DISPLAY)
    require(set(members) | {common.HISTORY, common.KEYWORDS, common.PROPERTIES, common.GEOMETRY}
            <= streams.keys(), "Incomplete native authored Detail")
    lengths = tuple(len(streams[name]) for name in members)
    require(lengths in LAYOUTS and len(streams[common.HISTORY]) == 101, "Unqualified authored Detail layout")
    return lengths


def inspect(streams, *, outline_tolerance=0.0):
    """Read the measured tagged scene, edited crop values and real cache geometry."""
    lengths = structure(streams)
    detail_shift, aggregate_shift = LAYOUTS[lengths]
    require = common.require
    common.verify_links(streams)
    raw = streams[common.DEFINITION]
    for offset, name in common.CLASSES:
        value = name.encode("ascii")
        tag = common.CLASS_TAG + pack("<H", len(value)) + value
        require(raw.count(tag) == 1 and raw.startswith(tag, offset + detail_shift),
                f"Unqualified authored Detail {name} owner")
    local_x, local_y, local_z, rim_x, rim_y, rim_z = unpack_from("<6d", raw, 16556 + detail_shift)
    paper_x, paper_y = unpack_from("<2d", streams[common.DISPLAY], 4029)
    require(all(common.close(a, b) for a, b in zip(
        (local_x, local_y, local_z, rim_y, rim_z, paper_x, paper_y),
        (common.SKETCH_CENTER_X, 0., 0., 0., 0., *common.PARENT_CENTER), strict=True)),
        "Unqualified authored Detail crop direction or anchors")
    radius_mm = round((rim_x - local_x) * 2000)
    require(radius_mm in (15, 16) and common.close(rim_x - local_x, radius_mm / 2000),
            "Unqualified authored Detail radius")
    scope = Crop(radius_mm, detail_shift, aggregate_shift)
    for name, fields in common.fields_for_measured_crop(radius_mm, paper_center=(paper_x, paper_y),
                                                        sketch_center_x=local_x).items():
        for offset, expected in fields.items():
            actual, = unpack_from("<d", streams[name], scope.at(name, offset))
            require(common.close(actual, expected), f"Unexpected authored crop operand in {name} at {offset}")
    read_cache(streams[common.GEOMETRY], radius_mm, outline_tolerance=outline_tolerance)
    return scope


def rewrite(raw, paper_radius_mm, *, codec=None):
    """Apply the measured reverse crop and emit new cache from the unchanged R10 part."""
    source = sha256(raw).hexdigest()
    common.require(source in SOURCE_LAYOUTS and paper_radius_mm in (15, 16), "Unqualified authored Detail source or target radius")
    if codec is None:
        codec = run_path(str(CODEC))
    archive = codec["parse_archive"](raw)
    original = {name: member.expanded for name, member in archive.streams.items()}
    common.require(structure(original) == SOURCE_LAYOUTS[source], "Authored Detail source layout changed")
    before = inspect(original)
    common.require(before.radius_mm == 15, "Expected a native 15 mm authored Detail source")
    if paper_radius_mm == 15:
        return raw
    changed = {}
    for name, fields in common.fields_for_measured_crop(paper_radius_mm).items():
        buffer = bytearray(original[name])
        for offset, value in fields.items():
            pack_into("<d", buffer, before.at(name, offset), value)
        changed[name] = bytes(buffer)
    changed[common.GEOMETRY] = rewrite_cache(original[common.GEOMETRY], paper_radius_mm)
    output = codec["rewrite_archive"](archive, changed, relocate=True)
    readback = codec["parse_archive"](output)
    common.require(readback.streams.keys() == archive.streams.keys(), "Reverse Detail archive inventory changed")
    for name, old in archive.streams.items():
        new = readback.streams[name]
        common.require(new.expanded == changed.get(name, old.expanded), f"Unexpected reverse crop change to {name}")
        if name not in changed:
            common.require(raw[old.payload:old.end] == output[new.payload:new.end], f"Unexpected packed change to {name}")
    current = inspect({name: row.expanded for name, row in readback.streams.items()})
    common.require(current == Crop(16, before.detail_shift, before.aggregate_shift), "Reverse crop failed readback")
    return output
