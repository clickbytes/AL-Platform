"""Windows job ownership for the private Android launcher process tree."""

import ctypes as c
from ctypes import wintypes as w
import time


class BasicLimits(c.Structure):
    _fields_ = [("process_time", c.c_longlong), ("job_time", c.c_longlong), ("flags", w.DWORD),
                ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t), ("processes", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class ExtendedLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io", c.c_ulonglong * 6), ("memory", c.c_size_t * 4)]


class Accounting(c.Structure):
    _fields_ = [("time", c.c_longlong * 4), ("faults", w.DWORD), ("total", w.DWORD),
                ("active", w.DWORD), ("terminated", w.DWORD)]


def _api():
    kernel = c.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([w.LPVOID, w.LPCWSTR], w.HANDLE),
        "OpenJobObjectW": ([w.DWORD, w.BOOL, w.LPCWSTR], w.HANDLE),
        "SetInformationJobObject": ([w.HANDLE, c.c_int, w.LPVOID, w.DWORD], w.BOOL),
        "QueryInformationJobObject": ([w.HANDLE, c.c_int, w.LPVOID, w.DWORD, w.LPVOID], w.BOOL),
        "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
        "IsProcessInJob": ([w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)], w.BOOL),
        "TerminateJobObject": ([w.HANDLE, w.UINT], w.BOOL),
        "OpenProcess": ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
        "CloseHandle": ([w.HANDLE], w.BOOL),
        "GetDriveTypeW": ([w.LPCWSTR], w.UINT),
    }
    for name, (args, result) in signatures.items():
        fn = getattr(kernel, name)
        fn.argtypes, fn.restype = args, result
    return kernel


def _checked(value):
    if not value:
        raise c.WinError(c.get_last_error())
    return value


def fixed_drive(root):
    return _api().GetDriveTypeW(root) == 3


class Job:
    def __init__(self, name, *, owner=False):
        self.api = _api()
        c.set_last_error(0)
        self.handle = _checked(self.api.CreateJobObjectW(None, name) if owner else
                               self.api.OpenJobObjectW(0x0004, False, name))
        if owner:
            try:
                if c.get_last_error() == 183:
                    raise RuntimeError("Private emulator job name already exists")
                limits = ExtendedLimits()
                limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                _checked(self.api.SetInformationJobObject(self.handle, 9, c.byref(limits), c.sizeof(limits)))
            except BaseException:
                self.close()
                raise

    def close(self):
        self.api.CloseHandle(self.handle)

    def assign(self, pid):
        process = _checked(self.api.OpenProcess(0x0101, False, pid))  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        try:
            _checked(self.api.AssignProcessToJobObject(self.handle, process))
        finally:
            self.api.CloseHandle(process)

    def owns(self, pid):
        process = self.api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return False
        try:
            member = w.BOOL()
            _checked(self.api.IsProcessInJob(process, self.handle, c.byref(member)))
            return bool(member.value)
        finally:
            self.api.CloseHandle(process)

    def stop(self):
        _checked(self.api.TerminateJobObject(self.handle, 1))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            counts = Accounting()
            _checked(self.api.QueryInformationJobObject(self.handle, 1, c.byref(counts), c.sizeof(counts), None))
            if counts.active == 0:
                return
            time.sleep(0.1)
        raise RuntimeError("Private emulator job still has active processes")
