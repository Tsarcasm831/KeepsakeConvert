"""Start processes that cannot reach the user's files.

Conversions read files from strangers with millions of lines of C++ code, so a
flaw there must expose one document, not the whole account. There are two kinds
of cage, both with limited memory and no survivors:

* container: a Windows AppContainer. No network and no files but its own.
* limited: for LibreOffice, which cannot start in a container. The account is
  switched off in its token, so the user's files are closed to it, and it runs at
  low integrity, so it cannot change anything outside its folder. Windows offers no
  way to take the network from it without administrator rights. What is left: a
  document that takes over LibreOffice could send itself out, but not other files.
"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import shutil
import stat
import subprocess
import threading
import time
import winreg
from contextlib import contextmanager
from contextvars import ContextVar
from ctypes import wintypes as w
from functools import lru_cache
from pathlib import Path

NAME = "KeepsakeConvert.Worker"
MEMORY = 6 * 1024 ** 3
PROCESSES = 60

# Set by whoever starts a conversion, to be able to stop it halfway.
cancelled: ContextVar[threading.Event | None] = ContextVar("cancelled", default=None)

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_userenv = ctypes.WinDLL("userenv", use_last_error=True)
_advapi = ctypes.WinDLL("advapi32", use_last_error=True)
_user = ctypes.WinDLL("user32", use_last_error=True)


class _StartupInfo(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                ("x", w.DWORD), ("y", w.DWORD), ("xsize", w.DWORD), ("ysize", w.DWORD), ("xchars", w.DWORD),
                ("ychars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD), ("show", w.WORD), ("cb2", w.WORD),
                ("reserved2", ctypes.c_void_p), ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE),
                ("attributes", ctypes.c_void_p)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class _Capabilities(ctypes.Structure):
    _fields_ = [("sid", ctypes.c_void_p), ("capabilities", ctypes.c_void_p), ("count", w.DWORD), ("reserved", w.DWORD)]


class _JobLimits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", w.DWORD),
                ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", w.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD),
                ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]


_user.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p]
_user.CreateDesktopW.restype = w.HANDLE
_kernel.CreateJobObjectW.restype = w.HANDLE
_kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
_kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
_kernel.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
_kernel.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
_kernel.CreateMutexW.restype = w.HANDLE
_kernel.ReleaseMutex.argtypes = [w.HANDLE]
_kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
_kernel.ResumeThread.argtypes = [w.HANDLE]
_kernel.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
_kernel.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
_kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
_kernel.WaitForSingleObject.restype = w.DWORD
_kernel.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
_kernel.CloseHandle.argtypes = [w.HANDLE]
_kernel.LocalFree.argtypes = [ctypes.c_void_p]
_kernel.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]
_kernel.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
                                              ctypes.c_void_p, ctypes.c_void_p]
_kernel.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD, ctypes.c_void_p,
                                   w.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_ProcessInfo)]
_userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
_userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
_userenv.CreateAppContainerProfile.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p, w.DWORD,
                                               ctypes.POINTER(ctypes.c_void_p)]
_userenv.CreateAppContainerProfile.restype = ctypes.c_long
_advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.LPWSTR)]
_advapi.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
_advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
_advapi.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
_advapi.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
_advapi.SetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
_advapi.CreateRestrictedToken.argtypes = [w.HANDLE, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.c_void_p, w.DWORD,
                                          ctypes.c_void_p, ctypes.POINTER(w.HANDLE)]
_advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(ctypes.c_void_p),
                                                                         ctypes.c_void_p]
_advapi.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.BOOL), ctypes.POINTER(ctypes.c_void_p),
                                              ctypes.POINTER(w.BOOL)]
_advapi.CreateProcessAsUserW.argtypes = [w.HANDLE, *_kernel.CreateProcessW.argtypes]
_kernel.GetCurrentProcess.restype = w.HANDLE


class _SidAttributes(ctypes.Structure):
    _fields_ = [("sid", ctypes.c_void_p), ("attributes", w.DWORD)]


def _check(result):
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


def _text(sid) -> str:
    text = w.LPWSTR()
    _check(_advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)))
    return text.value


def _sid(text: str) -> ctypes.c_void_p:
    sid = ctypes.c_void_p()
    _check(_advapi.ConvertStringSidToSidW(text, ctypes.byref(sid)))
    return sid


@contextmanager
def _turn():
    """One program at a time, for what may only be set up once on this computer."""
    turn = _check(_kernel.CreateMutexW(None, False, f"Local\\{NAME}"))
    _kernel.WaitForSingleObject(turn, 60_000)
    try:
        yield
    finally:
        _kernel.ReleaseMutex(turn)
        _kernel.CloseHandle(turn)


_REGISTERED = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppContainer\Mappings"


@lru_cache(maxsize=1)
def _container() -> ctypes.c_void_p:
    sid = ctypes.c_void_p()
    if _userenv.DeriveAppContainerSidFromAppContainerName(NAME, ctypes.byref(sid)):
        raise OSError("The protected area for conversions could not be set up.")
    # Two programs registering at once can undo each other, so take turns and only do it when needed.
    with _turn():
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{_REGISTERED}\\{_text(sid)}"))
        except FileNotFoundError:
            made = ctypes.c_void_p()
            if _userenv.CreateAppContainerProfile(NAME, NAME, "Runs document conversions safely", None, 0, ctypes.byref(made)):
                raise OSError("The protected area for conversions could not be set up.") from None
    return sid


def identity() -> str:
    """The container's own account, as used in file permissions."""
    return _text(_container())


