"""partcache r1: rebuilt SOLIDWORKS parts kept between assembly opens (post-release, switch PartRebuildCache).

Opening a .sldasm rebuilds every part's feature tree (rebuild_api), which takes most of the open time. The first
open stores each rebuilt part (its Body with all features, still editable) in a FreeCAD file under the user cache
folder; the next open of any assembly that uses the same part file merges that file instead of rebuilding, then
gives the document what the part open gave it besides its objects (the source marks in Meta, fresh feature
dates, the part's material).

The key is the SHA-256 of the part file's bytes plus the configuration, the FreeCAD version, a fingerprint of
FreeWorks' own file-reading code (every .py under swfiles), whether SOLIDWORKS itself was used and the settings
the rebuild reads. A path or a file time is never part of the key, so a changed part (even saved under the same
name and time) is rebuilt. Not stored: a part open that links to other documents, or that wrote other records
into the document's Meta.

r1b: only a rebuild that any fresh open gives is stored at once: finished as a feature tree, no object in error,
no time limit reached, under 10 s (every time limit in the rebuild is 10 s or more). Anything else (fell back to
an imported body, an object in error, a budget or search time limit reached, or slow) is stored only after a
second fresh open of the same file gives the same result (objects, volumes, faces, placements); two different
results mark the file unsteady and it is never stored. PartRebuildCacheBudgetCut off: results that reached a time
limit are never stored, even confirmed.

Switches under Mod/FreeWorks/SolidWorksFiles: PartRebuildCache (default on), PartRebuildCacheMB (default 500;
least recently used entries are dropped past it), PartRebuildCacheBudgetCut (default on). Env FW_PART_CACHE=0/1
overrides the first; FW_PART_CACHE_TRACE=<file> writes a trace."""

import contextlib
import hashlib
import json
import os
import time

import FreeCAD as App

FORMAT = 8
_CODE = [None]
STATS = {"hits": 0, "stores": 0, "skips": 0, "pending": 0}


def _trace(text):
    out = os.environ.get("FW_PART_CACHE_TRACE")
    if out:
        with open(out, "a") as f:
            f.write("partcache %d %s: %s\n" % (id(STATS), time.strftime("%H:%M:%S"), text))


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles")


def drawings_enabled():
    """drawpcache r1: a drawing's SLDPRT models go through the cache too (needs PartRebuildCache on as well).
    Off: Mod/FreeWorks/SolidWorksFiles PartRebuildCacheDrawings = false, or env FW_PART_CACHE_DRAWINGS=0."""
    env = os.environ.get("FW_PART_CACHE_DRAWINGS")
    if env in ("0", "1"):
        return env == "1" and enabled()
    try:
        return _params().GetBool("PartRebuildCacheDrawings", True) and enabled()
    except Exception:
        return False


def enabled():
    env = os.environ.get("FW_PART_CACHE")
    if env in ("0", "1"):
        return env == "1"
    try:
        return _params().GetBool("PartRebuildCache", True)
    except Exception:
        return False


def folder():
    try:
        base = App.getUserCachePath()
    except Exception:
        base = os.path.join(App.getUserAppDataDir(), "cache")
    return os.path.join(base, "FreeWorks-parts")


def _code_print():
    """One fingerprint of FreeWorks' reading and rebuild code, made once per session. r1c (review F2): swstyle
    too, not only swfiles: the rebuild imports swstyle modules (configs, configmanager, equations, multibody,
    material, asmcore...). About 1,050 files, read once (0.5 s in the cloud)."""
    if _CODE[0] is None:
        here = os.path.dirname(os.path.abspath(__file__))
        top = os.path.dirname(here)
        h = hashlib.sha256()
        for sub in ("swfiles", "swstyle"):
            base = os.path.join(top, sub)
            for root, dirs, files in os.walk(base):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                for name in sorted(files):
                    if name.endswith(".py"):
                        p = os.path.join(root, name)
                        h.update(os.path.relpath(p, top).replace("\\", "/").encode())
                        with open(p, "rb") as f:
                            h.update(hashlib.sha256(f.read()).digest())
        _CODE[0] = h.hexdigest()
    return _CODE[0]


