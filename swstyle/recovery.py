# SPDX-License-Identifier: LGPL-2.1-or-later
"""Auto-recover that follows Options at once, and SolidWorks' Document Recovery tab in the Task Pane.

Auto-recover: FreeCAD's own saver reads its interval once, at startup, so a new "Save auto-recover
information every N minutes" in Options did nothing until a restart. While the Options value differs
from the one FreeCAD started with (or auto-recover was switched on after startup), this module writes
the same recovery data FreeCAD's saver writes (fc_recovery_file.xml + fc_recovery_file.fcstd in the
document's transient folder) on the new interval, for each document changed since the last write.
FreeCAD's recovery at startup reads that data as its own.

FreeCAD owns startup recovery. The task pane offers FreeWorks backups and, on Windows, a
secondary view of unclaimed native copies. Opening a native copy asks for a new filename on
Save. Dismissing a native row hides that snapshot for this session only.
"""

_FW_SEEN = set()


def _startq():
    """startq-1217: the add-on's one queue for delayed calls (one timer, not one per call)."""
    from . import startq
    return startq


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import os
import re
import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets



def alive(obj):
    """The Qt object still exists (recover89b: kept here, as importing widgets this early, from startup's
    first step, broke widgets' own imports: "cannot import name 'CommandButton'")."""
    if obj is None:
        return False
    try:
        obj.objectName()
        return True
    except (RuntimeError, AttributeError):
        return False

Qt = QtCore.Qt
DOCUMENT = "User parameter:BaseApp/Preferences/Document"
META = "fc_recovery_file.xml"
FILE = "fc_recovery_file.fcstd"
FOLDER = "fc_recovery_files"
TITLE = "Document Recovery"
ICON = "DOCUMENT_RECOVERY_TAB"

_state = {"active": False, "startup": None, "timer": None, "dirty": set(), "written": {}, "observer": None,
          "linked": {}}
_native_rows = {}  # exact snapshot -> "Recovered" or "Hidden", only for this session
# Recognize the marker left by an older version without changing its metadata.
HELD_TAG = "<Held>TaskPane</Held>"


def _p():
    return App.ParamGet(DOCUMENT)


def enabled():
    return _p().GetBool("AutoSaveEnabled", True)


def minutes():
    return max(1, _p().GetInt("AutoSaveTimeout", 15) or 15)


# --------------------------------------------------------------------------- writing
def _publish(folder, staged, metadata):
    """Commit a complete copy last. Restore the old metadata on a failed commit."""
    path = os.path.join(folder, FILE)
    meta = os.path.join(folder, META)
    try:
        with open(meta, "rb") as f:
            previous = f.read()
    except FileNotFoundError:
        previous = None
    if previous == metadata:
        os.replace(staged, path)
        return path

    pending = staged + ".xml"
    rollback = staged + ".previous"
    cleanup = []
    try:
        with open(pending, "xb") as f:
            cleanup.append(pending)
            f.write(metadata)
        if previous is not None:
            with open(rollback, "xb") as f:
                cleanup.append(rollback)
                f.write(previous)
        os.replace(pending, meta)
        cleanup.remove(pending)
        try:
            os.replace(staged, path)
        except OSError:
            if previous is not None:
                cleanup.remove(rollback)  # keep it if even the restore fails
                os.replace(rollback, meta)
            else:
                os.unlink(meta)
            raise
    finally:
        for tmp in cleanup:
            _discard_staged(tmp)
    return path


def _discard_staged(tmp):
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    except OSError as error:
        _fw_log("recovery.py:discard staged copy", error)


def validate_snapshot(path, metadata, *, unpacked=False):
    """Reject incomplete recovery XML before replacing the previous snapshot.

    Stream the document index without building a model or an XML tree for it.
    This cannot establish that every referenced geometry file can be opened.
    """
    import zipfile
    from xml.etree import ElementTree
    from xml.parsers import expat

    parser = expat.ParserCreate()

    def first_element(tag, attrs):
        if tag != "Document":
            raise OSError("Unexpected recovery document root")
        parser.StartElementHandler = None

    parser.StartElementHandler = first_element
    try:
        root = ElementTree.fromstring(metadata.decode("utf-8"))
        if (root.tag != "AutoRecovery" or len(root.findall("Status")) != 1
                or not (root.findtext("Status") or "").strip()):
            raise OSError("Incomplete recovery metadata")
        if unpacked:
            with open(os.path.join(path, "Document.xml"), "rb") as stream:
                parser.ParseFile(stream)
        else:
            with zipfile.ZipFile(path) as archive:
                if archive.namelist().count("Document.xml") != 1:
                    raise OSError("Missing or ambiguous recovery document index")
                with archive.open("Document.xml") as stream:
                    parser.ParseFile(stream)
    except OSError:
        raise
    except Exception as error:
        # ZIP codecs, XML parsers and unsupported formats report different
        # exceptions. Let the caller abandon only its own pending copy.
        raise OSError("Unreadable recovery snapshot") from error


