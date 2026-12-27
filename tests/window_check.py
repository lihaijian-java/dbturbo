"""Observe and close only the GUI launched from our disposable Windows test image.

Hidden launches have no Process.MainWindowHandle. Check the window owned by the
known pythonw.exe, including hidden top-level Qt windows.
"""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import os,re,sys,time
ROOT=Path(__file__).resolve().parents[1]
EXPECTED=Path(sys.executable).resolve().with_name('pythonw.exe')
if not EXPECTED.is_relative_to(ROOT/'build') or not re.fullmatch(r'验收 [0-9a-f]{8}',EXPECTED.relative_to(ROOT/'build').parts[0]):
    raise SystemExit('This check requires a disposable test image')
k=c.WinDLL('kernel32',use_last_error=True)
u=c.WinDLL('user32',use_last_error=True)
callback=c.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
u.EnumWindows.argtypes=[callback,w.LPARAM]
u.GetWindowThreadProcessId.argtypes=[w.HWND,c.POINTER(w.DWORD)]
u.GetWindowTextW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
u.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
u.PostMessageW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM]
u.IsWindowVisible.argtypes=[w.HWND]
k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]
k.OpenProcess.restype=w.HANDLE
k.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,c.POINTER(w.DWORD)]
k.CloseHandle.argtypes=[w.HANDLE]
pid=int(sys.argv[1])
handle=k.OpenProcess(0x1000,False,pid)
path,size=c.create_unicode_buffer(4096),w.DWORD(4096)
if not handle or not k.QueryFullProcessImageNameW(handle,0,path,c.byref(size)) or Path(path.value).resolve()!=EXPECTED:
    raise SystemExit('Unexpected process path')
found=[]
classes=set()
@callback
def visit(hwnd,_):
    owner=w.DWORD()
    u.GetWindowThreadProcessId(hwnd,c.byref(owner))
    if owner.value==pid:
        title=c.create_unicode_buffer(256)
        cls=c.create_unicode_buffer(128)
        u.GetWindowTextW(hwnd,title,256)
        u.GetClassNameW(hwnd,cls,128)
        if cls.value.startswith('Qt') and cls.value.endswith('QWindowIcon'):
            classes.add((cls.value,title.value[:80]))
        # Qt may append the translated application display name to the title.
        if title.value=='DBTurbo · 数据库快传助手' and cls.value.startswith('Qt') and cls.value.endswith('QWindowIcon'):
            found.append(hwnd)
    return True
try:
    end=time.monotonic()+25
    while time.monotonic()<end:
        u.EnumWindows(visit,0)
        if found:break
        time.sleep(.18)
    if len(found)!=1:raise SystemExit('Expected the test window, found '+str(len(found))+' matching. Test classes '+repr(sorted(classes)[:12]))
    owner=w.DWORD()
    u.GetWindowThreadProcessId(found[0],c.byref(owner))
    if owner.value!=pid or not u.PostMessageW(found[0],0x10,0,0):
        raise SystemExit('Test window not closed')
    print('PASS native GUI title and Qt window class detected, ordinary WM_CLOSE sent')
finally:
    k.CloseHandle(handle)
