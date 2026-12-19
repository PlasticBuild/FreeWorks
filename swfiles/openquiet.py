"""openquiet r1: FreeWorks' per-recompute work held back while a SOLIDWORKS assembly opens (post-release).

Opening a .sldasm rebuilds every part's feature tree, and the rebuild recomputes the document hundreds of times
while it tries variants (plunger: ~600 recomputes, food_processor: ~550). After each recompute several FreeWorks
observers look over the whole document: the facet-edge look of mesh bodies (optionsextras6.apply_facet_fins reads
every object's shape: 24 s of food_processor's 300 s open), the open-edge look and the document style. These
only set how things look; their results for the throwaway trial states are overwritten by the next recompute.
The Solid Bodies / Surface Bodies folders are NOT held: they add and remove rows (objects), and holding them
changed which rows a part ends with (plunger, check Q1).

While an assembly opens, those calls are noted instead of run (one per function and document), and each runs
once when the open ends, on the finished documents. Documents that were already open get the same: their call
is only later. Nothing else changes: a function called outside an open runs as before.

Switch: Mod/FreeWorks/SolidWorksFiles QuietObserversDuringOpen (default on). Off = every call runs at once,
exactly as before.
"""

import contextlib
import importlib

import FreeCAD as App

# (module, function, how the function names its document: "doc" = first argument is the document,
# "name" = first argument is the document's name)
HELD = (
    ("swstyle.optionsextras6", "apply_facet_fins", "doc"),
    ("swstyle.optionsextras2", "_safe_open_edges", "doc"),
    ("swstyle.docstyle", "apply_all", "doc"),
)
# Not held: persistrefs (reference learning and edge births, which the lost-reference recovery reads per
# feature) and rebuildretry (fillet pick memory, failed-feature retry). They cost 3-6 s of a 200-300 s open,
# but holding them would need a review by the redirect owners.

_state = {"depth": 0, "installed": False, "held": {}, "orig": {}, "stats": {"held": 0, "replayed": 0}}
STATS = _state["stats"]


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "QuietObserversDuringOpen", True)
    except Exception:
        return False


def _doc_name(kind, args, kwargs):
    first = args[0] if args else (kwargs.get("doc") or kwargs.get("d") or kwargs.get("name"))
    if kind == "name":
        return first if isinstance(first, str) else None
    try:
        return first.Name
    except Exception:
        return None


def _wrap(key, original, kind):
    def held(*args, **kwargs):
        if _state["depth"] > 0:
            name = _doc_name(kind, args, kwargs)
            if name is not None and not kwargs and len(args) == 1:
                _state["held"].setdefault((key, name), True)
                STATS["held"] += 1
                return None
        return original(*args, **kwargs)
    held.__wrapped__ = original
    held.__name__ = getattr(original, "__name__", "held")
    held.__doc__ = getattr(original, "__doc__", None)
    held._fw_openquiet = True
    return held


def _install():
    if _state["installed"]:
        return
    _state["installed"] = True
    for mod, func, kind in HELD:
        try:
            m = importlib.import_module(mod)
            original = getattr(m, func)
        except Exception:
            continue
        if getattr(original, "_fw_openquiet", False):
            continue
        key = (mod, func)
        _state["orig"][key] = (original, kind)
        setattr(m, func, _wrap(key, original, kind))


def _replay():
    held = list(_state["held"])
    _state["held"].clear()
    order = {(mod, func): i for i, (mod, func, _k) in enumerate(HELD)}
    held.sort(key=lambda item: (order.get(item[0], 99), item[1]))
    for key, name in held:
        original, kind = _state["orig"].get(key, (None, None))
        if original is None:
            continue
        doc = App.listDocuments().get(name)
        if doc is None:
            continue            # closed meanwhile: nothing to bring up to date
        try:
            original(name if kind == "name" else doc)
            STATS["replayed"] += 1
        except Exception as exc:
            App.Console.PrintLog("FreeCAD files: %s.%s after the open: %s\n" % (key[0], key[1], exc))


@contextlib.contextmanager
def window():
    """Holds the per-recompute calls while the block runs (nested blocks: the outermost one replays)."""
    if not enabled():
        yield
        return
    try:
        _install()
    except Exception as exc:
        App.Console.PrintLog("FreeCAD files: open without holding observers (%s)\n" % exc)
        yield
        return
    _state["depth"] += 1
    try:
        yield
    finally:
        _state["depth"] -= 1
        if _state["depth"] == 0:
            _replay()
