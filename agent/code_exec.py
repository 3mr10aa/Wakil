"""Restricted subprocess code execution — honestly *not* a sandbox (§4.1).

What this does: secret-free restricted environment, isolated interpreter
(``-I``), a fresh temporary working directory that is deleted afterwards,
proxy variables cleared (a network-off *attempt* only), capped output
read incrementally, own process group killed on timeout, and POSIX
resource limits (CPU seconds, address space, file size, open files).
A small bootstrap also disables ``socket`` connects in the child
interpreter; child processes the code spawns do not inherit that patch.

What this does **not** do: OS-level isolation. The code still runs as the
same OS user with that user's file permissions, so it can read anything
the user can read and can open network connections from a subprocess.
That is why execution stays **off by default** (``allow_code_execution``)
and every run needs explicit approval. Never describe this as a sandbox.

Windows guidance for real isolation (not implemented here, needs a
Windows host to verify): run the worker under a dedicated low-privilege
account or an AppContainer profile (``CreateAppContainerProfile`` +
``STARTUPINFOEX`` capability SIDs, no ``internetClient`` capability),
inside a Job Object (``CreateJobObject``/``AssignProcessToJobObject``
with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``, active-process, memory and
CPU-rate limits), with only an explicit temp directory ACL'd to that
identity — or use Windows Sandbox / Hyper-V / a rootless Linux container
with network namespaces. Test known escape cases before enabling
execution for untrusted code.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .redact import clean_env, redact


class CodeExecError(RuntimeError):
    pass


_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY",
               "http_proxy", "https_proxy", "all_proxy", "ftp_proxy")

# Bootstrap: best-effort network-off inside this interpreter, then run the
# user code read from stdin (keeps code out of the process argv).
_BOOTSTRAP = (
    "import socket, sys\n"
    "def _blocked(*a, **k):\n"
    "    raise OSError('network disabled in restricted subprocess')\n"
    "socket.create_connection = _blocked\n"
    "socket.socket.connect = _blocked\n"
    "socket.socket.connect_ex = _blocked\n"
    "_code = sys.stdin.read()\n"
    "exec(compile(_code, '<restricted>', 'exec'), {'__name__': '__main__'})\n"
)


def restricted_env(temp_dir: Path) -> dict:
    """Secret-free env with proxies cleared and HOME/TEMP in the temp dir."""
    env = clean_env()
    for var in _PROXY_VARS:
        env[var] = ""
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    env["HOME"] = str(temp_dir)
    env["TEMP"] = str(temp_dir)
    env["TMP"] = str(temp_dir)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONSTARTUP", None)
    return env


def _posix_limits(timeout: int):
    def apply():
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (timeout + 2, timeout + 5))
        mem = 1024 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        fsize = 50 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    return apply


def _read_capped(stream, cap: int, sink: list) -> None:
    """Read a pipe keeping at most ``cap`` bytes; discard (but drain) rest
    so a chatty child cannot exhaust memory or deadlock on a full pipe."""
    kept = bytearray()
    try:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            if len(kept) < cap:
                kept += chunk[:cap - len(kept)]
    except Exception:
        pass
    sink.append(bytes(kept))


def docker_command(image: str, timeout: int = 30) -> list[str]:
    """Hardened container argv (merged from other model v1.0.0, tightened):
    no network, read-only rootfs, no mounts, dropped caps, non-root,
    memory/CPU/pids caps. Code arrives on stdin, never in argv."""
    return ["docker", "run", "--rm", "-i", "--network", "none",
            "--read-only", "--tmpfs", "/tmp:size=64m",
            "--memory", "512m", "--cpus", "1", "--pids-limit", "128",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", "65534:65534", "-e", "HOME=/tmp",
            image, "python", "-I", "-B", "-c", _BOOTSTRAP]


def run_code(code: str, workdir: Path, timeout: int = 30,
             max_output: int = 12000, sandbox: str = "none",
             docker_image: str = "python:3.12-slim") -> str:
    """Run Python in a restricted subprocess (see module docstring).

    ``workdir`` is only the parent under which a fresh temporary cwd is
    created; the temp dir (and anything the code wrote there) is removed
    when the run ends.
    """
    if not isinstance(code, str) or not code.strip() or len(code) > 100_000:
        raise CodeExecError("الكود فارغ أو أكبر من الحد المسموح.")
    timeout = max(1, min(int(timeout), 120))
    max_output = max(100, min(int(max_output), 100_000))
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix="restricted-", dir=str(workdir)))
    kwargs: dict = {}
    if os.name == "posix":
        kwargs["start_new_session"] = True
        kwargs["preexec_fn"] = _posix_limits(timeout)
    elif os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if sandbox == "docker":
        if not shutil.which("docker"):
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise CodeExecError(
                "code_sandbox=docker لكن Docker غير موجود — التنفيذ مرفوض "
                "(لا رجوع صامت لعملية غير معزولة). ثبّت Docker أو غيّر الإعداد.")
        argv, run_env = docker_command(docker_image, timeout), restricted_env(temp_dir)
    else:
        argv = [sys.executable, "-I", "-B", "-c", _BOOTSTRAP]
        run_env = restricted_env(temp_dir)
    try:
        proc = subprocess.Popen(
            argv, cwd=str(temp_dir),
            env=run_env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
        out_sink: list = []
        err_sink: list = []
        readers = [
            threading.Thread(target=_read_capped,
                             args=(proc.stdout, max_output, out_sink), daemon=True),
            threading.Thread(target=_read_capped,
                             args=(proc.stderr, max_output, err_sink), daemon=True),
        ]
        for reader in readers:
            reader.start()
        try:
            proc.stdin.write(code.encode("utf-8"))
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            for reader in readers:
                reader.join(timeout=2)
            for stream in (proc.stdout, proc.stderr):
                try:
                    stream.close()
                except Exception:
                    pass
            raise CodeExecError(
                f"تنفيذ الكود تجاوز {timeout} ثانية وتم إيقافه وكل عملياته الفرعية.")
        for reader in readers:
            reader.join(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except Exception:
                pass
        out = (out_sink[0] if out_sink else b"").decode("utf-8", "replace")
        err = (err_sink[0] if err_sink else b"").decode("utf-8", "replace")
        text = out + (("\n[stderr]\n" + err) if err else "")
        return redact(f"exit={proc.returncode}\n{text[:max_output]}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# Honest name; run_code kept as the original entry point.
run_restricted = run_code


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=10)
            return
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass
