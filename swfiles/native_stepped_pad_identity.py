# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As identities for the 2016 and 2024 stepped two-Pad part."""
from pathlib import PureWindowsPath
import re
from struct import pack, unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import quoteattr

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, require
from .native_corner_mirror_labels import _declaration, _string
from .native_counterbore_pmi import PMI
from .native_file_title_metadata import STREAM as FILE_INFO
from .native_grid_labels import _wide
from .sldtree.archive import read_classes


INDEX = "swXmlContents/Features"
MANAGER = "Contents/CMgr"


def _attribute(data, tag, key, previous, value):
    """Change one quoted attribute of its actual element, preserving other XML bytes."""
    rows = list(re.finditer(rb"<" + tag.encode() + rb"(?=[\s/>])[^>]*>", data))
    require(len(rows) == 1, "Ambiguous native title index element")
    row = rows[0]
    old = (" " + key + "=" + quoteattr(previous)).encode()
    new = (" " + key + "=" + quoteattr(value)).encode()
    require(row.group().count(old) == 1, "Unexpected native filename attribute encoding")
    return data[:row.start()] + row.group().replace(old, new) + data[row.end():]


def _identity(streams, legacy):
    root = fromstring(streams[INDEX])
    def one(path):
        rows = root.findall(path)
        require(len(rows) == 1, "Ambiguous native part document identity")
        return rows[0]
    part = one("./{*}swHeader/{*}swFile")
    model = one("./{*}swModelList/{*}swModel")
    cfg = one("./{*}swConfigurationList/{*}swConfiguration")
    ext = one("./{*}swExtFeatureList")
    stamp = streams["ModelStamps"]
    require(len(stamp) >= 8 and root.get("swVersion") == ("9000" if legacy else "17000")
            and (part.get("id"), model.get("id"), cfg.get("id")) == ("3","2","1")
            and model.get("swFileRef") == "3" and cfg.get("swModelRef") == "2"
            and part.get("swDocType") == "PART" and part.get("swCreationTime") == str(unpack_from("<I",stamp)[0])
            and model.get("swLastModifiedStamp") == str(unpack_from("<I",stamp,4)[0])
            and cfg.get("swName") == model.get("swConfigurationName") == "Default"
            and cfg.get("swID") == model.get("swConfigurationId") == "0"
            and ext.get("swObjCount") == "0" and not len(ext), "Unknown native model identity or references")
    source_path = part.attrib["swPath"]
    source = PureWindowsPath(source_path)
    previous = cfg.attrib["swReference"]
    model_name = model.attrib["swName"]
    require(source.suffix.casefold() == ".sldprt" and source.stem and previous
            and model_name in (source_path, source.stem), "The stepped part's saved names disagree")
    return source_path, model_name, previous


def _handle(data, previous, source):
    """Advance the previous-generation handle only when its source basename changed."""
    at = _declaration(data,b"moCStringHandle_c")
    path, middle = _string(data,at)
    alias = data[middle:middle+2]
    name, end = _string(data,middle+2)
    require(0x8000 <= int.from_bytes(alias,"little") < 0xffff and name == previous
            and PureWindowsPath(path).stem == name and PureWindowsPath(path).suffix.casefold() == ".sldprt",
            "Unexpected stepped-part document handle")
    if previous == source.stem:
        return data
    # Store the previous native document's portable filename. Absolute paths are
    # machine-specific and would otherwise make identical offline saves differ.
    return data[:at] + _wide(source.name) + alias + _wide(source.stem) + data[end:]


