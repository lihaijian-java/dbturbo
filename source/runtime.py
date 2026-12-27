"""Bootstrap for the desktop distribution. No pip, JVM lookup or network update."""
from pathlib import Path
import os, sys

BASE=Path(__file__).resolve().parents[1]
LIB=BASE/'lib'
JAVA=BASE/'java'
SCRIPTS=BASE/'scripts'
WIN=sys.platform=='win32'
MAC=sys.platform=='darwin'
ALIAS='desktop'
PRODUCT='DBTurbo'
LOCAL_NAME='数据库快传助手'
WINDOW_TITLE=f'{PRODUCT} · {LOCAL_NAME}'
LATEST_RELEASE='https://github.com/lihaijian-java/dbturbo/releases/latest'
_DLL_HANDLES=[]
_EXCLUDE={'PYTHONPATH','PYTHONHOME','PYTHONSTARTUP','PYTHONINSPECT','JAVA_TOOL_OPTIONS',
          'JDK_JAVA_OPTIONS','_JAVA_OPTIONS','CLASSPATH','OB_RESTORE_PASSWORD','SQLRK_RESTORE_PASSWORD',
          'DYLD_LIBRARY_PATH','DYLD_INSERT_LIBRARIES','QT_PLUGIN_PATH','QT_QPA_PLATFORM_PLUGIN_PATH',
          'QT_QPA_PLATFORM','QT_DEBUG_PLUGINS','QT_QUICK_CONTROLS_STYLE','QML2_IMPORT_PATH',
          'TCL_LIBRARY','TK_LIBRARY','QT_LOGGING_CONF','QT_QPA_GENERIC_PLUGINS','QT_STYLE_OVERRIDE'}


def jvm_path():
    jvm=JAVA/('bin/server/jvm.dll' if WIN else 'lib/server/libjvm.dylib')
    if not jvm.is_file() or jvm.resolve()!=jvm: raise RuntimeError('Bundled JVM missing')
    return jvm


def activate(install=False):
    if sys.version_info[:2]!=(3,11) or sys.maxsize<2**32 or not (WIN or MAC):
        raise RuntimeError('Unsupported packaged runtime')
    if not Path(sys.executable).resolve().is_relative_to(BASE/'python'):
        raise RuntimeError('Use the bundled Python runtime')
    if str(LIB) not in sys.path:
        sys.path.insert(0,str(LIB))
    return LIB


def start():
    if MAC:os.umask(0o077)
    for key in tuple(os.environ):
        if key.upper() in _EXCLUDE:os.environ.pop(key,None)
    if MAC and not os.environ.get('SQLRK_INTERNAL_TEST_WORKER'):
        os.environ['LOCALAPPDATA']=str((Path.home()/'Library/Application Support').resolve())
    if WIN:
        base=Path(os.environ['SystemRoot'])
        os.environ['PATH']=os.pathsep.join(map(str,(BASE/'python',JAVA/'bin',base/'System32',base)))
        for directory in (BASE/'python',JAVA/'bin',JAVA/'bin/server',LIB/'PySide6',LIB/'shiboken6'):
            if directory.is_dir(): _DLL_HANDLES.append(os.add_dll_directory(str(directory)))
    else:
        os.environ['PATH']='/usr/bin:/bin:/usr/sbin:/sbin'
    os.environ['JAVA_HOME']=str(JAVA)
    os.environ['QT_PLUGIN_PATH']=str(LIB/'PySide6'/('plugins' if WIN else 'Qt/plugins'))
    if not os.environ.get('LOCALAPPDATA') or not Path(os.environ['LOCALAPPDATA']).is_absolute():
        raise RuntimeError('No local user profile')
    os.chdir(BASE)
    activate()


def interpreter():
    return BASE/('python/python.exe' if WIN else 'python/bin/python3.11')


def command(*args):
    return [str(interpreter()),'-I','-S','-B','-X','utf8',str(SCRIPTS/'desktop.py'),*args]


def child_flags():
    import subprocess
    return dict(cwd=BASE,creationflags=subprocess.CREATE_NO_WINDOW if WIN else 0)


def private_home():
    # Keep the existing on-disk location for encrypted profiles, checkpoints and drivers.
    return Path(os.environ['LOCALAPPDATA'])/'SqlRestoreKit'


def app_version():
    from build_info import VERSION
    return VERSION
