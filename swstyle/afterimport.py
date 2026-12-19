# SPDX-License-Identifier: LGPL-2.1-or-later
"""startfast-1218: FreeWorks' additions to FreeCAD's FEM modules (the mesher, the mesh sets, the CalculiX writer) went
on at every start, which imported those modules and numpy with them (about 0.25 s of each start). when_imported()
puts an addition on when FreeCAD (or FreeWorks) first imports the module instead; at once when it is imported already.
Mod/FreeWorks LazyFemPatches (default on); off = the additions go on at start as before."""

import sys

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("LazyFemPatches", True)
    except Exception:
        return True


_WAITING = {}       # module name -> [calls]


class _Finder:
    """Watches imports only: for a waited-for module it wraps the real loader so the calls run right after the module
    has run (the module itself is imported by Python's own finders and loader)."""
    busy = set()

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in _WAITING or fullname in self.busy:
            return None
        import importlib.util
        self.busy.add(fullname)
        try:
            spec = importlib.util.find_spec(fullname)
        except Exception:
            spec = None
        finally:
            self.busy.discard(fullname)
        if spec is None or spec.loader is None or not hasattr(spec.loader, "exec_module"):
            return None
        loader = spec.loader

        class _Loader:
            def create_module(self, spec):
                return loader.create_module(spec) if hasattr(loader, "create_module") else None

            def exec_module(self, module):
                loader.exec_module(module)
                _run(fullname)

            def __getattr__(self, attr):        # get_source, is_package ... as the real loader answers them
                return getattr(loader, attr)
        spec.loader = _Loader()
        return spec


_finder = _Finder()


def _run(name):
    for fn in _WAITING.pop(name, ()):
        try:
            fn()
        except Exception as _fw_err:
            _fw_log("afterimport:%s" % name, _fw_err)
    if not _WAITING:
        try:
            sys.meta_path.remove(_finder)
        except ValueError:
            pass


def when_imported(name, fn):
    """fn() once module name is imported: now when it already is, or when LazyFemPatches is off."""
    if name in sys.modules or not enabled():
        return fn()
    _WAITING.setdefault(name, []).append(fn)
    if _finder not in sys.meta_path:
        sys.meta_path.insert(0, _finder)
    return None


def waiting():
    return {k: len(v) for k, v in _WAITING.items()}