def write(doc):
    """Leave the last snapshot available until a new FreeCAD archive is ready."""
    import uuid

    folder = getattr(doc, "TransientDir", "")
    if not folder or not os.path.isdir(folder) or _state.get("saving"):
        return None
    key = doc.Name
    if App.listDocuments().get(key) is not doc:
        return None
    label = (doc.Label or key).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    source = doc.FileName or ""
    name = source.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    metadata = ("<?xml version='1.0' encoding='utf-8'?>\n<AutoRecovery SchemaVersion=\"1\">\n"
                "  <Status>Created</Status>\n  <Label>%s</Label>\n  <FileName>%s</FileName>\n</AutoRecovery>\n"
                % (label, name)).encode("utf-8")
    # Keep the directory unchanged for relative links. Never glob by recovery
    # prefix, which can also match a user's independent copy.
    staged = os.path.join(folder, "fw-" + uuid.uuid4().hex + ".fcstd")
    if os.path.lexists(staged):
        return None
    _state["saving"] = True
    try:
        from . import pagesave
        pagesave.bodies(doc)        # a page is open: the body behind it is rebuilt only by OK
        if doc.saveCopy(staged) is False:
            raise OSError("FreeCAD declined the recovery copy")
        _links_from_here(doc, staged)
        validate_snapshot(staged, metadata)
        # saveCopy can process events, including closing a document.
        if (App.listDocuments().get(key) is not doc or doc.TransientDir != folder
                or (doc.FileName or "") != source):
            return None
        path = _publish(folder, staged, metadata)
        staged = None
        _state["written"][key] = time.time()
        return path
    finally:
        if staged is not None:
            _discard_staged(staged)
        _state["saving"] = False


def _links_from_here(doc, path):
    """FreeCAD writes a document's links as they stood from its first folder, and reads a recovery file's links from
    the folder the document has now. After Save As into another folder these differ: the parts were lost."""
    import sys
    saved = getattr(sys.modules.get(__package__ + ".asmpm"), "_SAVED_LINKS", {}).get(doc.Name)
    if not saved or saved[0] is not doc:
        return
    from . import asmpackgo, saveas
    files = {r.FileName: r.FileName for r in saveas.referenced_documents(doc) if r.FileName}
    if files:
        here = os.path.dirname(os.path.abspath(doc.FileName)) if doc.FileName else ""
        asmpackgo._live_relink(path, doc, files, saved[2], here)


def follow_links():
    """The recovery files FreeCAD's own saver wrote since the last look."""
    import sys
    for name, saved in list(getattr(sys.modules.get(__package__ + ".asmpm"), "_SAVED_LINKS", {}).items()):
        doc = App.listDocuments().get(name)
        if doc is not saved[0]:
            continue
        path = os.path.join(doc.TransientDir, FILE)
        try:
            if os.path.isfile(path) and _state["linked"].get(name) != (path, os.path.getmtime(path), doc.FileName):
                _links_from_here(doc, path)
                _state["linked"][name] = path, os.path.getmtime(path), doc.FileName
        except Exception as error:
            _fw_log("recovery.py:links " + name, error)


class _Observer:
    def slotChangedObject(self, obj, prop):
        if not _state["active"]:
            return              # FreeCAD's own saver is on the Options interval: nothing to track (no cost)
        try:
            name = obj.Document.Name
            _state["dirty"].add(name)
            _state["written"].setdefault(name, time.time())     # the first write one interval after the first change
        except Exception as _fw_err:
            _fw_log("recovery.py:94", _fw_err)

    def slotDeletedDocument(self, doc):
        _state["dirty"].discard(doc.Name)
        _state["written"].pop(doc.Name, None)
        _state["linked"].pop(doc.Name, None)
        try:
            from . import optionsextras2        # fh230: its Auto-recover folder copy goes with it
            optionsextras2.drop_recovery_copy(doc.Name, doc=doc)
        except Exception as _fw_err:
            _fw_log("recovery.py:drop_copy", _fw_err)


def own_saver_needed():
    """True while FreeCAD's saver runs on another interval than Options asks for."""
    start = _state["startup"]
    if not enabled():
        return False
    return start is None or start != (True, minutes())


def busy():
    """fh259: a document is being opened or rebuilt. FreeCAD lets timers run then (not clicks): a recovery
    copy written mid-open held half the document, and closing or reloading one then ended FreeCAD."""
    if _state.get("saving"):
        return True
    try:
        restoring = getattr(App, "isRestoring", None)
        if restoring is not None and restoring():
            return True     # fh259-v2: the application is restoring (a document may still say idle)
        return any(getattr(d, "Restoring", False) or getattr(d, "Recomputing", False)
                   for d in App.listDocuments().values())
    except Exception:
        return True         # fh259-v2: state unknown: the timer work waits for a later pass


def tick():
    """One pass of the saver: the documents changed since their last write, if their interval passed."""
    if busy():
        return []           # fh259: written on a later pass, once the open or the rebuild is over
    follow_links()
    if not own_saver_needed():
        _state["active"] = False
        return []
    if not _state["active"]:
        _state["active"] = True         # just switched on: the documents with changes now count as changed
        for name, doc in App.listDocuments().items():
            try:
                gui = Gui.getDocument(name) if App.GuiUp else None
                if gui is not None and gui.Modified:
                    _state["dirty"].add(name)
                    _state["written"].setdefault(name, time.time())
            except Exception as _fw_err:
                _fw_log("recovery.py:123", _fw_err)
    now = time.time()
    done = []
    for name in list(_state["dirty"]):
        doc = App.listDocuments().get(name)
        if doc is None:
            _state["dirty"].discard(name)
            continue
        if now - _state["written"].get(name, 0) < minutes() * 60 - 1:
            continue
        # New edits reported while saveCopy processes events must stay queued.
        _state["dirty"].discard(name)
        try:
            if write(doc):
                done.append(name)
                continue
        except Exception as error:
            _fw_log("recovery.py:auto-recover " + name, error)
        if App.listDocuments().get(name) is doc:
            _state["dirty"].add(name)  # retry at the next tick, even without another edit
    return done


# --------------------------------------------------------------------------- finding
def _pid_alive(pid):
    # Only FreeWorks' separate mirror files contain OS process IDs.
    if not isinstance(pid, int) or not 0 < pid <= 0xFFFFFFFF:
        return True
    from .optionsextras2 import process_alive
    return process_alive(pid)


def _unclaimed(path):
    """Read access to an existing, unshared regular file only. No byte locks or writes."""
    import ctypes
    from ctypes import wintypes
    import msvcrt
    import stat
    from .optionsextras2 import _copy_stamp
    stamp = _copy_stamp(path)
    if len(stamp) != 4 or not stamp[1]:
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    # GENERIC_READ, no sharing, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
    handle = create(path, 0x80000000, 0, None, 3, 0x00200000, None)
    if not handle or handle == ctypes.c_void_p(-1).value:
        return None
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != stamp):
            return None
    finally:
        os.close(fd)  # ownership transferred to the CRT by open_osfhandle
    return stamp if _copy_stamp(path) == stamp else None


def _cache_document(folder):
    """Do not let a separate mirror marker reclassify a native cache directory."""
    try:
        parent, name = os.path.split(os.path.normpath(folder))
        return ("_doc_" in name.lower() and os.path.samefile(parent, App.getUserCachePath()))
    except Exception:
        return True


def _native_ticket(folder):
    """26.3 uses the same instance token for all documents in one session."""
    if os.name != "nt":
        return None
    try:
        from .optionsextras2 import _copy_stamp
        folder = os.path.normpath(folder)
        cache, leaf = os.path.split(folder)
        exe = App.ConfigGet("ExeName")
        if (not exe or not re.fullmatch(r"[\w .-]+", exe) or not os.path.isabs(cache)
                or os.path.normcase(cache) != os.path.normcase(os.path.normpath(App.getUserCachePath()))):
            return None
        # Document::getTransientDirectoryName uses uuid, six hash digits and uniqueInstanceId.
        match = re.fullmatch(re.escape(exe) + r"_Doc_[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}"
                             r"[0-9a-fA-F]{12}_[0-9a-fA-F]{6}_([1-9][0-9]{0,18})", leaf)
        if not match or int(match.group(1)) > 0x7FFFFFFFFFFFFFFF:
            return None
        cache_id, folder_id = _copy_stamp(cache), _copy_stamp(folder)
        if (len(cache_id) != 2 or len(folder_id) != 2 or not cache_id[1] or not folder_id[1]
                or os.path.lexists(os.path.join(folder, "fw_session.txt"))):
            return None
        here = os.path.normcase(os.path.realpath(folder))
        if any(os.path.normcase(os.path.realpath(getattr(d, "TransientDir", "") or "")) == here
               for d in App.listDocuments().values()):
            return None
        lock = os.path.join(cache, exe + "_" + match.group(1) + ".lock")
        identity = _unclaimed(lock)
        if identity is None or cache_id != _copy_stamp(cache) or folder_id != _copy_stamp(folder):
            return None
        return cache_id, folder_id, lock, identity
    except Exception:
        # No permission, uncertain owner, or a platform/layout mismatch. Leave it to FreeCAD.
        return None


def _row_key(c):
    return c["native"], c["snapshot"]


def _meta(folder):
    try:
        text = open(os.path.join(folder, META), encoding="utf-8").read()
    except OSError:
        return None
    get = lambda tag: (re.search(r"<%s>(.*?)</%s>" % (tag, tag), text, re.S) or [None, ""])[1]
    unq = lambda s: s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    held = HELD_TAG in text
    return {"status": "Created" if held else get("Status"), "label": unq(get("Label")), "file": unq(get("FileName")),
            "held": held}


def _data(folder):
    f = os.path.join(folder, FILE)
    if os.path.isfile(f):
        return f
    f = os.path.join(folder, FOLDER, "Document.xml")
    return f if os.path.isfile(f) else None


def _snapshot(folder, data):
    """Identify the entry we actually showed, including an unpacked snapshot's parent."""
    from .optionsextras2 import _copy_stamp
    stamps = [_copy_stamp(folder), _copy_stamp(os.path.join(folder, META))]
    if data == os.path.join(folder, FOLDER, "Document.xml"):
        stamps.append(_copy_stamp(os.path.join(folder, FOLDER)))
    elif data != os.path.join(folder, FILE):
        raise ValueError("Unknown recovery data location")
    stamps.append(_copy_stamp(data))
    return tuple(stamps)


def _entry(folder, fallback):
    try:
        data = _data(folder)
        if data is None:
            return None
        identity = _snapshot(folder, data)
        meta = _meta(folder)
        if meta is None or not meta["status"]:
            return None
        return {"folder": folder, "label": meta["label"] or fallback, "file": meta["file"], "data": data,
                "time": os.path.getmtime(data), "status": meta["status"], "held": meta.get("held", False),
                "snapshot": identity}
    except (OSError, ValueError):
        return None


def _current(c):
    """A stale row cannot authorize changes to a replacement recovery entry."""
    folder = c["folder"]
    try:
        if c.get("snapshot") != _snapshot(folder, c["data"]):
            return False
        from . import optionsextras2
        marker = os.path.join(folder, optionsextras2.SESSION_FILE)
        if "mirror" in c:
            pid, identity = c["mirror"]
            return ("native" not in c and not _cache_document(folder) and not _pid_alive(pid) and
                    identity == (optionsextras2._copy_stamp(folder), optionsextras2._copy_stamp(marker)))
        ticket = c.get("native")
        return bool(ticket and ticket == _native_ticket(folder)
                    and _native_rows.get(_row_key(c)) != "Hidden")
    except (OSError, ValueError, RuntimeError):
        return False


def candidates(temp=None):
    """The host owns the crash dialog. Only show a native fallback when ownership is clear."""
    out = []
    try:
        root = os.path.normpath(temp or App.getUserCachePath())
        names = (os.listdir(root) if os.name == "nt" and os.path.isabs(root)
                 and os.path.normcase(root) == os.path.normcase(os.path.normpath(App.getUserCachePath()))
                 else [])
    except Exception:
        names = []
    for n in names:
        if "_Doc_" not in n:
            continue
        folder = os.path.join(root, n)
        ticket = _native_ticket(folder)
        if not ticket:
            continue
        entry = _entry(folder, n)
        if entry is None or entry["status"] not in ("Created", "Recovered", "Corrupted", "Deprecated"):
            continue
        entry["native"] = ticket
        if not _current(entry):
            continue
        entry["status"] = _native_rows.get(_row_key(entry), entry["status"])
        out.append(entry)
    out += _folder_candidates(out)
    out.sort(key=lambda c: -c["time"])
    return out