def _settings():
    """The settings and limits the part rebuild reads."""
    p = _params()
    out = {}
    for name in ("ReadFeatureTree", "FuzzyCommonOcct8", "AutoFuzzyPartDesign"):
        try:
            out[name] = p.GetBool(name, True)
        except Exception:
            out[name] = None
    # r1b: every FW_* variable the rebuild reads (budgets, search limits, fuzzy options), not a picked few
    for env in sorted(os.environ):
        if env.startswith("FW_") and env not in NOT_REBUILD_ENV:
            out[env] = os.environ.get(env)
    # r1c (review): every stored setting the reading code can read. The whole SolidWorksFiles group (and its
    # sub-groups), plus any name the swfiles code reads with Get*("Name") from Mod/FreeWorks or the Document
    # preferences. A switch added later is covered without a change here.
    names = _read_names()
    for group, take_all in ((PARAMS_FILES, True), (PARAMS_TOP, False), (PARAMS_DOC, False)):
        out["param " + group.rsplit("/", 1)[-1]] = _group_values(group, None if take_all else names)
    return out


PARAMS_FILES = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles"
PARAMS_TOP = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
PARAMS_DOC = "User parameter:BaseApp/Preferences/Document"
_NAMES = [None]


def _read_names():
    """Every setting name the swfiles code reads (Get*("Name"...)), found once per session."""
    if _NAMES[0] is None:
        import re
        pattern = re.compile(r"Get(?:Bool|Int|Float|String|Unsigned)\(\s*[\"']([A-Za-z0-9_]+)[\"']")
        here = os.path.dirname(os.path.abspath(__file__))
        found = set()
        for root, dirs, files in os.walk(here):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if name.endswith(".py"):
                    try:
                        with open(os.path.join(root, name), encoding="utf-8", errors="replace") as f:
                            found.update(pattern.findall(f.read()))
                    except OSError:
                        pass
        _NAMES[0] = found
    return _NAMES[0]


def _group_values(path, names=None, depth=0):
    """The values set in a parameter group: all of them, or only the given names. Cache switches left out."""
    out = {}
    try:
        grp = App.ParamGet(path)
        for kind, name, value in grp.GetContents() or []:
            if name.startswith("PartRebuildCache"):
                continue
            if names is None or name in names:
                out["%s %s" % (kind, name)] = value if isinstance(value, (bool, int, float, str)) else repr(value)
        if names is None and depth < 3:
            for sub in grp.GetGroups():
                out["group " + sub] = _group_values(path + "/" + sub, None, depth + 1)
    except Exception as exc:
        out["error"] = repr(exc)
    return out


NOT_REBUILD_ENV = ("FW_PART_CACHE", "FW_PART_CACHE_TRACE", "FW_TREE_TRACE", "FW_TEARDOWN_LOG")


def key(path, configuration, read_tree_api, context=None):
    """context: None for the assembly path (keys as r1c); "drawing" for a drawing's model (drawpcache r1:
    open_part runs without assembly_context there, which can rebuild differently, so it never shares an entry)."""
    with open(path, "rb") as f:
        content = hashlib.sha256(f.read()).hexdigest()
    try:
        from . import swapp
        sw = bool(swapp.use_solidworks())
    except Exception:
        sw = None
    parts = {"format": FORMAT, "content": content, "configuration": repr(configuration),
             "read_tree_api": bool(read_tree_api), "solidworks": sw,
             "freecad": list(App.Version()[:4]), "code": _code_print(), "settings": _settings()}
    if context is not None:
        parts["context"] = context
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest(), parts


@contextlib.contextmanager
def watch_budget():
    """Records whether any part rebuild in this block ran into its time budget or the shared deadline
    ("over"), or wrote a note saying a search was stopped or time-limited ("timed")."""
    seen = {"over": False, "timed": False}
    patched = []
    try:
        from . import rebuild_api
        cls = rebuild_api.ApiRebuilder
        original = cls.over_budget

        def over_budget(self, _orig=original):
            got = _orig(self)
            if got:
                seen["over"] = True
            return got
        cls.over_budget = over_budget
        patched.append((cls, "over_budget", original))
        note_original = cls.note

        def note(self, feature, status, _orig=note_original, **kw):
            text = str(status).lower()
            if kw.get("stopped") or "time" in text or "stopped" in text or "budget" in text:
                seen["timed"] = True
            return _orig(self, feature, status, **kw)
        cls.note = note
        patched.append((cls, "note", note_original))
    except Exception:
        seen["over"] = None         # cannot tell: never store
    try:
        yield seen
    finally:
        for cls, name, original in reversed(patched):
            setattr(cls, name, original)


