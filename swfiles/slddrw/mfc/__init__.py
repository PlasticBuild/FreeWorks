# SPDX-License-Identifier: LGPL-2.1-or-later
"""MFC object archive of native drawings (.slddrw Contents/Definition and Header2).

walker: archive reader (class/object map, every reference site). grammar: class layouts measured on
SOLIDWORKS 2024 drawings. renumber/insert: splice new objects into a walked stream and shift every
reference after the insertion point, the way SOLIDWORKS itself numbers a saved archive.
"""

from . import grammar_more  # noqa: E402,F401  (more class layouts and the dimension readers, registered into grammar.G)