@lru_cache(maxsize=1)
def _limited() -> tuple[w.HANDLE, str, str]:
    """A token without the user's own rights, the sign-in session it still belongs to, and the user."""
    token = w.HANDLE()
    _check(_advapi.OpenProcessToken(_kernel.GetCurrentProcess(), 0xF01FF, ctypes.byref(token)))

    def info(kind: int):
        size = w.DWORD()
        _advapi.GetTokenInformation(token, kind, None, 0, ctypes.byref(size))
        data = ctypes.create_string_buffer(size.value)
        _check(_advapi.GetTokenInformation(token, kind, data, size, ctypes.byref(size)))
        return data

    try:
        user, groups = info(1), info(2)
        count = ctypes.cast(groups, ctypes.POINTER(w.DWORD))[0]
        entries = ctypes.cast(ctypes.addressof(groups) + ctypes.sizeof(ctypes.c_void_p), ctypes.POINTER(_SidAttributes))
        session = next(_text(entries[i].sid) for i in range(count) if entries[i].attributes & 0xC0000000 == 0xC0000000)
        person = ctypes.cast(user, ctypes.POINTER(_SidAttributes))[0].sid
        name = _text(person)
        off = (_SidAttributes * 2)(_SidAttributes(person, 0),
                                   _SidAttributes(_sid("S-1-5-32-544"), 0))  # the user, and Administrators
        limited = w.HANDLE()
        _check(_advapi.CreateRestrictedToken(token, 1, 2, off, 0, None, 0, None, ctypes.byref(limited)))
    finally:
        _kernel.CloseHandle(token)
    descriptor, present, acl, default = ctypes.c_void_p(), w.BOOL(), ctypes.c_void_p(), w.BOOL()
    _check(_advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"D:(A;;GA;;;SY)(A;;GA;;;{session})", 1, ctypes.byref(descriptor), None))
    _check(_advapi.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(acl), ctypes.byref(default)))
    _check(_advapi.SetTokenInformation(limited, 6, ctypes.byref(acl), ctypes.sizeof(acl)))
    low = _sid("S-1-16-4096")
    label = _SidAttributes(low, 0x20)
    _check(_advapi.SetTokenInformation(limited, 25, ctypes.byref(label), ctypes.sizeof(label) + _advapi.GetLengthSid(low)))
    return limited, session, name


