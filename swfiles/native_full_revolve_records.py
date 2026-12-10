# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qualify and update the measured native full-to-partial revolve metadata."""

from struct import error as StructError
from xml.etree.ElementTree import ParseError

from .native_full_revolve_history import HISTORY, inspect_full_history, require, transition_history, transition_parameter_streams
from .native_partial_revolve_bounds import (
    DISPLAY, HEADER, LW, _retarget_bounds, _rounded_bounds, bounds, graphics_omitted,
)
from .native_revolve_header_journal import fit_header_journal as _fit_header_journal
from .sldtree.keywords import _parse_xml


PART_INDEX = "swXmlContents/Features"
PARTITION = "Contents/Config-0-Partition"
NS = "{http://www.solidworks.com/sw2003/schema}"


def _qualify_index(streams, opening):
    require("_MO_VERSION_17000/Biography" in streams and PARTITION in streams
            and {key for key in streams if key.endswith("ResolvedFeatures")} == {HISTORY},
            "Expected one native 17000 part history and partition")
    index = _parse_xml(streams[PART_INDEX])
    configurations = index.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    models = index.findall(f"{NS}swModelList/{NS}swModel")
    files = index.findall(f"{NS}swHeader/{NS}swFile")
    require(index.tag == NS + "swSolidWorks" and index.get("swVersion") == "17000"
            and len(configurations) == len(models) == len(files) == 1
            and not index.findall(f"{NS}swExtFeatureList/*"),
            "Expected one resolved native part model and configuration")
    configuration, model, document = configurations[0], models[0], files[0]
    expected = {"swID": "0", "swName": "Default", "swMostRecentConfiguration": "YES",
                "swConfigurationNeedsUpdate": "NO", "swDefeatureConfiguration": "NO"}
    require(all(configuration.get(key) == value for key, value in expected.items())
            and configuration.get("swModelRef") == model.attrib["id"]
            and model.get("swFileRef") == document.attrib["id"]
            and model.get("swConfigurationId") == "0" and model.get("swConfigurationName") == "Default"
            and model.get("swName") == opening.owner_path
            and document.get("swDocType") == "PART" and document.get("swPath") == opening.owner_path
            and configuration.get("swReference") == opening.owner_title,
            "The loaded native part index and revolve owner disagree")


def _transition_bounds(streams, target_degrees):
    view = streams[LW]
    _fit_header_journal(streams[HEADER], view[:4])
    if not graphics_omitted(streams):
        display = streams[DISPLAY]
        tight = view[4:84]
        require(display.startswith(b"\x01\x00\x00\x00" * 2) and display[8:88] == display[-903:-823] == tight,
                "The full-turn display record and viewport bounds disagree")
    opening = _rounded_bounds(360)
    return _retarget_bounds(streams, opening, opening if target_degrees == 360 else bounds(target_degrees))


def _metadata(streams, target_degrees):
    try:
        raw = streams[HISTORY]
        opening = inspect_full_history(raw)
        _qualify_index(streams, opening)
        parameters = transition_parameter_streams(streams, opening.sweep, target_degrees)
        bounded = _transition_bounds(streams, target_degrees)
        if target_degrees == 360:
            require(not parameters and all(streams[key] == value for key, value in bounded.items()),
                    "Full-turn metadata qualification changed the source")
            return opening.sweep, {}
        history = transition_history(raw, parameters[HISTORY], opening, target_degrees)
        return opening.sweep, {**parameters, **bounded, HISTORY: history}
    except (KeyError, IndexError, ParseError, StructError) as error:
        raise ValueError("Incomplete or malformed full-turn native revolve metadata") from error


def qualify_full_metadata(streams):
    """Return Sweep(end_spec, feature_id, feature_name, radians) for a supported full turn.

    Qualification uses expanded streams and checks the shape-specific history, annotations,
    document owner and saved bounds. Kernel partition qualification is a separate step.
    """
    sweep, _ = _metadata(streams, 360)
    return sweep


def transition_metadata(streams, target_degrees):
    """Return seven expanded metadata streams for a target strictly between 180° and 270°."""
    require(180 < target_degrees < 270, "Choose a partial sweep between 180 and 270 degrees")
    _, replacements = _metadata(streams, target_degrees)
    return replacements
