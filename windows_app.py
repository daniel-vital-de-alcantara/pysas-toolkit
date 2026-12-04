"""Windows integration for the optional browser-hosted PySAS window."""
from __future__ import annotations
import ctypes as C
from ctypes import wintypes as W
import hashlib
from functools import lru_cache
from pathlib import Path
import secrets
import time
import uuid
import subprocess
import sys
from threading import Lock


def app_id(workspace):
    key = str(Path(workspace).resolve()).casefold().encode('utf-8')
    return 'PySAS.Workbench.' + hashlib.sha256(key).hexdigest()[:16]


class GUID(C.Structure):
    _fields_ = [('data', C.c_ubyte * 16)]

    @classmethod
    def parse(cls, value):
        return cls((C.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))


class PropertyKey(C.Structure):
    _fields_ = [('fmtid', GUID), ('pid', W.DWORD)]


class ValueUnion(C.Union):
    _fields_ = [('text', C.c_wchar_p), ('padding', C.c_byte * (16 if C.sizeof(C.c_void_p) == 8 else 8))]


class PropVariant(C.Structure):
    _fields_ = [('vt', C.c_ushort), ('reserved', C.c_ushort * 3), ('value', ValueUnion)]


class OpenFileName(C.Structure):
    _fields_ = [
        ('lStructSize', W.DWORD), ('hwndOwner', W.HWND), ('hInstance', W.HINSTANCE),
        ('lpstrFilter', W.LPCWSTR), ('lpstrCustomFilter', W.LPWSTR), ('nMaxCustFilter', W.DWORD),
        ('nFilterIndex', W.DWORD), ('lpstrFile', C.POINTER(C.c_wchar)), ('nMaxFile', W.DWORD),
        ('lpstrFileTitle', W.LPWSTR), ('nMaxFileTitle', W.DWORD), ('lpstrInitialDir', W.LPCWSTR),
        ('lpstrTitle', W.LPCWSTR), ('Flags', W.DWORD), ('nFileOffset', W.WORD), ('nFileExtension', W.WORD),
        ('lpstrDefExt', W.LPCWSTR), ('lCustData', W.LPARAM), ('lpfnHook', C.c_void_p),
        ('lpTemplateName', W.LPCWSTR), ('pvReserved', C.c_void_p), ('dwReserved', W.DWORD), ('FlagsEx', W.DWORD),
    ]


_file_dialog = Lock()


def browse_source(suffix, initial_folder):
    """Return the path chosen on this PC so Graph can reread the original file."""
    labels = {'.sas': 'SAS programs', '.egp': 'Enterprise Guide projects'}
    if suffix not in labels: raise ValueError('Choose a SAS or EGP source.')
    if not _file_dialog.acquire(blocking=False): raise ValueError('Finish choosing the open file first.')
    try:
        dialogs = C.WinDLL('comdlg32')
        dialogs.GetOpenFileNameW.argtypes = [C.POINTER(OpenFileName)]
        dialogs.GetOpenFileNameW.restype = W.BOOL
        dialogs.CommDlgExtendedError.restype = W.DWORD
        foreground = C.WinDLL('user32').GetForegroundWindow
        foreground.restype = W.HWND
        path = C.create_unicode_buffer(32768)
        filters = C.create_unicode_buffer(f'{labels[suffix]}\0*{suffix}\0\0')
        dialog = OpenFileName(lStructSize=C.sizeof(OpenFileName), hwndOwner=foreground(),
            lpstrFile=path, nMaxFile=len(path), lpstrFilter=C.cast(filters, W.LPCWSTR), nFilterIndex=1,
            lpstrInitialDir=str(initial_folder), lpstrTitle='Link an original source to PySAS',
            Flags=0x80000 | 0x1000 | 0x800 | 0x8 | 0x4)  # Explorer, existing file/path, keep cwd, hide Read Only
        if dialogs.GetOpenFileNameW(C.byref(dialog)): return path.value
        error = dialogs.CommDlgExtendedError()
        if error: raise OSError(f'Windows could not open the file picker ({error:#x}). Enter the local path instead.')
        return None
    finally:
        _file_dialog.release()


