import os
import subprocess
import threading


class ProcessTracker:
    def __init__(self):
        self._active_process = None
        self._lock = threading.Lock()

    def set(self, process) -> None:
        with self._lock:
            self._active_process = process

    def clear(self, process) -> None:
        with self._lock:
            if self._active_process is process:
                self._active_process = None

    def current(self):
        with self._lock:
            return self._active_process

    def terminate(self) -> None:
        process = self.current()
        if process is None:
            return
        try:
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            check=False,
                        )
                    process.wait(timeout=5)
        except Exception:
            pass

    def run(self, args, should_cancel, cancellation_exception_factory, **kwargs):
        on_wait = kwargs.pop("on_wait", None)
        process = subprocess.Popen(args, **kwargs)
        self.set(process)
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=0.2)
                    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
                except subprocess.TimeoutExpired:
                    if should_cancel():
                        self.terminate()
                        process.communicate()
                        raise cancellation_exception_factory()
                    if on_wait is not None:
                        try:
                            on_wait(process)
                        except Exception:
                            pass
        finally:
            self.clear(process)