def _folder_candidates(found):
    """Offer both legacy and private recovery copies after their session has ended."""
    out = []
    try:
        from . import optionsextras2
        root = optionsextras2.recover_folder()
        session_file = optionsextras2.SESSION_FILE
    except Exception:
        return out
    if not root:
        return out
    # A second snapshot can share its label and original filename with
    # a damaged native copy. Only suppress the very same recovery path.
    have = {os.path.normcase(os.path.abspath(c["data"])) for c in found}
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for n in names:
        folder = os.path.join(root, n)
        try:
            marker = os.path.join(folder, session_file)
            identity = (optionsextras2._copy_stamp(folder), optionsextras2._copy_stamp(marker))
            with open(marker, encoding="ascii") as stream:
                pid = int(stream.read(32).strip())
        except (OSError, ValueError):
            continue                  # not a copy this add-on wrote (or one written before fh230)
        if _cache_document(folder) or _pid_alive(pid):
            continue                  # uncertain owner or a live session
        c = _entry(folder, n)
        if c is None or os.path.normcase(os.path.abspath(c["data"])) in have:
            continue
        c["mirror"] = (pid, identity)
        out.append(c)
    return out


def hold_for_task_pane(temp=None):
    """Compatibility entry point. Startup must never hide recovery data from the host."""
    return 0


def release_held():
    """No startup metadata was changed and no exit hook is required."""
    return 0


def _set_status(c, status):
    """Only a FreeWorks mirror can receive a persistent status change."""
    import uuid
    if "mirror" not in c or "native" in c or status != "Recovered" or not _current(c):
        return False
    folder = c["folder"]
    path = os.path.join(folder, META)
    pending = os.path.join(folder, "fw-status-" + uuid.uuid4().hex + ".xml")
    made = False
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().replace("  " + HELD_TAG + "\n", "").replace(HELD_TAG, "")
        text, count = re.subn(r"<Status>.*?</Status>", "<Status>%s</Status>" % status, text)
        if count != 1 or "</AutoRecovery>" not in text:
            return False
        with open(pending, "x", encoding="utf-8") as f:
            made = True
            f.write(text)
        if not _current(c):
            return False
        os.replace(pending, path)
        made = False
        c["snapshot"] = _snapshot(folder, c["data"])
        return True
    except (OSError, ValueError) as error:
        _fw_log("recovery.py:status", error)
        return False
    finally:
        if made:
            _discard_staged(pending)


def _same_recovery_file(left, right):
    if not left or not right:
        return False
    if os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right)):
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _recovery_target(c, doc):
    """Only restore an unambiguous original path. Otherwise Save must ask."""
    path = c["file"] or ""
    if not path or not os.path.isabs(path) or not path.lower().endswith(".fcstd"):
        return ""
    try:
        from . import filelock
        if (not os.path.isfile(path) or os.path.islink(path) or _same_recovery_file(path, c["data"])
                or os.stat(path).st_mtime_ns > os.stat(c["data"]).st_mtime_ns
                or filelock.held_by_other(path)):      # the marker of the FreeCAD that crashed does not count
            return ""
        for other in App.listDocuments().values():
            if other is not doc and _same_recovery_file(other.FileName, path):
                return ""
        return path
    except Exception as error:
        _fw_log("recovery.py:original path", error)
        return ""


def _with_links(c):
    """A scratch copy of the entry to open instead of it; None when it uses no other file.
    FreeCAD writes a recovery file's links as they stood from the document's own folder, so opened from the recovery
    folder a drawing had empty views and an assembly no parts. The copy goes into the document's folder, where they
    are right. Where that cannot be written it goes into a temporary folder and names each part by its full path."""
    base = os.path.dirname(c["file"]) if c["file"] and os.path.isabs(c["file"]) else ""
    if not base:
        return None
    import html
    import shutil
    import tempfile
    import uuid
    import zipfile
    from . import asmpackgo
    found = []

    def full(rel):
        path = os.path.normpath(os.path.join(base, rel))
        if not rel or os.path.isabs(rel) or not os.path.isfile(path):
            return rel
        found.append(path)
        return path.replace("\\", "/")

    def in_text(text):
        return asmpackgo._XLINK.sub(
            lambda m: m.group(1) + html.escape(full(html.unescape(m.group(2))), quote=True) + m.group(3), text)

    folder = beside = None
    try:
        packed = os.path.basename(c["data"]) == FILE
        if packed:
            with zipfile.ZipFile(c["data"]) as archive:
                in_text(archive.read("Document.xml").decode("utf-8"))
        else:
            with open(c["data"], encoding="utf-8", newline="") as stream:
                text = in_text(stream.read())
        if not found:
            return None
        if packed:
            path = os.path.join(base, "fw-recover-" + uuid.uuid4().hex + ".fcstd")
            try:
                with open(c["data"], "rb") as source, open(path, "xb") as target:
                    beside = path
                    shutil.copyfileobj(source, target)
                return path
            except OSError as error:
                _fw_log("recovery.py:copy beside the document", error)
                _drop_copy(beside)
        folder = tempfile.mkdtemp(prefix="fwrecover-")
        if packed:
            path = shutil.copyfile(c["data"], os.path.join(folder, FILE))
            asmpackgo._rewrite_links(path, full)
        else:
            shutil.copytree(os.path.dirname(c["data"]), os.path.join(folder, FOLDER))
            path = os.path.join(folder, FOLDER, "Document.xml")
            with open(path, "w", encoding="utf-8", newline="") as stream:
                stream.write(text)
        return path
    except Exception as error:
        _fw_log("recovery.py:links", error)
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
        return None