def window_property(hwnd, property_id, value=None):
    """Read/write a window's AppUserModel string property through IPropertyStore."""
    shell = C.WinDLL('shell32', use_last_error=True)
    ole = C.WinDLL('ole32')
    initialized = ole.CoInitializeEx(None, 2) >= 0
    store = C.c_void_p()
    iid = GUID.parse('886d8eeb-8cf2-4446-8d02-cdba1dbdcf99')
    key = PropertyKey(GUID.parse('9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3'), property_id)
    shell.SHGetPropertyStoreForWindow.argtypes = [W.HWND, C.POINTER(GUID), C.POINTER(C.c_void_p)]
    shell.SHGetPropertyStoreForWindow.restype = C.c_long
    hr = shell.SHGetPropertyStoreForWindow(hwnd, C.byref(iid), C.byref(store))
    if hr < 0:
        if initialized: ole.CoUninitialize()
        raise OSError('Cannot access window taskbar properties: ' + hex(hr & 0xffffffff))
    table = C.cast(store, C.POINTER(C.POINTER(C.c_void_p))).contents
    def call(index, *types):
        return C.WINFUNCTYPE(C.c_long, C.c_void_p, *types)(table[index])
    prop = PropVariant()
    try:
        if value is None:
            hr = call(5, C.POINTER(PropertyKey), C.POINTER(PropVariant))(store, C.byref(key), C.byref(prop))
            if hr < 0: raise OSError('Cannot read window taskbar property')
            answer = prop.value.text if prop.vt == 31 else None
            ole.PropVariantClear(C.byref(prop))
            return answer
        prop.vt = 31  # VT_LPWSTR; buffer is owned by ctypes for this call.
        prop.value.text = value
        hr = call(6, C.POINTER(PropertyKey), C.POINTER(PropVariant))(store, C.byref(key), C.byref(prop))
        if hr < 0: raise OSError('Cannot set window taskbar property')
    finally:
        call(2)(store)  # IUnknown.Release
        if initialized: ole.CoUninitialize()


def process_windows(pid):
    user = C.WinDLL('user32', use_last_error=True)
    user.IsWindowVisible.argtypes = [W.HWND]
    user.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
    result = []
    callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    @callback_type
    def collect(hwnd, unused):
        owner = W.DWORD()
        user.GetWindowThreadProcessId(hwnd, C.byref(owner))
        if (pid is None or owner.value == pid) and user.IsWindowVisible(hwnd):
            result.append(hwnd)
        return True
    user.EnumWindows.argtypes = [callback_type, W.LPARAM]
    user.EnumWindows(collect, 0)
    return result


@lru_cache(maxsize=16)
def load_icon(icon, size):
    user = C.WinDLL('user32', use_last_error=True)
    user.LoadImageW.argtypes = [W.HINSTANCE, W.LPCWSTR, W.UINT, C.c_int, C.c_int, W.UINT]
    user.LoadImageW.restype = W.HANDLE
    handle = user.LoadImageW(None, str(icon), 1, size, size, 0x10)
    if not handle: raise OSError('Cannot load PySAS taskbar icon')
    return handle


def brand_window(hwnd, workspace, icon):
    user = C.WinDLL('user32', use_last_error=True)
    user.LoadImageW.argtypes = [W.HINSTANCE, W.LPCWSTR, W.UINT, C.c_int, C.c_int, W.UINT]
    user.LoadImageW.restype = W.HANDLE
    user.SendMessageTimeoutW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM, W.UINT, W.UINT, C.POINTER(C.c_size_t)]
    user.SendMessageTimeoutW.restype = W.LPARAM
    # Identity is specific to this workspace, separating different extracted versions too.
    launcher = Path(__file__).resolve().parent / "pysas_ui.py"
    window_property(hwnd, 2, subprocess.list2cmdline([str(Path(sys.executable).with_name("pythonw.exe")), str(launcher), "--workspace", str(Path(workspace).resolve())]))
    window_property(hwnd, 3, 'PySAS Workbench')
    window_property(hwnd, 4, str(Path(icon).resolve()))
    window_property(hwnd, 5, app_id(workspace))
    for kind, size in ((0, 16), (1, 32)):
        handle = load_icon(str(icon), size)
        if not handle: raise OSError('Cannot load PySAS taskbar icon')
        result = C.c_size_t()
        user.SendMessageTimeoutW(hwnd, 0x80, kind, handle, 2, 2000, C.byref(result))