MARK_KEYS = ("FreeWorksSource", "FreeWorksSourceKind", "FreeWorksTree")


@contextlib.contextmanager
def watch_side_effects(doc):
    """What a part open writes outside its own objects: document Meta keys, and the material it gives the
    document (sldmaterial.apply_from_file, the last step of part.open_part)."""
    seen = {"meta": None, "material": None, "material_objects": set()}
    meta_before = dict(doc.Meta)
    patched = None
    try:
        from . import sldmaterial
        original = sldmaterial.apply_from_file

        def apply_from_file(d, path, configuration_name=None, archives=None, _orig=original):
            names = set(o.Name for o in d.Objects) if d is doc else set()
            try:
                return _orig(d, path, configuration_name, archives)
            finally:
                if d is doc:
                    seen["material"] = [configuration_name]
                    seen["material_objects"] |= set(o.Name for o in d.Objects) - names
        sldmaterial.apply_from_file = apply_from_file
        patched = (sldmaterial, original)
    except Exception:
        seen["material"] = None
    try:
        yield seen
    finally:
        if patched:
            patched[0].apply_from_file = patched[1]
        after = dict(doc.Meta)
        seen["meta"] = {key: value for key, value in after.items() if meta_before.get(key) != value}
        seen["meta"].update({key: None for key in meta_before if key not in after})


DATE_PREFIX = "FwFeat:"


NAME_LISTS = ("FwTreeHelpers",)     # Meta values that list this part's object names (rebuild_api.mark_tree_helpers)


def _dated(key, new, value=None):
    if key.startswith(DATE_PREFIX):
        return any(key == DATE_PREFIX + o.Name for o in new)
    if key in NAME_LISTS:
        return True         # names of this part's objects; any other (a trial the rebuild removed) is dropped
    return False


def replay(doc, path, k, objs=()):
    """On a hit: the Meta keys, feature dates and the material the part open gave the document."""
    try:
        with open(_entry(k)[:-6] + ".json") as f:
            meta = json.load(f)
    except Exception:
        meta = {}
    marks = dict(meta.get("doc_meta") or {})
    for key, indices in (meta.get("name_lists") or {}).items():
        marks[key] = None if indices is None else ",".join(objs[i].Name for i in indices if i < len(objs))
    if marks:
        current = dict(doc.Meta)
        for key, value in marks.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        doc.Meta = current
    if meta.get("dated"):
        try:
            from swstyle import featuredates
            for i in meta["dated"]:
                if i < len(objs):
                    featuredates.created(objs[i])
        except Exception as exc:
            App.Console.PrintLog("FreeCAD files: feature dates not given from the cache (%s)\n" % exc)
    if meta.get("material") is not None:
        try:
            from . import sldmaterial
            sldmaterial.apply_from_file(doc, path, meta["material"][0], None)
        except Exception as exc:
            App.Console.PrintLog("FreeCAD files: material not given from the cache (%s)\n" % exc)


def _material_row(o):
    return getattr(getattr(o, "Proxy", None), "Type", None) == "SWStyle::Material"


def keep_budget_cut():
    try:
        return _params().GetBool("PartRebuildCacheBudgetCut", True)
    except Exception:
        return True


def _entry(k):
    return os.path.join(folder(), k[:2], k + ".FCStd")


