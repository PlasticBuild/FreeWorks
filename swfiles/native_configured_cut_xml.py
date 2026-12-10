# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the source Features XML and update only its active model stamp."""

import re
from xml.parsers import expat


NS = "http://www.solidworks.com/sw2003/schema}"
ROOT = NS + "swSolidWorks"
FILE_PATH = ROOT, NS + "swHeader", NS + "swFile"
MODEL_PATH = ROOT, NS + "swModelList", NS + "swModel"
CONFIG_PATH = ROOT, NS + "swConfigurationList", NS + "swConfiguration"
STAMP = "swLastModifiedStamp"
START_TAG = re.compile(rb"""<(?:[^>"']|"[^"]*"|'[^']*')*>""")
ATTRIBUTE = re.compile(
    rb"""[ \t\r\n]+(?P<name>[^\s=<>/'"]+)[ \t\r\n]*=[ \t\r\n]*(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)')"""
)


def active_model(data, slot):
    parser = expat.ParserCreate(namespace_separator="}")
    stack = []
    files = {}
    models = {}
    configurations = {}
    paths = {FILE_PATH: files, MODEL_PATH: models, CONFIG_PATH: configurations}

    def start(name, attrs):
        stack.append(name)
        path = tuple(stack)
        if len(path) == 1 and (name != ROOT or attrs.get("swVersion") != "17000"):
            raise ValueError("Expected the measured SOLIDWORKS Features XML")
        table = paths.get(path)
        if table is None:
            return
        identity = attrs.get("swID" if table is configurations else "id")
        if identity is None or identity in table:
            raise ValueError("Native XML has ambiguous file, model or configuration IDs")
        table[identity] = attrs, parser.CurrentByteIndex

    def end(_name):
        stack.pop()

    def no_doctype(*_args):
        raise ValueError("Unexpected DOCTYPE in native Features XML")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = no_doctype
    try:
        parser.Parse(data, True)
    except expat.ExpatError as error:
        raise ValueError("Malformed native Features XML") from error
    active = [key for key, (row, _) in configurations.items()
              if row.get("swMostRecentConfiguration") == "YES"]
    if active != [str(slot)]:
        raise ValueError("Native Features XML has a different saved active configuration")
    config, _ = configurations[active[0]]
    model, offset = models.get(config.get("swModelRef"), ({}, None))
    file, _ = files.get(model.get("swFileRef"), ({}, None))
    if (not config.get("swName") or not model.get("swConfigurationFlags")
            or file.get("swDocType") != "PART" or model.get("swConfigurationId") != str(slot)
            or model.get("swConfigurationName") != config["swName"]
            or config.get("swConfigurationNeedsUpdate") != "NO"
            or config.get("swDefeatureConfiguration") != "NO"):
        raise ValueError("Active XML model is not the resolved measured native part configuration")
    stamp = model.get(STAMP, "")
    if not stamp.isascii() or not stamp.isdecimal():
        raise ValueError("Active native XML model is missing its measured revision stamp")
    return config["swName"], model["swConfigurationFlags"], stamp, offset


def merge_active_features(source, representative, slot):
    """Splice a native index revision stamp at the validated source model attribute."""
    name, flags, old_stamp, start = active_model(source, slot)
    target_name, target_flags, new_stamp, _ = active_model(representative, slot)
    if (name, flags) != (target_name, target_flags):
        raise ValueError("Target XML representative has a different active native model")
    tag = START_TAG.match(source, start)
    attributes = [] if tag is None else [entry for entry in ATTRIBUTE.finditer(tag[0])
                                        if entry["name"] == STAMP.encode("ascii")]
    if len(attributes) != 1:
        raise ValueError("Could not bind the original native XML revision attribute")
    attribute = attributes[0]
    group = "double" if attribute["double"] is not None else "single"
    if attribute[group] != old_stamp.encode("ascii"):
        raise ValueError("Native XML revision attribute is not a literal decimal value")
    first, end = attribute.span(group)
    return source[:start + first] + new_stamp.encode("ascii") + source[start + end:]
