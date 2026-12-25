# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Windows Save As box (the one File Explorer uses), with SolidWorks' own rows added to it.

SolidWorks' Save As is the Windows file box with a few extra rows under the file name: Description,
Save as / Save as copy and continue / Save as copy and open, Include all referenced components with
Add prefix / Add suffix, Advanced and Options.... Qt can show the Windows box but cannot add rows to
it, so this module talks to the box itself (IFileSaveDialog with IFileDialogCustomize) through ctypes.
Nothing here imports FreeCAD; saveas.py decides what the rows mean.

Use:
    dlg = SaveDialog(title, [(label, ("stl",)), ...], index=0, folder=..., file_name=...)
    dlg.add_edit(ID, "Description:", "text")
    ...
    path = dlg.show(owner_hwnd)     # None when cancelled
Callbacks (on_type, on_button, on_check, on_item) run while the box is up; dlg.set_visible(),
dlg.set_folder(), dlg.set_type(), dlg.set_file_name() and dlg.close() can be called from them.
on_overwrite(path) runs before Windows asks to replace path: True takes the name without that question.
"""

import ctypes
import os
import sys
from ctypes import POINTER, Structure, byref, c_int, c_uint, c_ulong, c_void_p, c_wchar_p

AVAILABLE = sys.platform == "win32"

S_OK = 0
S_FALSE = 1
E_NOTIMPL = -2147467263          # 0x80004001
E_NOINTERFACE = -2147467262      # 0x80004002
HR_CANCELLED = -2147023673       # HRESULT_FROM_WIN32(ERROR_CANCELLED) 0x800704C7
CLSCTX_INPROC_SERVER = 1
SIGDN_FILESYSPATH = -2147123200  # 0x80058000 as a signed int
FOS_OVERWRITEPROMPT = 0x2
FOS_FORCEFILESYSTEM = 0x40
FOS_PATHMUSTEXIST = 0x800
FOS_NOREADONLYRETURN = 0x8000
FOS_ALLOWMULTISELECT = 0x200
FOS_FILEMUSTEXIST = 0x1000
CDCS_ENABLED_VISIBLE = 3
CDCS_INACTIVE = 0
FDEOR_ACCEPT = 1             # OnOverwrite: take the name without a question


class GUID(Structure):
    _fields_ = [("Data1", c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text):
        h = text.strip("{}").replace("-", "")
        g = cls()
        g.Data1 = int(h[0:8], 16)
        g.Data2 = int(h[8:12], 16)
        g.Data3 = int(h[12:16], 16)
        for i in range(8):
            g.Data4[i] = int(h[16 + 2 * i:18 + 2 * i], 16)
        return g

    def key(self):
        return (self.Data1, self.Data2, self.Data3, bytes(self.Data4))


CLSID_FileSaveDialog = GUID.parse("C0B4E2F3-BA21-4773-8DBA-335EC946EB8B")
CLSID_FileOpenDialog = GUID.parse("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
IID_IFileOpenDialog = GUID.parse("D57C7288-D4AD-4768-BE02-9D969532D960")
IID_IUnknown = GUID.parse("00000000-0000-0000-C000-000000000046")
IID_IFileSaveDialog = GUID.parse("84BCCD23-5FDE-4CDB-AEA4-AF64B83D78AB")
IID_IFileDialogCustomize = GUID.parse("E6FDD21A-163F-4975-9C8C-A69F1BA37034")
IID_IFileDialogEvents = GUID.parse("973510DB-7D7F-452B-8975-74A85828D354")
IID_IFileDialogControlEvents = GUID.parse("36116642-D713-4B97-9B83-7484A9D00433")
IID_IShellItem = GUID.parse("43826D1E-E718-42EE-BC55-A1E261C37BFE")


class FILTERSPEC(Structure):
    _fields_ = [("pszName", c_wchar_p), ("pszSpec", c_wchar_p)]


def _proto(restype, *args):
    maker = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
    return maker(restype, *args)


def _call(ptr, index, restype, argtypes, *args):
    """Call method number index of the COM interface pointer ptr."""
    vtbl = ctypes.cast(ptr, POINTER(POINTER(c_void_p)))[0]
    fn = _proto(restype, c_void_p, *argtypes)(vtbl[index])
    return fn(ptr, *args)


def _hr(ptr, index, argtypes, *args):
    return _call(ptr, index, ctypes.c_long, argtypes, *args)


def _check(hr, what):
    if hr < 0:
        raise OSError("%s failed (0x%08X)" % (what, hr & 0xFFFFFFFF))
    return hr


def _release(ptr):
    if ptr:
        _call(ptr, 2, c_ulong, ())


def _qi(ptr, iid):
    out = c_void_p()
    _check(_hr(ptr, 0, (POINTER(GUID), POINTER(c_void_p)), byref(iid), byref(out)), "QueryInterface")
    return out


# IFileDialog / IFileSaveDialog method numbers (IUnknown 0-2, IModalWindow::Show 3)
_SHOW, _SET_TYPES, _SET_TYPE_INDEX, _GET_TYPE_INDEX, _ADVISE, _UNADVISE, _SET_OPTIONS, _GET_OPTIONS = 3, 4, 5, 6, 7, 8, 9, 10
_SET_FOLDER, _SET_FILE_NAME, _GET_FILE_NAME, _SET_TITLE, _GET_RESULT, _SET_DEFAULT_EXT, _CLOSE = 12, 15, 16, 17, 20, 22, 23
_CURRENT_SELECTION = 14
_GET_RESULTS = 27           # IFileOpenDialog::GetResults (IShellItemArray)
_ARRAY_COUNT, _ARRAY_ITEM = 7, 8
# IFileDialogCustomize method numbers
_C_OPEN_DROPDOWN, _C_COMBO, _C_REMOVE_ALL = 3, 6, 21
_C_PUSH, _C_RADIOS, _C_CHECK, _C_EDIT, _C_TEXT = 5, 7, 8, 9, 11
_C_SET_STATE, _C_GET_EDIT, _C_GET_CHECK, _C_SET_CHECK, _C_ADD_ITEM = 14, 15, 17, 18, 19
_C_GET_ITEM, _C_SET_ITEM, _C_GROUP, _C_END_GROUP = 24, 25, 26, 27


def _shell_item(path):
    shell32 = ctypes.windll.shell32
    out = c_void_p()
    hr = shell32.SHCreateItemFromParsingName(c_wchar_p(path), None, byref(IID_IShellItem), byref(out))
    return out if hr >= 0 and out else None


def _item_path(item):
    text = c_wchar_p()
    _check(_hr(item, 5, (c_int, POINTER(c_wchar_p)), SIGDN_FILESYSPATH, byref(text)), "GetDisplayName")
    try:
        return text.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(text)


class _Sink(object):
    """One COM object with two interfaces: IFileDialogEvents and IFileDialogControlEvents. It lives as long as
    the Python object (kept in _ALIVE), so AddRef / Release only count."""

    def __init__(self, owner):
        self.owner = owner
        self.refs = 1
        P = c_void_p
        unk = (_proto(ctypes.c_long, P, POINTER(GUID), POINTER(c_void_p)),
               _proto(c_ulong, P), _proto(c_ulong, P))
        ev = [_proto(ctypes.c_long, P, P),              # OnFileOk
              _proto(ctypes.c_long, P, P, P),           # OnFolderChanging
              _proto(ctypes.c_long, P, P),              # OnFolderChange
              _proto(ctypes.c_long, P, P),              # OnSelectionChange
              _proto(ctypes.c_long, P, P, P, P),        # OnShareViolation
              _proto(ctypes.c_long, P, P),              # OnTypeChange
              _proto(ctypes.c_long, P, P, P, P)]        # OnOverwrite
        ct = [_proto(ctypes.c_long, P, P, c_ulong, c_ulong),     # OnItemSelected
              _proto(ctypes.c_long, P, P, c_ulong),              # OnButtonClicked
              _proto(ctypes.c_long, P, P, c_ulong, c_int),       # OnCheckButtonToggled
              _proto(ctypes.c_long, P, P, c_ulong)]              # OnControlActivating
        self._fns = [unk[0](self._query), unk[1](self._addref), unk[2](self._release)]
        events = self._fns[:3] + [
            ev[0](lambda this, dlg: self._safe(self.owner._file_ok)),
            ev[1](lambda this, dlg, item: S_OK),
            ev[2](lambda this, dlg: self._safe(self.owner._folder_change)),
            ev[3](lambda this, dlg: self._safe(self.owner._selection)),
            ev[4](lambda this, dlg, item, resp: E_NOTIMPL),
            ev[5](lambda this, dlg: self._safe(self.owner._type_change)),
            ev[6](lambda this, dlg, item, resp: self._overwrite(item, resp))]
        control = self._fns[:3] + [
            ct[0](lambda this, c, cid, item: self._safe(self.owner._item, cid, item)),
            ct[1](lambda this, c, cid: self._safe(self.owner._button, cid)),
            ct[2](lambda this, c, cid, on: self._safe(self.owner._check, cid, bool(on))),
            ct[3](lambda this, c, cid: S_OK)]
        self._keep = events + control
        self.vt_events = (c_void_p * len(events))(*[ctypes.cast(f, c_void_p) for f in events])
        self.vt_control = (c_void_p * len(control))(*[ctypes.cast(f, c_void_p) for f in control])
        # the object: two interface pointers side by side, each pointing at its table
        self.obj = (c_void_p * 2)(ctypes.addressof(self.vt_events), ctypes.addressof(self.vt_control))
        self.events_ptr = ctypes.addressof(self.obj)
        self.control_ptr = self.events_ptr + ctypes.sizeof(c_void_p)

    def _safe(self, fn, *args):
        try:
            fn(*args)
        except Exception as error:      # never let an exception cross into the Windows box
            self.owner.errors.append(error)
        return S_OK

    def _overwrite(self, item, resp):
        try:
            if resp and self.owner._overwrite(_item_path(c_void_p(item))):
                ctypes.cast(resp, POINTER(c_int))[0] = FDEOR_ACCEPT
                return S_OK
        except Exception as error:
            self.owner.errors.append(error)
        return E_NOTIMPL        # Windows asks

    def _query(self, this, riid, out):
        try:
            key = riid.contents.key()
            if key in (IID_IUnknown.key(), IID_IFileDialogEvents.key()):
                out[0] = self.events_ptr
            elif key == IID_IFileDialogControlEvents.key():
                out[0] = self.control_ptr
            else:
                out[0] = None
                return E_NOINTERFACE
            self.refs += 1
            return S_OK
        except Exception:
            return E_NOINTERFACE

    def _addref(self, this):
        self.refs += 1
        return self.refs

    def _release(self, this):
        self.refs -= 1
        return max(self.refs, 1)


_ALIVE = []     # sinks stay alive for the session: Windows may call Release after the box is gone


class _Gone(object):
    """What a sink points at once its box has closed: late events do nothing, and the box, its callbacks and
    everything they hold (the caller's hidden Qt box) can be freed. Only the small tables stay in _ALIVE."""
    errors = []

    def _nothing(self, *_args):
        return None

    _file_ok = _folder_change = _type_change = _button = _check = _item = _selection = _overwrite = _nothing


_GONE = _Gone()


class SaveDialog(object):
    """The Windows Save As box with added rows. Control ids are the caller's (small positive numbers)."""
    CLSID, IID = CLSID_FileSaveDialog, IID_IFileSaveDialog
    OPTIONS = FOS_OVERWRITEPROMPT | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | FOS_NOREADONLYRETURN

    def __init__(self, title, types, index=0, folder="", file_name="", default_ext=""):
        self.title = title
        self.types = list(types)        # [(label, (ext, ...))]
        self.index = index
        self.folder = folder
        self.file_name = file_name
        self.default_ext = default_ext
        self._controls = []             # ("edit", id, label, text) ... added when shown
        self.on_type = self.on_button = self.on_check = self.on_item = self.on_ok = self.on_shown = None
        self.on_selection = self.on_overwrite = None
        self.result_paths = []
        self.errors = []
        self._dlg = self._cust = None
        self._hidden = set()
        self._values = {}
        self.result_path = None
        self.result_index = None
        self._shown = False

    # ------------------------------------------------------------ rows (before show)
    def add_edit(self, cid, label, text=""):
        self._controls.append(("edit", cid, label, text))

    def add_radios(self, cid, items, selected=0, label=""):
        """items: [(item_id, text)]"""
        self._controls.append(("radios", cid, label, (list(items), selected)))

    def add_check(self, cid, text, checked=False):
        self._controls.append(("check", cid, text, checked))

    def add_button(self, cid, text):
        self._controls.append(("button", cid, text, None))

    def add_text(self, cid, text):
        self._controls.append(("text", cid, text, None))

    def add_combo(self, cid, items, selected=0, label=""):
        """items: [(item_id, text)]; set_items() changes them while the box is up."""
        self._controls.append(("combo", cid, label, (list(items), selected)))

    def add_open_dropdown(self, cid, items):
        """The arrow on the Open button: items [(item_id, text)], the first is the button's own."""
        self._controls.append(("dropdown", cid, "", (list(items), 0)))

    def set_items(self, cid, items, selected=0):
        """Replace a combo box's (or radio list's) items while the box is up."""
        if not self._cust:
            return
        _hr(self._cust, _C_REMOVE_ALL, (c_ulong,), cid)
        for item_id, text in items:
            _hr(self._cust, _C_ADD_ITEM, (c_ulong, c_ulong, c_wchar_p), cid, item_id, text)
        if items:
            _hr(self._cust, _C_SET_ITEM, (c_ulong, c_ulong), cid, selected)

    def set_selected(self, cid, item_id):
        if self._cust:
            _hr(self._cust, _C_SET_ITEM, (c_ulong, c_ulong), cid, item_id)

    def current_path(self):
        """The file picked in the list right now ("" for none or a folder)."""
        if not self._dlg:
            return ""
        item = c_void_p()
        if _hr(self._dlg, _CURRENT_SELECTION, (POINTER(c_void_p),), byref(item)) < 0 or not item:
            return ""
        try:
            path = _item_path(item)
        except OSError:
            return ""
        finally:
            _release(item)
        return path if path and os.path.isfile(path) else ""

    def hide(self, cid, hidden=True):
        """Before show: start hidden. While shown: hide / show now."""
        if hidden:
            self._hidden.add(cid)
        else:
            self._hidden.discard(cid)
        if self._cust:
            self._state(cid, hidden)

    def _state(self, cid, hidden):
        state = CDCS_INACTIVE if hidden else CDCS_ENABLED_VISIBLE
        _hr(self._cust, _C_SET_STATE, (c_ulong, c_int), cid, state)
        if any(k in ("edit", "radios", "combo") and i == cid and l for k, i, l, _v in self._controls):
            _hr(self._cust, _C_SET_STATE, (c_ulong, c_int), cid + 1000, state)     # its labelled group too

    # ------------------------------------------------------------ while shown
    def edit_text(self, cid):
        if not self._cust:
            return self._values.get(cid, "")
        text = c_wchar_p()
        if _hr(self._cust, _C_GET_EDIT, (c_ulong, POINTER(c_wchar_p)), cid, byref(text)) < 0:
            return ""
        try:
            return text.value or ""
        finally:
            ctypes.windll.ole32.CoTaskMemFree(text)

    def checked(self, cid):
        if not self._cust:
            return bool(self._values.get(cid, False))
        on = c_int()
        _hr(self._cust, _C_GET_CHECK, (c_ulong, POINTER(c_int)), cid, byref(on))
        return bool(on.value)

    def set_checked(self, cid, on):
        if self._cust:
            _hr(self._cust, _C_SET_CHECK, (c_ulong, c_int), cid, 1 if on else 0)

    def selected_item(self, cid):
        if not self._cust:
            return self._values.get(cid)
        item = c_ulong()
        if _hr(self._cust, _C_GET_ITEM, (c_ulong, POINTER(c_ulong)), cid, byref(item)) < 0:
            return None
        return item.value

    def type_index(self):
        """0-based index of the Save as type picked."""
        if not self._dlg:
            return self.result_index if self.result_index is not None else self.index
        i = c_uint()
        if _hr(self._dlg, _GET_TYPE_INDEX, (POINTER(c_uint),), byref(i)) < 0 or not i.value:
            return self.index
        return i.value - 1

    def set_type(self, index):
        if self._dlg:
            _hr(self._dlg, _SET_TYPE_INDEX, (c_uint,), index + 1)
        self.index = index

    def set_default_ext(self, ext):
        self.default_ext = ext
        if self._dlg:
            _hr(self._dlg, _SET_DEFAULT_EXT, (c_wchar_p,), ext or None)

    def set_folder(self, folder):
        self.folder = folder
        if self._dlg and folder and os.path.isdir(folder):
            item = _shell_item(folder)
            if item:
                try:
                    _hr(self._dlg, _SET_FOLDER, (c_void_p,), item)
                finally:
                    _release(item)

    def set_file_name(self, name):
        self.file_name = name
        if self._dlg:
            _hr(self._dlg, _SET_FILE_NAME, (c_wchar_p,), name)

    def file_name_text(self):
        if not self._dlg:
            return self.file_name
        text = c_wchar_p()
        if _hr(self._dlg, _GET_FILE_NAME, (POINTER(c_wchar_p),), byref(text)) < 0:
            return ""
        try:
            return text.value or ""
        finally:
            ctypes.windll.ole32.CoTaskMemFree(text)

    def close(self):
        """Close the box as if Cancel was pressed (from a callback)."""
        if self._dlg:
            _hr(self._dlg, _CLOSE, (ctypes.c_long,), HR_CANCELLED)

    # ------------------------------------------------------------ events
    def _type_change(self):
        if self.on_type:
            self.on_type(self.type_index())

    def _folder_change(self):
        if not self._shown:
            self._shown = True
            if self.on_shown:
                self.on_shown()

    def _button(self, cid):
        if self.on_button:
            self.on_button(cid)

    def _check(self, cid, on):
        if self.on_check:
            self.on_check(cid, on)

    def _item(self, cid, item):
        if self.on_item:
            self.on_item(cid, item)

    def _selection(self):
        if self.on_selection:
            self.on_selection(self.current_path())

    def _overwrite(self, path):
        return bool(self.on_overwrite and self.on_overwrite(path))

    def _file_ok(self):
        self._values = self._snapshot()
        if self.on_ok:
            self.on_ok()

    def _snapshot(self):
        out = {}
        for kind, cid, _label, _value in self._controls:
            if kind == "edit":
                out[cid] = self.edit_text(cid)
            elif kind == "check":
                out[cid] = self.checked(cid)
            elif kind in ("radios", "combo", "dropdown"):
                out[cid] = self.selected_item(cid)
        return out

    def value(self, cid, default=None):
        return self._values.get(cid, default)

    # ------------------------------------------------------------ show
    def _build(self):
        c = self._cust
        for kind, cid, label, value in self._controls:
            if kind == "edit":
                if label:
                    _check(_hr(c, _C_GROUP, (c_ulong, c_wchar_p), cid + 1000, label), "StartVisualGroup")
                _check(_hr(c, _C_EDIT, (c_ulong, c_wchar_p), cid, value or ""), "AddEditBox")
                if label:
                    _hr(c, _C_END_GROUP, ())
            elif kind == "radios":
                items, selected = value
                if label:
                    _check(_hr(c, _C_GROUP, (c_ulong, c_wchar_p), cid + 1000, label), "StartVisualGroup")
                _check(_hr(c, _C_RADIOS, (c_ulong,), cid), "AddRadioButtonList")
                for item_id, text in items:
                    _check(_hr(c, _C_ADD_ITEM, (c_ulong, c_ulong, c_wchar_p), cid, item_id, text), "AddControlItem")
                _hr(c, _C_SET_ITEM, (c_ulong, c_ulong), cid, selected)
                if label:
                    _hr(c, _C_END_GROUP, ())
            elif kind == "check":
                _check(_hr(c, _C_CHECK, (c_ulong, c_wchar_p, c_int), cid, label, 1 if value else 0), "AddCheckButton")
            elif kind == "combo":
                items, selected = value
                if label:
                    _check(_hr(c, _C_GROUP, (c_ulong, c_wchar_p), cid + 1000, label), "StartVisualGroup")
                _check(_hr(c, _C_COMBO, (c_ulong,), cid), "AddComboBox")
                for item_id, text in items:
                    _check(_hr(c, _C_ADD_ITEM, (c_ulong, c_ulong, c_wchar_p), cid, item_id, text), "AddControlItem")
                if items:
                    _hr(c, _C_SET_ITEM, (c_ulong, c_ulong), cid, selected)
                if label:
                    _hr(c, _C_END_GROUP, ())
            elif kind == "dropdown":
                items, _selected = value
                _check(_hr(c, _C_OPEN_DROPDOWN, (c_ulong,), cid), "EnableOpenDropDown")
                for item_id, text in items:
                    _check(_hr(c, _C_ADD_ITEM, (c_ulong, c_ulong, c_wchar_p), cid, item_id, text), "AddControlItem")
            elif kind == "button":
                _check(_hr(c, _C_PUSH, (c_ulong, c_wchar_p), cid, label), "AddPushButton")
            elif kind == "text":
                _check(_hr(c, _C_TEXT, (c_ulong, c_wchar_p), cid, label), "AddText")
        for cid in self._hidden:
            self._state(cid, True)

    def _results(self, dlg):
        item = c_void_p()
        _check(_hr(dlg, _GET_RESULT, (POINTER(c_void_p),), byref(item)), "GetResult")
        try:
            return [_item_path(item)]
        finally:
            _release(item)

    def show(self, owner=0):
        """Show the box (modal to the window handle owner). The path picked, or None when cancelled.
        Raises OSError when the Windows box cannot be made (the caller then uses its own box)."""
        if not AVAILABLE:
            raise OSError("the Windows file box is only on Windows")
        ole32 = ctypes.windll.ole32
        init = ole32.CoInitializeEx(None, 2)        # COINIT_APARTMENTTHREADED; Qt's GUI thread has it already
        balanced = init in (S_OK, S_FALSE)
        dlg = c_void_p()
        cookie = c_ulong()
        sink = None
        try:
            _check(ole32.CoCreateInstance(byref(self.CLSID), None, CLSCTX_INPROC_SERVER,
                                          byref(self.IID), byref(dlg)), "CoCreateInstance")
            self._dlg = dlg
            self._cust = _qi(dlg, IID_IFileDialogCustomize)
            opts = c_ulong()
            _hr(dlg, _GET_OPTIONS, (POINTER(c_ulong),), byref(opts))
            _check(_hr(dlg, _SET_OPTIONS, (c_ulong,), opts.value | self.OPTIONS), "SetOptions")
            specs = (FILTERSPEC * len(self.types))()
            self._spec_text = []        # the strings must live while the box is up
            for i, (label, exts) in enumerate(self.types):
                pattern = ";".join("*." + e for e in exts) or "*.*"
                self._spec_text += [label, pattern]
                specs[i].pszName = label
                specs[i].pszSpec = pattern
            self._specs = specs
            _check(_hr(dlg, _SET_TYPES, (c_uint, c_void_p), len(self.types), ctypes.cast(specs, c_void_p)),
                   "SetFileTypes")
            _hr(dlg, _SET_TYPE_INDEX, (c_uint,), self.index + 1)
            if self.default_ext:
                _hr(dlg, _SET_DEFAULT_EXT, (c_wchar_p,), self.default_ext)
            if self.title:
                _hr(dlg, _SET_TITLE, (c_wchar_p,), self.title)
            if self.folder and os.path.isdir(self.folder):
                self.set_folder(self.folder)
            if self.file_name:
                _hr(dlg, _SET_FILE_NAME, (c_wchar_p,), self.file_name)
            self._build()
            sink = _Sink(self)
            _ALIVE.append(sink)
            _check(_hr(dlg, _ADVISE, (c_void_p, POINTER(c_ulong)), sink.events_ptr, byref(cookie)), "Advise")
            hr = _hr(dlg, _SHOW, (c_void_p,), c_void_p(owner or 0))
            if hr == HR_CANCELLED:
                return None
            _check(hr, "Show")
            self.result_index = self.type_index()
            self.result_paths = self._results(dlg)
            self.result_path = self.result_paths[0] if self.result_paths else None
            if not self._values:
                self._values = self._snapshot()
            return self.result_path
        finally:
            if sink is not None:
                sink.owner = _GONE      # keep the tables, let go of this box and its callbacks
            self.on_type = self.on_button = self.on_check = self.on_item = self.on_ok = self.on_shown = None
            self.on_selection = self.on_overwrite = None
            if dlg:
                if cookie.value:
                    _hr(dlg, _UNADVISE, (c_ulong,), cookie.value)
                _release(self._cust)
                _release(dlg)
            self._cust = None
            self._dlg = None
            if balanced:
                ole32.CoUninitialize()


class OpenDialog(SaveDialog):
    """The Windows Open box with added rows (several files can be picked). show() gives the first path;
    result_paths has them all."""
    CLSID, IID = CLSID_FileOpenDialog, IID_IFileOpenDialog
    OPTIONS = FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | FOS_FILEMUSTEXIST | FOS_ALLOWMULTISELECT

    def _results(self, dlg):
        array = c_void_p()
        _check(_hr(dlg, _GET_RESULTS, (POINTER(c_void_p),), byref(array)), "GetResults")
        out = []
        try:
            count = c_ulong()
            _check(_hr(array, _ARRAY_COUNT, (POINTER(c_ulong),), byref(count)), "GetCount")
            for i in range(count.value):
                item = c_void_p()
                if _hr(array, _ARRAY_ITEM, (c_ulong, POINTER(c_void_p)), i, byref(item)) >= 0 and item:
                    try:
                        out.append(_item_path(item))
                    finally:
                        _release(item)
        finally:
            _release(array)
        return out
