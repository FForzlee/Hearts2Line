"""Own the browser worker's process tree and deliver its output without blocking the watchdog."""

from contextlib import contextmanager
import os
from queue import Full, Queue
import signal
import subprocess
from threading import Event, Thread


class WindowsJob:
    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class Limits(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                        ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                        ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                        ("scheduling_class", wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("limits", Limits), ("io_counters", ctypes.c_ulonglong * 6),
                        ("memory_limits", ctypes.c_size_t * 4)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel = kernel
        self.error = lambda: ctypes.WinError(ctypes.get_last_error())
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise self.error()
        limits = ExtendedLimits()
        limits.limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = self.error()
            self.close()
            raise error

    def attach(self, process):
        # Use Popen's open process handle so a recycled PID can never attach another application.
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise self.error()

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


@contextmanager
def collection_worker(command, environment, *, grace=8):
    job = WindowsJob() if os.name == "nt" else None
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if job else {"start_new_session": True}
    try:
        with subprocess.Popen(command, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, encoding="utf-8", **options) as process:
            queue = Queue(maxsize=64)
            stopped = Event()
            reader = None
            attached = False

            def send(value):
                while not stopped.is_set():
                    try:
                        queue.put(value, timeout=.1)
                        break
                    except Full:
                        continue

            def read():
                try:
                    for line in process.stdout:
                        send(line)
                        if stopped.is_set():
                            break
                except (OSError, UnicodeError) as error:
                    send(error)
                finally:
                    send(None)

            try:
                if job:
                    job.attach(process)
                attached = True
                reader = Thread(target=read, daemon=True)
                reader.start()
                # The worker must wait for this line before starting its browser.
                process.stdin.write("start\n")
                process.stdin.flush()
                yield process, queue.get
            finally:
                stopped.set()
                try:
                    process.stdin.close()
                except OSError:
                    pass
                if process.poll() is None:
                    try:
                        process.wait(timeout=grace if attached else 0)
                    except subprocess.TimeoutExpired:
                        if job and attached:
                            job.close()
                        elif attached:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        else:
                            process.kill()
                        process.wait()
                if job:
                    job.close()
                if reader and reader.ident is not None:
                    reader.join(timeout=1)
    finally:
        if job:
            job.close()
