# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native SOLIDWORKS assembly (.sldasm) reading and editing, without SOLIDWORKS.

Pure Python below fcbridge: container (archive), records (serialized
fields), components (tree, placements, fixed), bcinfo (mate roster),
mateslist (mate values, limits, entity geometry), reader (asm-tree result),
writer (edits). fcbridge connects them to FreeCAD.
"""
