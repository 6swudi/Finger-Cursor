# -*- coding: utf-8 -*-
"""Create the Start Menu shortcut 「指·标.lnk」 (Windows, pure ctypes, no extra deps).

    ..\\.py312-embed\\python.exe create_shortcut.py          # local dev copy
    python\\python.exe create_shortcut.py                    # portable/share copy
    create_shortcut.py --remove                             # delete the shortcut

The shortcut points at pythonw.exe + finger_cursor.py and uses zhibiao.ico.
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import POINTER, Structure, byref, c_long, c_void_p, c_wchar_p
from ctypes import wintypes as wt

HERE = os.path.dirname(os.path.abspath(__file__))
SHORTCUT_NAME = "指·标.lnk"


# ── minimal COM plumbing (IShellLinkW + IPersistFile) ───────────────────────

class GUID(Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(d1, d2, d3, tail):
    return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*tail))


CLSID_SHELL_LINK = _guid(0x00021401, 0, 0, (0xC0, 0, 0, 0, 0, 0, 0, 0x46))
IID_ISHELL_LINK_W = _guid(0x000214F9, 0, 0, (0xC0, 0, 0, 0, 0, 0, 0, 0x46))
IID_IPERSIST_FILE = _guid(0x0000010B, 0, 0, (0xC0, 0, 0, 0, 0, 0, 0, 0x46))
CLSCTX_INPROC_SERVER = 1

# vtable slots (IUnknown = 0..2)
GET_PATH, GET_ARGS = 3, 10
SET_DESC, SET_WORKDIR, SET_ARGS, SET_ICON_LOC, SET_PATH = 7, 9, 11, 17, 20
QUERY_INTERFACE = 0
PERSIST_SAVE = 6
PERSIST_LOAD = 5

_ole32 = ctypes.windll.ole32
_ole32.CoInitialize.argtypes = [c_void_p]
_ole32.CoInitialize.restype = c_long
_ole32.CoCreateInstance.argtypes = [POINTER(GUID), c_void_p, wt.DWORD, POINTER(GUID), POINTER(c_void_p)]
_ole32.CoCreateInstance.restype = c_long


def _call(obj: c_void_p, slot: int, *argtypes):
    """Return a function pointer for vtable slot `slot` of COM object `obj`."""
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(c_long, c_void_p, *argtypes)
    return proto(vtable[slot])


def _new_shell_link() -> c_void_p:
    hr_init = _ole32.CoInitialize(None)   # 0 / 1 = ok, 0x80010106 = already initialised
    if hr_init not in (0, 1) and (hr_init & 0xFFFFFFFF) != 0x80010106:
        raise OSError(f"CoInitialize failed: 0x{hr_init & 0xFFFFFFFF:08X}")
    link = c_void_p()
    hr = _ole32.CoCreateInstance(byref(CLSID_SHELL_LINK), None, CLSCTX_INPROC_SERVER,
                                 byref(IID_ISHELL_LINK_W), byref(link))
    if hr != 0 or not link.value:
        raise OSError(f"CoCreateInstance(ShellLink) failed: 0x{hr & 0xFFFFFFFF:08X}")
    return link


def create_lnk(lnk_path: str, target: str, args: str = "", workdir: str = "",
               icon: str = "", desc: str = "") -> None:
    """Write a .lnk file pointing at `target` with `args`."""
    link = _new_shell_link()
    try:
        _call(link, SET_PATH, wt.LPCWSTR)(link, target)
        _call(link, SET_ARGS, wt.LPCWSTR)(link, args)
        _call(link, SET_WORKDIR, wt.LPCWSTR)(link, workdir or os.path.dirname(target))
        if desc:
            _call(link, SET_DESC, wt.LPCWSTR)(link, desc)
        if icon:
            _call(link, SET_ICON_LOC, wt.LPCWSTR, ctypes.c_int)(link, icon, 0)
        persist = c_void_p()
        hr = _call(link, QUERY_INTERFACE, POINTER(GUID), POINTER(c_void_p))(
            link, byref(IID_IPERSIST_FILE), byref(persist))
        if hr != 0 or not persist.value:
            raise OSError(f"QueryInterface(IPersistFile) failed: 0x{hr & 0xFFFFFFFF:08X}")
        try:
            hr = _call(persist, PERSIST_SAVE, wt.LPCWSTR, wt.BOOL)(persist, lnk_path, True)
            if hr != 0:
                raise OSError(f"IPersistFile::Save failed: 0x{hr & 0xFFFFFFFF:08X}")
        finally:
            _call(persist, 2)(persist)  # Release
    finally:
        _call(link, 2)(link)            # Release


def read_lnk(lnk_path: str) -> tuple[str, str]:
    """Return (target, args) stored in a .lnk file."""
    link = _new_shell_link()
    try:
        persist = c_void_p()
        hr = _call(link, QUERY_INTERFACE, POINTER(GUID), POINTER(c_void_p))(
            link, byref(IID_IPERSIST_FILE), byref(persist))
        if hr != 0:
            raise OSError(f"QueryInterface failed: 0x{hr & 0xFFFFFFFF:08X}")
        try:
            hr = _call(persist, PERSIST_LOAD, wt.LPCWSTR, wt.DWORD)(persist, lnk_path, 0)
            if hr != 0:
                raise OSError(f"IPersistFile::Load failed: 0x{hr & 0xFFFFFFFF:08X}")
        finally:
            _call(persist, 2)(persist)
        buf = ctypes.create_unicode_buffer(1024)
        _call(link, GET_ARGS, wt.LPWSTR, ctypes.c_int)(link, buf, len(buf))
        args = buf.value
        _call(link, GET_PATH, wt.LPWSTR, ctypes.c_int, c_void_p, wt.DWORD)(link, buf, len(buf), None, 0)
        return buf.value, args
    finally:
        _call(link, 2)(link)


# ── app-specific bits ────────────────────────────────────────────────────────

def find_pythonw() -> str:
    """pythonw.exe of the bundled runtime (portable/ or ..\\.py312-embed/)."""
    candidates = [
        os.path.join(HERE, "python", "pythonw.exe"),
        os.path.join(HERE, "..", ".py312-embed", "pythonw.exe"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return os.path.abspath(c)
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if os.path.isfile(exe):
        return exe
    raise SystemExit("pythonw.exe not found (portable python/ or ..\\.py312-embed/)")


def start_menu_lnk() -> str:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise SystemExit("APPDATA is not set")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", SHORTCUT_NAME)


def main() -> int:
    lnk = start_menu_lnk()
    if "--remove" in sys.argv:
        if os.path.exists(lnk):
            os.remove(lnk)
            print("removed", lnk)
        else:
            print("not found", lnk)
        return 0

    app = os.path.join(HERE, "finger_cursor.py")
    icon = os.path.join(HERE, "zhibiao.ico")
    pythonw = find_pythonw()
    create_lnk(lnk, pythonw, f'"{app}"', HERE, icon if os.path.isfile(icon) else "", "指·标 - 隔空手势鼠标")
    target, args = read_lnk(lnk)
    print("created:", lnk)
    print("  target :", target)
    print("  args   :", args)
    print("  workdir:", HERE)
    print("  icon   :", icon if os.path.isfile(icon) else "(none)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