def _config(data, previous, source, legacy, *, body_record=(102, 2)):
    classes = read_classes(data)
    require(classes[0] == (0,"moPart_c") and classes[1] == ((18,"moHeader_c") if legacy else (26,"moNodeName_c")),
            "Unrecognized stepped configuration title framing")
    nodes = [at for at,name in classes if name == "moAtom_c"]
    require(len(nodes) == 1, "Ambiguous stepped configuration body boundary")
    boundary = nodes[0]-18
    require(data[boundary+4:nodes[0]] == bytes(6) + pack("<II", *body_record)
            and unpack_from("<I",data,boundary)[0] == len(data)-boundary-4
            and unpack_from("<I",data,14)[0] == boundary-18, "Invalid stepped configuration section size")
    updated = _handle(data,previous,source) if legacy else data
    at = _declaration(updated,b"moNodeName_c")
    name,end = _string(updated,at)
    require(name == previous and end < boundary+len(updated)-len(data), "The native configuration name disagrees")
    if previous == source.stem:
        return data
    updated = updated[:at] + _wide(source.stem) + updated[end:]
    new_boundary = boundary + len(updated) - len(data)
    require(updated[new_boundary:] == data[boundary:], "Renaming changed the stepped body roster")
    return updated[:14] + pack("<I",new_boundary-18) + updated[18:]


def _appearance(data, current, target, *, offset=64):
    """A measured two-entry suObList immediately precedes the generated appearance."""
    classes = read_classes(data)
    require([name for _,name in classes[-2:]] == ["suObList","moCustomPropertyList"],
            "Unknown generated appearance or additional configuration properties")
    at = classes[-2][0]+offset
    require(data[at-20:at] == bytes(8)+pack("<III",1,0,1), "Unknown generated appearance reference")
    value,end = _string(data,at)
    require(value == current+"@User Generated" and end == classes[-1][0],
            "The appearance is not an automatic title for this model")
    return data[:at] + _wide(target+"@User Generated") + data[end:]


def localize_title(streams, leaf, *, edited=False):
    """Return changed expanded streams. Previous model identities lag Save As by one generation."""
    from .native_stepped_pad_properties import rewrite_properties

    target = PureWindowsPath(leaf)
    require(target.name == leaf and target.suffix.casefold() == ".sldprt" and 0 < len(target.stem) <= 90
            and all(ord(c) >= 32 and c not in '<>:"/\\|?*' for c in target.stem),
            "Choose a valid SOLIDWORKS part filename")
    legacy = HEADER not in streams
    path, model_name, previous = _identity(streams,legacy)
    source = PureWindowsPath(path)
    same_leaf = source.name == leaf
    if same_leaf and (not edited or previous == source.stem):
        return {}
    changed = {}
    # The genuine 2016 file has a self handle in Config-0 and no separate
    # model-header stream. Both 2024 header copies bind the same source.
    members = [MANAGER, "Header2"]
    if not legacy:
        require(streams[HEADER] == streams["Header2"] and b"<component Name=" not in streams[PMI],
                "Unexpected header or externally qualified PMI on the stepped part")
        members += [HEADER,HISTORY]
    for key in members:
        changed[key] = _handle(streams[key], previous, source)
    changed[CONFIG] = _config(streams[CONFIG],previous,source,legacy)
    if not legacy:
        changed[MANAGER] = _appearance(changed[MANAGER],source.stem,target.stem)
    words = streams[KEYWORDS]
    require(words.startswith(b'\x86<?xml ') and fromstring(words[1:]).get("Name") == previous,
            "The keyword index refers to another model")
    changed[KEYWORDS] = _attribute(words,"Keywords","Name",previous,source.stem)
    index = _attribute(streams[INDEX],"swFile","swPath",path,leaf)
    # Native in-place Save3 stores the full filename in both index rows.
    # A Save As to a different name stores only the stem in swModel.
    index = _attribute(index,"swModel","swName",model_name,leaf if same_leaf else target.stem)
    changed[INDEX] = _attribute(index,"swConfiguration","swReference",previous,source.stem)
    changed[FILE_INFO] = rewrite_properties(streams[FILE_INFO],old_current=source.stem,
                                           previous_stem=previous,target_stem=target.stem,legacy=legacy)
    return {key:data for key,data in changed.items() if data != streams[key]}