class _Security(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]


@lru_cache(maxsize=1)
def _desktop() -> str:
    """An invisible desktop for caged programs: they can neither show windows to the user nor reach the user's."""
    name = f"KeepsakeConvert-{os.getpid()}"
    descriptor = ctypes.c_void_p()
    _check(_advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        "D:(A;;0xf01ff;;;IU)(A;;0xf01ff;;;AC)S:(ML;;NW;;;LW)", 1, ctypes.byref(descriptor), None))
    security = _Security(ctypes.sizeof(_Security), descriptor, False)
    _check(_user.CreateDesktopW(name, None, None, 0, 0x10000000, ctypes.byref(security)))  # kept open until the program ends
    return name


def region() -> str:
    """The user's language and region, such as en-US. It decides paper size and how dates look."""
    name = ctypes.create_unicode_buffer(85)
    found = _kernel.GetUserDefaultLocaleName(name, len(name))
    return name.value if found and name.value.replace("-", "").isalnum() else "en-US"


def _icacls(*args: str) -> str:
    tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/icacls.exe"
    done = subprocess.run([str(tool), *args], capture_output=True, text=True, errors="replace",
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if done.returncode:
        raise OSError("Folder permissions could not be set.")
    return done.stdout


_ready = threading.Lock()


def prepare() -> None:
    """Set up both cages once, whichever thread comes first."""
    with _ready:
        _container()
        _limited()
        _desktop()


def share(folder: Path, container: bool = True) -> None:
    """Open one working folder to a cage.

    Each kind gets folders of its own: LibreOffice refuses to start in a folder
    that is also open to a container.
    """
    prepare()
    _, session, user = _limited()
    if container:
        _icacls(str(folder), "/grant", f"*{identity()}:(OI)(CI)(M)", "/q")
    else:
        _icacls(str(folder), "/inheritance:r", "/grant:r", f"*{user}:(OI)(CI)(F)", "*S-1-5-18:(OI)(CI)(F)",
                f"*{session}:(OI)(CI)(M)", "/q")
    _icacls(str(folder), "/setintegritylevel", "(OI)(CI)L", "/q")


_readable: set[Path] = set()
_readable_lock = threading.Lock()


def remove(folder: Path) -> None:
    """Delete a working folder, waiting for programs that are still letting go of it."""
    def unlock(action, path, _error):
        try:  # LibreOffice leaves read-only lock files
            os.chmod(path, stat.S_IWRITE)
            action(path)
        except OSError:
            pass

    for _ in range(20):
        shutil.rmtree(folder, onexc=unlock)
        if not folder.exists():
            return
        time.sleep(0.1)


def let_read(folder: Path) -> None:
    """Let the container read a program folder. The permission stays, so this is quick after the first time."""
    identity()  # it takes a turn of its own
    with _readable_lock:
        if folder in _readable:
            return
        # Files in Program Files are open to containers already.
        if not folder.is_relative_to(os.environ.get("ProgramFiles", r"C:\Program Files")):
            with _turn():  # another program may be halfway through the same folder
                listed = _icacls(str(folder), "/findsid", f"*{identity()}")
                if str(folder).lower() not in listed.lower():
                    _icacls(str(folder), "/grant", f"*{identity()}:(OI)(CI)(RX)", "/q")
        _readable.add(folder)


def environment(home: Path) -> dict[str, str]:
    """A bare environment: nothing from the user's own, which may hold secrets."""
    keep = ("SystemRoot", "SystemDrive", "windir", "ProgramFiles", "ProgramData", "PATHEXT", "ComSpec", "NUMBER_OF_PROCESSORS")
    temp = home / "Packages" / NAME.lower() / "AC" / "Temp"  # where Windows insists a container keeps its files
    temp.mkdir(parents=True, exist_ok=True)
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PATH"] = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")
    env |= dict.fromkeys(("TEMP", "TMP"), str(temp))
    env |= dict.fromkeys(("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOME", "CALIBRE_CONFIG_DIRECTORY"), str(home))
    env |= dict.fromkeys(("http_proxy", "https_proxy", "ftp_proxy", "all_proxy"), "http://127.0.0.1:9")
    return env