def load(doc, k):
    """Merges a stored part into doc. Returns (new objects, how) or None."""
    path = _entry(k)
    meta_path = path[:-6] + ".json"
    if not (os.path.isfile(path) and os.path.isfile(meta_path)):
        return None
    try:
        with open(meta_path) as f:
            meta = json.load(f)
        if meta.get("key") != k:
            return None
        before = set(o.Name for o in doc.Objects)
        doc.mergeProject(path)
        added = [o for o in doc.Objects if o.Name not in before]
        new = _ours(added, meta.get("types") or [])
        if len(new) != meta.get("count"):
            _trace("incomplete %s merged %d want %d: %s" % (k[:12], len(new), meta.get("count"), [(o.Name, o.TypeId) for o in new]))
            for o in reversed(new):         # incomplete: undo the merge, rebuild instead
                try:
                    doc.removeObject(o.Name)
                except Exception:
                    pass
            App.Console.PrintLog("FreeCAD files: part cache entry %s incomplete; rebuilding\n" % k[:12])
            return None
        _relabel(new, meta.get("labels") or [])
        now = time.time()
        for p in (path, meta_path):
            try:
                os.utime(p, (now, now))
            except OSError:
                pass
        STATS["hits"] += 1
        _trace("hit %s %d objects" % (k[:12], len(new)))
        return new, meta.get("how", "tree")
    except Exception as exc:
        App.Console.PrintLog("FreeCAD files: part cache entry %s not used (%s)\n" % (k[:12], exc))
        return None


def _ours(added, types):
    """The merged objects, in file order. Anything else FreeWorks made in the document meanwhile (a Material
    row) is left out and left alone."""
    out, i = [], 0
    for o in added:
        if i < len(types) and o.TypeId == types[i]:
            out.append(o)
            i += 1
    return out


def _relabel(objs, labels):
    """Gives merged objects the labels the rebuild made. The rebuild can leave repeated labels (one BaseFeature
    per body); setting a label from Python renames a repeat unless the document allows them, so that setting
    is allowed only while relabelling."""
    pending = [(o, label) for o, label in zip(objs, labels) if o.Label != label]
    if not pending:
        return
    grp = App.ParamGet("User parameter:BaseApp/Preferences/Document")
    existed = "DuplicateLabels" in grp.GetBools()
    had = grp.GetBool("DuplicateLabels", False)
    try:
        grp.SetBool("DuplicateLabels", True)
        for o, label in pending:
            try:
                o.Label = label
            except Exception:
                pass
    finally:
        if existed:
            grp.SetBool("DuplicateLabels", had)
        else:
            grp.RemBool("DuplicateLabels")


def _cacheable(new):
    for o in new:
        for prop in o.PropertiesList:
            try:
                kind = o.getTypeIdOfProperty(prop)
            except Exception:
                continue
            if kind.startswith("App::PropertyXLink"):
                try:
                    value = getattr(o, prop)
                except Exception:
                    continue
                if value:
                    return False
    return True


# r1b: a rebuild that finished as "tree", with no object in error, no time limit reached and under this many
# seconds, is what any fresh open gives (every time limit in the rebuild is 10 s or more), so it is stored at once.
SURE_SECONDS = 10.0


def _broken(new):
    for o in new:
        try:
            if not o.isValid() or "Invalid" in (o.State or []) or "Error" in str(o.State or []):
                return True
        except Exception:
            return True
    return False


VIEW_HELPER_TYPES = ("SWStyle::SolidBodies", "SWStyle::SolidBody")


def _view_helper(o):
    """Objects FreeWorks' view timers make for the whole document, not the part: the Solid Bodies(N) folder and
    its rows (multibody.sync, run after a recompute when the event loop gets to it) and a sketch's centerlines
    companion (a 600 ms timer while the sketch is shown). Whether they exist when the part open ends depends
    on timing, so they are neither compared nor stored; after a cache hit the same timers make them."""
    try:
        if getattr(o, "SWType", "") == "SWSketchCenterlines":
            return True
        return getattr(getattr(o, "Proxy", None), "Type", None) in VIEW_HELPER_TYPES
    except Exception:
        return False


