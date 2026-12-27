"""The only Python entry point, used both by the native launcher and private workers."""
from pathlib import Path
import os, sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import runtime
runtime.start()


def main():
    args=sys.argv[1:]
    if args==['--worker']:
        from engine_bridge import worker
        return worker()
    if len(args)==2 and args[0]=='--update-check':
        if args[1]!=runtime.app_version():
            return 64
        import tempfile
        from diagnostics import application_smoke
        from driver_store import manifest
        # A staged update must create the window without using real profiles.
        with tempfile.TemporaryDirectory() as folder:
            os.environ['LOCALAPPDATA']=folder
            manifest()
            application_smoke()
        return 0
    if args==['--self-test']:
        from diagnostics import self_test
        return self_test()
    if args:
        return 64
    from gui import run
    return run()


if __name__=='__main__':
    try:
        result=main()
    except Exception as exc:
        if not sys.argv[1:]:
            # Bootstrap errors must never echo paths, connection strings or SQL.
            hint='应用启动失败，请核对完整发行包和当前用户的本地目录权限。'
            if runtime.WIN:
                import ctypes
                ctypes.windll.user32.MessageBoxW(None,hint,runtime.WINDOW_TITLE,16)
            elif runtime.MAC:
                import subprocess
                subprocess.run(['/usr/bin/osascript','-e',f'display alert "{runtime.WINDOW_TITLE}" message "{hint}" as critical'])
        if sys.stderr is not None:
            print("Startup error",type(exc).__name__,file=sys.stderr)
        result=1
    sys.exit(result or 0)