def run(command: list[str], folder: Path, home: Path, timeout: float, container: bool = True,
        extra: dict[str, str] | None = None) -> tuple[int | None, str]:
    """Run a caged command. Returns its exit code (None if time ran out) and what it printed."""
    env = environment(home) | (extra or {})
    limits = _JobLimits()
    limits.flags = 0x2000 | 0x200 | 0x8 | 0x400  # end with the job, memory, process count, no crash dialogs
    limits.active, limits.job_memory = PROCESSES, MEMORY
    printed = home / "printed.txt"
    job = _check(_kernel.CreateJobObjectW(None, None))
    info = _ProcessInfo()
    try:
        _check(_kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
        with printed.open("wb") as out, open(os.devnull, "rb") as nothing:
            handles = (w.HANDLE * 2)(msvcrt.get_osfhandle(nothing.fileno()), msvcrt.get_osfhandle(out.fileno()))
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            size = ctypes.c_size_t()
            _kernel.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
            attributes = ctypes.create_string_buffer(size.value)
            _check(_kernel.InitializeProcThreadAttributeList(attributes, 2, 0, ctypes.byref(size)))
            # Hand over these two handles only, never others the program has open.
            _check(_kernel.UpdateProcThreadAttribute(attributes, 0, 0x20002, handles, ctypes.sizeof(handles), None, None))
            if container:
                rights = _Capabilities(sid=_container())  # it gets no capabilities: that is what removes the network
                _check(_kernel.UpdateProcThreadAttribute(attributes, 0, 0x20009, ctypes.byref(rights), ctypes.sizeof(rights),
                                                         None, None))
            start = _StartupInfo(cb=ctypes.sizeof(_StartupInfo), desktop=_desktop(), attributes=ctypes.cast(attributes, ctypes.c_void_p),
                                 flags=0x100, stdin=handles[0], stdout=handles[1], stderr=handles[1])
            block = ctypes.create_unicode_buffer(
                "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda i: i[0].upper())) + "\0")
            flags = 0x80000 | 0x400 | 0x08000000 | 0x4000 | 0x4  # extended info, unicode, no window, low priority, suspended
            details = (command[0], ctypes.create_unicode_buffer(subprocess.list2cmdline(command)), None, None, True, flags,
                       block, str(folder), ctypes.byref(start), ctypes.byref(info))
            if container:
                _check(_kernel.CreateProcessW(*details))
            else:
                _check(_advapi.CreateProcessAsUserW(_limited()[0], *details))
        if not _kernel.AssignProcessToJobObject(job, info.process):
            error = ctypes.WinError(ctypes.get_last_error())
            _kernel.TerminateProcess(info.process, 1)
            raise error
        _kernel.ResumeThread(info.thread)
        ends, stop = time.monotonic() + timeout, cancelled.get()
        while (waiting := _kernel.WaitForSingleObject(info.process, 250)) and time.monotonic() < ends and not (stop and stop.is_set()):
            pass
        if waiting:
            code = None
        else:
            value = w.DWORD()
            _kernel.GetExitCodeProcess(info.process, ctypes.byref(value))
            code = value.value
    finally:
        for handle in (info.thread, info.process):
            if handle:
                _kernel.CloseHandle(handle)
        _kernel.TerminateJobObject(job, 1)
        # Stopping takes a moment, and until it is over the files cannot be deleted.
        counts = (w.DWORD * 12)()  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION; the 11th number is the processes left
        for _ in range(200):
            if not _kernel.QueryInformationJobObject(job, 1, counts, ctypes.sizeof(counts), None) or not counts[10]:
                break
            time.sleep(0.025)
        _kernel.CloseHandle(job)
    return code, printed.read_text(encoding="utf-8", errors="replace")[-20_000:]
