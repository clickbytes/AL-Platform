"""Start a gated child inside an exclusive, kill-on-close Windows job."""

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import time


class BasicLimits(ctypes.Structure):
    _fields_ = [
        ("ProcessTime", ctypes.c_int64), ("JobTime", ctypes.c_int64), ("Flags", wintypes.DWORD),
        ("MinWorkingSet", ctypes.c_size_t), ("MaxWorkingSet", ctypes.c_size_t), ("Active", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("Priority", wintypes.DWORD), ("Scheduling", wintypes.DWORD),
    ]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [("Basic", BasicLimits), ("IO", ctypes.c_uint64 * 6), ("Memory", ctypes.c_size_t * 4)]


class Accounting(ctypes.Structure):
    _fields_ = [("Times", ctypes.c_int64 * 4), ("PageFaults", wintypes.DWORD),
                ("Total", wintypes.DWORD), ("Active", wintypes.DWORD), ("Terminated", wintypes.DWORD)]


GATE = """import subprocess, sys
if sys.stdin.buffer.read(1) != b'1':
    raise SystemExit(125)
raise SystemExit(subprocess.run(sys.argv[1:], stdin=subprocess.DEVNULL).returncode)
"""


def run(command, cwd, environment, timeout=70):
    if os.name != "nt":
        raise RuntimeError("The VM probe requires Windows process containment")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                 wintypes.DWORD, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    controller = None
    admitted = False
    try:
        limits = ExtendedLimits()
        limits.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        # Only the small Python controller exists until its job admission succeeds.
        # If initialization fails, EOF on stdin prevents the requested program from starting.
        controller = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", GATE, *command],
                                      cwd=cwd, env=environment, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        if not kernel.AssignProcessToJobObject(job, int(controller._handle)):
            raise ctypes.WinError(ctypes.get_last_error())
        admitted = True
        controller.stdin.write(b"1")
        controller.stdin.close()
        return controller.wait(timeout=timeout)
    finally:
        if controller and not controller.stdin.closed:
            controller.stdin.close()
        try:
            if admitted:
                # The desktop may exit before its private session host releases DLL and executable handles.
                if not kernel.TerminateJobObject(job, 1):
                    raise ctypes.WinError(ctypes.get_last_error())
                counts = Accounting()
                deadline = time.monotonic() + 5
                while True:
                    if not kernel.QueryInformationJobObject(job, 1, ctypes.byref(counts), ctypes.sizeof(counts), None):
                        raise ctypes.WinError(ctypes.get_last_error())
                    if counts.Active == 0:
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError("The private job still has live processes")
                    time.sleep(.025)
        finally:
            kernel.CloseHandle(job)
            if controller:
                controller.wait(timeout=5)