def _drop_copy(path):
    """Remove what _with_links made: the file beside the document, or the temporary folder."""
    if not path:
        return
    folder, name = os.path.split(path)
    if name.startswith("fw-recover-"):
        _discard_staged(path)
        return
    import shutil
    shutil.rmtree(os.path.dirname(folder) if os.path.basename(folder) == FOLDER else folder, ignore_errors=True)


def recover(c):
    """A recovery entry never grants permission to modify an existing document."""
    if not _current(c):
        return None
    try:
        before = tuple(App.listDocuments().values())
        if any(_same_recovery_file(d.FileName, c["data"]) for d in before):
            App.Console.PrintWarning("FreeCAD: the recovery file is already open.\n")
            return None
        copy = _with_links(c)
        try:
            doc = App.openDocument(copy or c["data"])
        finally:
            _drop_copy(copy)
        from . import scratchdoc
        if any(doc is d for d in before) or not scratchdoc.is_open(doc):
            App.Console.PrintWarning("FreeCAD: recovery did not open a separate document.\n")
            return None
        name = doc.Name
        if doc.FileName and not copy and not _same_recovery_file(doc.FileName, c["data"]):
            App.Console.PrintWarning("FreeCAD: the opened document already has a different file. "
                                     "The recovery entry was kept.\n")
            return None
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: recovery could not open the selected file. %s\n" % error)
        return None

    try:
        # Opening and recomputing can deliver events. Never bind the copy to
        # an occupied path, or transfer a selection to a replacement object.
        doc.FileName = ""
        if doc.FileName:
            raise OSError("The recovery file is still attached.")
        if not _current(c) or getattr(doc, "Partial", False):
            raise OSError("The recovery entry changed or only part of the file loaded.")
        if c["label"]:
            doc.Label = c["label"]
        doc.recompute()
        if App.listDocuments().get(name) is not doc:
            return None
        for obj in doc.Objects[:1]:
            obj.touch()
        if App.listDocuments().get(name) is not doc:
            return None
        if not _current(c) or doc.FileName or getattr(doc, "Partial", False):
            raise OSError("The recovery entry or the open file changed.")
        target = "" if "native" in c else _recovery_target(c, doc)
        if target:
            doc.FileName = target
            if not _same_recovery_file(doc.FileName, target):
                raise OSError("The original file could not be associated.")
        elif "native" in c:
            App.Console.PrintWarning("FreeCAD: recovered a separate copy. Save it under a new file name.\n")
        elif c["file"]:
            App.Console.PrintWarning("FreeCAD: the original file could not be safely reused. "
                                     "Save the recovered document under a new name.\n")
        if copy:
            from . import asmpm
            asmpm.follow_recovered(doc, os.path.dirname(copy))
        from . import filelock
        filelock.release(name)      # the marker beside the copy
        filelock.take(doc)
        if App.listDocuments().get(name) is not doc:
            return None
        if App.GuiUp:
            from . import cleanopen
            for watcher in Gui.getMainWindow().findChildren(QtCore.QObject):
                if isinstance(watcher, cleanopen.CleanOpen):
                    watcher.made.add(name)
                    watcher.watch.pop(name, None)
            Gui.getDocument(name).Modified = True
        if App.listDocuments().get(name) is not doc:
            return None
    except Exception as error:
        # Leave the entry available for retry. If detaching failed, guard
        # the snapshot from an in-place save through the normal file commands.
        try:
            if App.listDocuments().get(name) is doc:
                if _same_recovery_file(doc.FileName, c["data"]):
                    from . import filecmds
                    filecmds.set_read_only(doc, True)
                if App.GuiUp:
                    Gui.getDocument(name).Modified = True
        except Exception as nested:
            _fw_log("recovery.py:protect failed open", nested)
        App.Console.PrintWarning("FreeCAD: recovery was incomplete. Keep the recovery file and use "
                                 "Save As for any open copy. %s\n" % error)
        return None
    if "native" in c:
        _native_rows[_row_key(c)] = "Recovered"
    elif not _set_status(c, "Recovered"):
        App.Console.PrintWarning("FreeCAD: recovery opened, but its status could not be updated.\n")
    return doc