def signature(new, how, rows_out=None):
    """What a fresh open gave: kind of open, then each object's type, volume, face count and placement."""
    rows = []
    for o in new:
        if _view_helper(o):
            continue
        r = [o.TypeId]
        try:
            sh = o.Shape
            r += [round(abs(sh.Volume), 3), len(sh.Faces)]
        except Exception:
            pass
        try:
            p = o.Placement
            q = [round(x, 5) + 0.0 for x in p.Rotation.Q]
            if next((x for x in q if x != 0.0), 1.0) < 0:
                q = [-x + 0.0 for x in q]
            r += [[round(x, 4) + 0.0 for x in p.Base], q]
        except Exception:
            pass
        rows.append(json.dumps(r))
    if rows_out is not None:
        rows_out.extend(sorted(rows))
        rows_out.append(json.dumps([o.Label + " = " + o.TypeId for o in new if not _view_helper(o)]))
    return hashlib.sha256(json.dumps([how, len(rows), sorted(rows)]).encode()).hexdigest()


def _pending(k):
    return os.path.join(folder(), "pending", k + ".json")


def _confirmed(k, sig, reason, rows=None):
    """A rebuild that may not be what every fresh open gives (fell back to an imported body, an object in error,
    a time limit reached, or slow enough that one could have been) is stored only when a second fresh open of
    the same file gives the same result. Two different results mark the key unsteady: never stored."""
    path = _pending(k)
    try:
        with open(path) as f:
            seen = json.load(f)
    except Exception:
        seen = None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if seen and seen.get("key") == k:
        if seen.get("unsteady"):
            return False, "unsteady"
        if seen.get("sig") == sig:
            try:
                os.remove(path)
            except OSError:
                pass
            return True, "confirmed"
        record = {"key": k, "unsteady": True, "made": time.time(), "reason": reason}
        if rows is not None and seen.get("rows") is not None:
            old = set(seen["rows"]); new_ = set(rows)
            _trace("UNSTEADY %s %s\n  only first: %s\n  only second: %s" % (k[:12], reason, sorted(old - new_)[:40], sorted(new_ - old)[:40]))
        why = "unsteady (two fresh opens differ)"
    else:
        record = {"key": k, "sig": sig, "made": time.time(), "reason": reason}
        if rows is not None:
            record["rows"] = rows
        why = "waiting for a second open (%s)" % reason
    with open(path + ".tmp", "w") as f:
        json.dump(record, f)
    os.replace(path + ".tmp", path)
    return False, why


