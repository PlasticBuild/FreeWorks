"""Compose the measured native circular-emboss archive from its source records."""

from dataclasses import replace
from math import isclose

from . import native_formed_recipient_history as history_codec
from . import native_formed_recipient_metadata as metadata_codec
from . import native_formed_recipient_mass as mass_codec
from . import native_forming_geometry as geometry_codec
from .native_configured_cut_records import tools
from .native_forming_recipient import RESOLVED, decode, require
from .native_forming_tool_path import read_tool_paths, retarget_linked_path
from .native_forming_link_mode import read_link_mode
from .native_forming_placement import rewrite_placement


def near(a, b):
    return isclose(a, b, abs_tol=1e-8, rel_tol=0)


def _streams(archive):
    return {name: stream.expanded for name, stream in archive.streams.items()}


def read(data):
    archive_codec, _ = tools()
    return decode(_streams(archive_codec["parse_archive"](data)))


def link_mode(data):
    archive_codec, _ = tools()
    streams = _streams(archive_codec["parse_archive"](data))
    return read_link_mode(streams[RESOLVED], manager=streams.get("Contents/CMgr")).mode


def rewrite(data, depth_mm, *, keep_delta=False, tool_leaf=None):
    """Qualify original, synthesize changed members, then re-read format and geometry."""
    from .sw2fc import xt

    archive_codec, graph_codec = tools()
    partition = geometry_codec.PARTITION
    archive = archive_codec["parse_archive"](data)
    source = _streams(archive)
    previous = decode(source)
    depth_changed = not near(previous.depth, depth_mm)
    if not depth_changed and tool_leaf in (None, previous.tool_path):
        return data, (), previous, geometry_codec.read_geometry(source[partition], xt)

    revised = {}
    if depth_changed:
        history = history_codec.rewrite_form_history(source[RESOLVED], previous.depth, depth_mm,
                                                    xt=xt, graph_codec=graph_codec)
        revised = metadata_codec.rewrite_metadata(source, previous.depth, depth_mm)
        require(not revised.keys() & {RESOLVED, partition},
                "Native recipient metadata overlapped an authored member")
        revised[RESOLVED] = rewrite_placement(history, previous.depth, depth_mm,
                                               manager=source.get("Contents/CMgr"))
        revised[partition] = geometry_codec.write_partition(source[partition], xt, previous.depth, depth_mm,
                                                            keep_delta=keep_delta)
        paths = read_tool_paths(source[RESOLVED], manager=source.get("Contents/CMgr"))
        if paths.outer_alias is not None:
            revised.update(mass_codec.regenerate_mass_cache(
                source | revised, previous.depth, depth_mm, xt=xt, read_geometry=geometry_codec.read_geometry,
            ))
    if tool_leaf not in (None, previous.tool_path):
        history = revised.get(RESOLVED, source[RESOLVED])
        revised[RESOLVED] = retarget_linked_path(history, previous.tool_path, tool_leaf,
                                                manager=source.get("Contents/CMgr"))
    require(all(body != source[name] for name, body in revised.items()), "The change plan contains an unchanged member")

    encoded = archive_codec["rewrite_archive"](archive, revised, relocate=True)
    reread = _streams(archive_codec["parse_archive"](encoded))
    require(reread == source | revised, "Native formed recipient changed additional members")
    verified = decode(reread)
    require(near(verified.depth, depth_mm) and verified.tool_path == (tool_leaf or previous.tool_path)
            and replace(verified, depth=previous.depth, tool_path=previous.tool_path) == previous,
            "The new native archive changed an unsupported recipient property")
    geometry = geometry_codec.read_geometry(reread[partition], xt)
    require(near(geometry.tip_top_mm, -depth_mm) and near(geometry.tip_bottom_mm, -depth_mm - previous.thickness),
            "The archived solid does not agree with the written emboss depth")
    return encoded, tuple(sorted(revised)), verified, geometry