def remove(c):
    """Hide a native row for this session. Only a custom mirror has a removable marker."""
    if not _current(c):
        return False
    if "native" in c:
        _native_rows[_row_key(c)] = "Hidden"
        return True
    folder = c["folder"]
    try:
        if "mirror" not in c:
            return False
        from . import optionsextras2
        os.unlink(os.path.join(folder, optionsextras2.SESSION_FILE))
        return True
    except OSError as error:
        _fw_log("recovery.py:dismiss", error)
        return False


# --------------------------------------------------------------------------- the Task Pane tab
class Page(QtWidgets.QWidget):
    def __init__(self, pane=None):
        super().__init__(pane)
        self.setObjectName("SWDocumentRecovery")
        lay = QtWidgets.QVBoxLayout(self)
        self.note = QtWidgets.QLabel("These copies may contain unsaved edits. Review each copy and save "
                                     "the work you need under a new name.", self)
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.list = QtWidgets.QTreeWidget(self)
        self.list.setObjectName("SWDocumentRecoveryList")
        self.list.setHeaderLabels(["Document", "Saved", "Status"])
        self.list.setRootIsDecorated(False)
        try:
            # fh199: Saved and Status whole in the narrow pane ("Not recovered" was cut off), the name takes the rest
            head = self.list.header()
            head.setStretchLastSection(False)
            head.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
            for col in (1, 2):
                head.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeToContents)
        except Exception as _fw_err:
            _fw_log("recovery.py:columns", _fw_err)
        self.list.itemDoubleClicked.connect(lambda *_: self.open_selected())
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.list, 1)
        row = QtWidgets.QHBoxLayout()
        self.open_button = QtWidgets.QPushButton("Open", self)
        self.open_button.setObjectName("SWDocumentRecoveryOpen")
        self.open_button.clicked.connect(self.open_selected)
        self.remove_button = QtWidgets.QPushButton("Remove", self)
        self.remove_button.setObjectName("SWDocumentRecoveryRemove")
        self.remove_button.setToolTip("Hide native entries until restart. Dismiss backup entries. "
                                      "Recovery files stay on disk.")
        self.remove_button.clicked.connect(self.remove_selected)
        row.addWidget(self.open_button)
        row.addWidget(self.remove_button)
        row.addStretch(1)
        lay.addLayout(row)
        self.items = []
        self.refresh()

    def refresh(self):
        self.items = candidates()
        self.list.clear()
        for c in self.items:
            label = c["label"] + (" (backup)" if "mirror" in c else "")
            it = QtWidgets.QTreeWidgetItem([label, time.strftime("%Y-%m-%d %H:%M", time.localtime(c["time"])),
                                            "Recovered" if c["status"] == "Recovered" else "Not recovered"])
            it.setToolTip(0, (c["file"] or "Never saved") + "\nRecovery file: " + c["data"])
            self.list.addTopLevelItem(it)
        if self.items:
            self.list.setCurrentItem(self.list.topLevelItem(0))
        for b in (self.open_button, self.remove_button):
            b.setVisible(bool(self.items))      # no greyed buttons: with nothing to recover there are none

    def _picked(self):
        rows = sorted({self.list.indexOfTopLevelItem(i) for i in self.list.selectedItems()})
        return [self.items[r] for r in rows if 0 <= r < len(self.items)]

    def open_selected(self):
        docs = [doc for doc in (recover(c) for c in self._picked()) if doc is not None]
        self.refresh()
        self._left()
        return docs

    def _left(self):
        """recover89: the panel at the right goes once every document is recovered or removed."""
        if not any(c["status"] != "Recovered" for c in getattr(self, "items", [])):
            emptied = getattr(self, "emptied", None)
            if emptied is not None:
                QtCore.QTimer.singleShot(0, emptied)

    def remove_selected(self):
        picked = self._picked()
        if not picked:
            return 0
        n = sum(1 for c in picked if remove(c))
        self.refresh()
        sync_tab()
        self._left()
        return n

    def _menu(self, pos):
        m = QtWidgets.QMenu(self)
        m.addAction("Open", self.open_selected)
        m.addAction("Remove", self.remove_selected)
        m.exec(self.list.viewport().mapToGlobal(pos))


