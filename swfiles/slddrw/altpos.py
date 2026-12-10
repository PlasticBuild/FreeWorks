# SPDX-License-Identifier: LGPL-2.1-or-later
"""Alternate Position views: where each assembly component sits in another configuration.

An assembly keeps one Contents/Config-N stream per configuration (KeyWords: <Configuration id="N" Name="...">);
each holds the component records sldasm.components.occurrences reads (rotation, translation in metres). An
Alternate Position view (drw-witness-10b W60/W61, ALT-ASM: RtPlate-1 at (60,-30,-5) mm in Default and
(120,50,30) mm in Alt) draws the same model with every component moved from its default placement to the
configuration's: delta = M_config * inverse(M_default).
"""
import re
from pathlib import Path

ENABLED = True          # reading only; drawing the copies needs the assembly beside the drawing


def config_streams(arch):
    """{configuration name: "Contents/Config-N"} from the assembly's KeyWords."""
    kw = arch.get("swXmlContents/KeyWords") or b""
    text = kw.decode("utf-8", "replace")
    out = {}
    for m in re.finditer(r'<Configuration id="(\d+)" Name="([^"]*)"', text):
        name = m.group(2)
        stream = "Contents/Config-%s" % m.group(1)
        if arch.get(stream) is not None:
            out[name] = stream
    return out


def placements(asm_path, configuration):
    """({component: 4x4 mm matrix in that configuration}, {component: 4x4 in the first configuration}) or
    (None, why)."""
    from ..sldasm import container, components
    arch = container.read(Path(asm_path))
    streams = config_streams(arch)
    if configuration not in streams:
        return None, "configuration %r not found in %s" % (configuration, Path(asm_path).name)
    first = "Contents/Config-0"
    alt = components.occurrences(arch.get(streams[configuration]))
    base = components.occurrences(arch.get(first))
    if not alt or not base:
        return None, "component placements not read in %s" % Path(asm_path).name
    return ({k: components.to_matrix_mm(o.transform16()) for k, o in alt.items()},
            {k: components.to_matrix_mm(o.transform16()) for k, o in base.items()})


def _inv(m):
    """Inverse of a rigid 4x4 (rotation + translation)."""
    r = [[m[j][i] for j in range(3)] for i in range(3)]
    t = [-sum(r[i][k] * m[k][3] for k in range(3)) for i in range(3)]
    return [r[0] + [t[0]], r[1] + [t[1]], r[2] + [t[2]], [0.0, 0.0, 0.0, 1.0]]


def _mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def deltas(asm_path, configuration):
    """{component: 4x4 that moves it from its default placement to the configuration's}, or (None, why)."""
    got, base = placements(asm_path, configuration)
    if got is None:
        return None, base
    return {k: _mul(m, _inv(base[k])) for k, m in got.items() if k in base}, None


def match_component(label, names):
    """The component a FreeCAD object stands for: its label is the component name ("RtPlate-1"), possibly
    with FreeCAD's numeric suffix ("RtPlate-1001"), or the part name of a single instance ("RtPlate")."""
    if label in names:
        return label
    base = re.sub(r"\d{3}$", "", label)
    if base in names:
        return base
    hits = [n for n in names if n.rsplit("-", 1)[0] == label]
    return hits[0] if len(hits) == 1 else None