def close_windows(pid):
    user = C.WinDLL('user32', use_last_error=True)
    user.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    for hwnd in process_windows(pid):
        user.PostMessageW(hwnd, 0x10, 0, 0)  # WM_CLOSE, only this app's browser process.


class MouseInput(C.Structure):
    _fields_ = [('dx', W.LONG), ('dy', W.LONG), ('mouseData', W.DWORD), ('dwFlags', W.DWORD),
                ('time', W.DWORD), ('dwExtraInfo', W.WPARAM)]


class MouseEvent(C.Structure):
    # MOUSEINPUT is the largest member of the Win32 INPUT union.
    _fields_ = [('type', W.DWORD), ('mi', MouseInput)]


class LastInputInfo(C.Structure):
    _fields_ = [('cbSize', W.UINT), ('dwTime', W.DWORD)]


@lru_cache(maxsize=1)
def _mouse_api():
    user = C.WinDLL('user32', use_last_error=True)
    for name, args, result in (
        ('GetForegroundWindow', [], W.HWND),
        ('GetWindowThreadProcessId', [W.HWND, C.POINTER(W.DWORD)], W.DWORD),
        ('GetPhysicalCursorPos', [C.POINTER(W.POINT)], W.BOOL),
        ('WindowFromPhysicalPoint', [W.POINT], W.HWND),
        ('GetAncestor', [W.HWND, W.UINT], W.HWND),
        ('GetLastInputInfo', [C.POINTER(LastInputInfo)], W.BOOL),
        ('GetAsyncKeyState', [C.c_int], C.c_short),
        ('GetSystemMetrics', [C.c_int], C.c_int),
        ('SendInput', [W.UINT, C.POINTER(MouseEvent), C.c_int], W.UINT),
    ):
        function = getattr(user, name)
        function.argtypes = args
        function.restype = result
    return user


class AutoClick:
    """Send one click for a freshly confirmed hover in this Workbench window."""

    def __init__(self, process):
        self.process = process
        self.lock = Lock()
        self.pending = None
        self.last_click = float('-inf')

    def _target(self, user):
        if self.process.poll() is not None:
            return None
        foreground = user.GetForegroundWindow()
        owner = W.DWORD()
        if not foreground or not user.GetWindowThreadProcessId(foreground, C.byref(owner)) or owner.value != self.process.pid:
            return None
        # Left, right, middle and extra buttons must all be released.
        if any(user.GetAsyncKeyState(button) & 0x8000 for button in (1, 2, 4, 5, 6)):
            return None
        position = W.POINT()
        if not user.GetPhysicalCursorPos(C.byref(position)):
            return None
        under_pointer = user.WindowFromPhysicalPoint(position)
        if not under_pointer or user.GetAncestor(under_pointer, 2) != foreground:  # GA_ROOT
            return None
        activity = LastInputInfo(C.sizeof(LastInputInfo))
        if not user.GetLastInputInfo(C.byref(activity)) or user.GetForegroundWindow() != foreground:
            return None
        return foreground, position.x, position.y, activity.dwTime

    def prepare(self):
        # The page checks its DOM hover again between this sample and click().
        with self.lock:
            self.pending = None
            target = self._target(_mouse_api())
            if target is None:
                return None
            ticket = secrets.token_urlsafe(16)
            self.pending = ticket, target, time.monotonic() + 1
            return ticket

    def click(self, ticket):
        with self.lock:
            if self.pending is None or ticket != self.pending[0]:
                return False
            _, target, expires = self.pending
            self.pending = None
            now = time.monotonic()
            if now > expires or now - self.last_click < 4:
                return False
            user = _mouse_api()
            # SM_SWAPBUTTON selects the primary mouse button on left-handed setups.
            down, up = (0x8, 0x10) if user.GetSystemMetrics(23) else (0x2, 0x4)
            events = (MouseEvent * 2)(MouseEvent(mi=MouseInput(dwFlags=down)), MouseEvent(mi=MouseInput(dwFlags=up)))
            if self._target(user) != target or time.monotonic() >= expires:
                return False
            self.last_click = time.monotonic()
            size = C.sizeof(MouseEvent)
            sent = user.SendInput(2, events, size)
            if sent == 2:
                return True
            if sent == 1:
                user.SendInput(1, C.byref(events[1]), size)
            raise OSError('Windows did not complete the mouse click.')
