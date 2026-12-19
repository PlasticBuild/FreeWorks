# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks-style interface for FreeCAD (personal use)."""

# extapps/65: at release time the modules are packed into one file (modules.fwbundle), read from there for a faster cold
# start; without that file (a development setup) Python imports the folder as always
from . import bundle as _bundle
_bundle.install(__name__, __path__[0])

# shibfix-1217: QTimer.singleShot(ms, callable) through timers Qt never deletes (see safetimer.py)
try:
    from . import safetimer as _safetimer
    _safetimer.install()
except Exception as _fw_err:
    print("FreeWorks: safetimer: %r" % (_fw_err,))

# taskbox-fix-1217: our objects stay held until Qt has deleted them, also at quit (see holdguard.py)
try:
    from . import holdguard as _holdguard
    _holdguard.install()
except Exception as _fw_err:
    print("FreeWorks: holdguard: %r" % (_fw_err,))
