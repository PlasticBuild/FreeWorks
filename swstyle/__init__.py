# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks-style interface for FreeCAD (personal use)."""

# extapps/65: at release time the modules are packed into one file (modules.fwbundle), read from there for a faster cold
# start; without that file (a development setup) Python imports the folder as always
from . import bundle as _bundle
_bundle.install(__name__, __path__[0])

# names FreeCAD 27.2 takes away: put back where they are gone, before anything of ours uses them (see fcnames.py)
try:
    from . import fcnames as _fcnames
    _fcnames.install()
except Exception as _fw_err:
    print("FreeWorks: fcnames: %r" % (_fw_err,))

# shibfix-1217: QTimer.singleShot(ms, callable) through timers Qt never deletes (see safetimer.py)
try:
    from . import safetimer as _safetimer
    _safetimer.install()
except Exception as _fw_err:
    print("FreeWorks: safetimer: %r" % (_fw_err,))

# forcedexit-1218: metaObject()/style() results are not kept on the widget, so a forced exit can't crash (see exitsafe.py)
try:
    from . import exitsafe as _exitsafe
    _exitsafe.install()
except Exception as _fw_err:
    print("FreeWorks: exitsafe: %r" % (_fw_err,))

# deadpanels-1218: FreeCAD 26.3 never deletes a closed document's task panel; free it (see deadpanels.py)
try:
    from . import deadpanels as _deadpanels
    _deadpanels.install()
except Exception as _fw_err:
    print("FreeWorks: deadpanels: %r" % (_fw_err,))

# taskbox-fix-1217: our objects stay held until Qt has deleted them, also at quit (see holdguard.py)
try:
    from . import holdguard as _holdguard
    _holdguard.install()
except Exception as _fw_err:
    print("FreeWorks: holdguard: %r" % (_fw_err,))

# an object brought back by Undo keeps following its equations (see exprlinks.py)
try:
    from . import exprlinks as _exprlinks
    _exprlinks.install()
except Exception as _fw_err:
    print("FreeWorks: exprlinks: %r" % (_fw_err,))

# a part closed after Cancel in a drawing of it does not crash FreeCAD (see closelinks.py)
try:
    from . import closelinks as _closelinks
    _closelinks.install()
except Exception as _fw_err:
    print("FreeWorks: closelinks: %r" % (_fw_err,))