def _tabs():
    try:
        from . import chrome
        mw = Gui.getMainWindow()
        return [t for t in mw.findChildren(chrome.TaskPaneTabs) if alive(t)]
    except Exception:
        return []


def tab_index():
    from . import chrome
    return len(chrome.TaskPaneTabs.ITEMS)


def sync_tab(show=False):
    """The Document Recovery tab at the bottom of the Task Pane while there is recovery data."""
    from . import chrome, icons, taskpane
    index = tab_index()
    taskpane.register_page(index, lambda pane: Page(pane))
    want = bool(candidates())
    for tabs in _tabs():
        has = len(tabs.ITEMS) > index
        if want and not has:
            tabs.ITEMS = chrome.TaskPaneTabs.ITEMS + ((ICON, TITLE, "recovery"),)
            icon = icons.family(ICON)
            tabs.icons = list(tabs.icons[:index]) + [icon if not icon.isNull() else icons.family("STANDARD_OPEN")]
        elif not want and has:
            tabs.ITEMS = chrome.TaskPaneTabs.ITEMS
            tabs.icons = list(tabs.icons[:index])
            pane = getattr(tabs, "_pane", None)
            if pane is not None and alive(pane) and pane.index == index:
                pane.close_pane()
        tabs.resize(tabs.width(), int(len(tabs.ITEMS) * tabs.box_h + 1))
        tabs.update()
        if want and show:
            try:
                taskpane.pane_of(tabs).show_tab(index)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: Document Recovery tab: %s\n" % error)
    if want and show and not any(t.isVisible() for t in _tabs()):
        show_dock()             # recover89: no document open, so no Task Pane on a view: the same page at the right
    elif not want:
        close_dock()
    return want


DOCK = "SWDocumentRecoveryDock"


def show_dock():
    """recover89: SolidWorks opens the Task Pane's Document Recovery page at start after a crash. With no document
    open there is no view to hold the Task Pane, so the page shows in a panel at the right of the window (it goes
    once nothing is left to recover). Returns the panel."""
    mw = Gui.getMainWindow()
    dock = mw.findChild(QtWidgets.QDockWidget, DOCK)
    if dock is None or not alive(dock):
        dock = QtWidgets.QDockWidget(TITLE, mw)
        dock.setObjectName(DOCK)
        dock.setFeatures(QtWidgets.QDockWidget.DockWidgetClosable | QtWidgets.QDockWidget.DockWidgetMovable)
        page = Page(dock)
        page.emptied = close_dock
        dock.setWidget(page)
        dock.setMinimumWidth(300)
        mw.addDockWidget(Qt.RightDockWidgetArea, dock)
    else:
        dock.widget().refresh()
    dock.show()
    dock.raise_()
    return dock


def close_dock():
    try:
        dock = Gui.getMainWindow().findChild(QtWidgets.QDockWidget, DOCK)
        if dock is not None and alive(dock):
            dock.close()
            dock.deleteLater()
    except Exception as _fw_err:
        _fw_log("recovery.py:close_dock", _fw_err)


# --------------------------------------------------------------------------- install
def install():
    if _state["timer"] is not None:
        return
    _state["startup"] = (enabled(), minutes())
    _state["observer"] = _Observer()
    App.addDocumentObserver(_state["observer"])
    t = _state["timer"] = QtCore.QTimer()
    t.setInterval(20000)
    t.timeout.connect(tick)
    t.start()
    # after FreeCAD's own recovery at startup has had its turn
    _startq().later(6000, _offer_recovery)


def _offer_recovery():
    if QtCore.QCoreApplication.closingDown():
        return
    # A native crash dialog or setup wizard can still be in a nested event loop.
    if QtWidgets.QApplication.activeModalWidget() is not None:
        QtCore.QTimer.singleShot(2000, _offer_recovery)
        return
    _safe(lambda: sync_tab(show=True))


def _safe(fn):
    try:
        fn()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: recovery: %s\n" % error)