def store(new, k, parts, how, budget, effects=None, seconds=None):
    """Saves the rebuilt objects (and what they depend on) as one cache entry. Only a rebuild that any fresh
    open would give is stored at once; anything else (imported body, object in error, time limit reached,
    slow) waits for a second fresh open with the same result (r1b, see _confirmed). A part open that wrote
    document Meta beyond the source marks is not stored (those records name this document's objects)."""
    effects = effects or {}
    doc_meta = effects.get("meta")
    cut = budget.get("over")
    timed = budget.get("timed")
    why = None
    proof = "clean"
    if cut is None or timed is None:
        why = "budget"
    elif (cut or timed) and not keep_budget_cut():
        why = "budget"
    elif not new or how not in ("tree", "imported") or not _cacheable(new):
        why = "objects"
    elif doc_meta is None or any(key not in MARK_KEYS and not _dated(key, new, value) for key, value in doc_meta.items()):
        why = "meta %s" % sorted(key for key, value in (doc_meta or {}).items()
                                 if key not in MARK_KEYS and not _dated(key, new, value))
    if not why:
        reasons = [r for r, on in (("imported body", how != "tree"), ("object in error", _broken(new)),
                                   ("time budget", cut), ("search time-limited", timed),
                                   ("slow", seconds is None or seconds >= SURE_SECONDS)) if on]
        if reasons:
            rows = [] if os.environ.get("FW_PART_CACHE_TRACE") else None
            ok, note = _confirmed(k, signature(new, how, rows), ", ".join(reasons), rows)
            if ok:
                proof = "confirmed (%s)" % ", ".join(reasons)
            else:
                why = note
                STATS["pending"] += 1
    if why:
        STATS["skips"] += 1
        _trace("skip %s %s" % (k[:12], why))
        return False
    skip_names = set(effects.get("material_objects") or ())
    new = [o for o in new if o.Name not in skip_names and not _material_row(o) and not _view_helper(o)]
    path = _entry(k)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_doc = None
    tmp_path = "%s.tmp%d.FCStd" % (path[:-6], os.getpid())     # saveAs adds .FCStd to any other name
    try:
        tmp_doc = App.newDocument("FwPartCache", "FwPartCache", True, True)
        copies = tmp_doc.copyObject(new, True)
        if not isinstance(copies, (list, tuple)):
            copies = [copies]
        labels = {}
        origin = {}
        if len(copies) == len(new):
            labels = {c.Name: o.Label for o, c in zip(new, copies)}
            origin = {c.Name: o.Name for o, c in zip(new, copies)}
        count = len(tmp_doc.Objects)
        # the labels as the rebuild made them (merging renames repeated ones), in file order
        order = [labels.get(o.Name, o.Label) for o in tmp_doc.Objects]
        types = [o.TypeId for o in tmp_doc.Objects]
        # feature dates (featuredates, FwFeat:<Name> in the document's Meta) are given afresh on a hit
        dated = [i for i, o in enumerate(tmp_doc.Objects)
                 if DATE_PREFIX + origin.get(o.Name, "\0") in (doc_meta or {})]
        index = {origin.get(o.Name): i for i, o in enumerate(tmp_doc.Objects)}
        name_lists = {key: (None if value is None else [index[n] for n in str(value).split(",") if n in index])
                      for key, value in (doc_meta or {}).items() if key in NAME_LISTS}
        doc_meta = {key: value for key, value in (doc_meta or {}).items() if key in MARK_KEYS}
        if count != len(new):
            _trace("copy count %d != %d" % (count, len(new)))
            STATS["skips"] += 1
            return False
        tmp_doc.saveAs(tmp_path)
        os.replace(tmp_path, path)
        meta = {"key": k, "how": how, "count": count, "labels": order, "types": types, "cut": bool(cut), "timed": bool(timed), "seconds": seconds, "proof": proof,
                "doc_meta": doc_meta, "dated": dated, "name_lists": name_lists, "material": effects.get("material"), "parts": parts, "made": time.time()}
        with open(path[:-6] + ".json.tmp", "w") as f:
            json.dump(meta, f)
        os.replace(path[:-6] + ".json.tmp", path[:-6] + ".json")
        STATS["stores"] += 1
        _trace("store %s %d objects how %s proof %s" % (k[:12], count, how, proof))
        prune()
        return True
    except Exception as exc:
        App.Console.PrintLog("FreeCAD files: part not stored in the cache (%s)\n" % exc)
        _trace("store failed %s: %r" % (k[:12], exc))
        return False
    finally:
        if tmp_doc is not None:
            try:
                App.closeDocument(tmp_doc.Name)
            except Exception:
                pass
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def prune(limit_mb=None):
    """Drops the least recently used entries past the size cap."""
    if limit_mb is None:
        try:
            limit_mb = _params().GetInt("PartRebuildCacheMB", 500)
        except Exception:
            limit_mb = 500
    rows = []
    for root, _dirs, files in os.walk(folder()):
        for name in files:
            if name.endswith(".FCStd"):
                p = os.path.join(root, name)
                try:
                    st = os.stat(p)
                    js = p[:-6] + ".json"
                    size = st.st_size + (os.path.getsize(js) if os.path.isfile(js) else 0)
                    rows.append((st.st_mtime, size, p))
                except OSError:
                    pass
    # second-open records (tiny): keep the newest 5000, none older than 30 days
    pend = os.path.join(folder(), "pending")
    try:
        names = [os.path.join(pend, n) for n in os.listdir(pend)]
        names.sort(key=lambda q: os.path.getmtime(q), reverse=True)
        for i, q in enumerate(names):
            if i >= 5000 or time.time() - os.path.getmtime(q) > 30 * 86400 or limit_mb == 0:
                os.remove(q)
    except OSError:
        pass
    total = sum(r[1] for r in rows)
    for _t, size, p in sorted(rows):
        if total <= limit_mb * 1024 * 1024:
            break
        for q in (p, p[:-6] + ".json"):
            try:
                os.remove(q)
            except OSError:
                pass
        total -= size
    return total
