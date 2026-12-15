"""A sandboxed Python execution tool, shared by every challenge category.

The model often needs real computation: encoding, hashing, signing a forged token,
brute-forcing a weak secret, breaking a cipher. This runs its code in an isolated
subprocess:

- a fresh temp directory as cwd and HOME (relative file I/O stays contained);
- `python3 -I` so ambient environment and user site-packages are ignored (the venv's
  own packages remain importable);
- no network: on macOS via `sandbox-exec (deny network*)`, on Linux via a private
  network namespace when `unshare -n` is permitted;
- CPU-time and file-size rlimits plus a wall-clock timeout.

The venv interpreter is reused, so libraries installed for a category (pycryptodome,
sympy, ...) are available inside the sandbox.
"""

import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

try:
    import resource  # POSIX only; absent on Windows.
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]

DEFAULT_TIMEOUT = 20
MAX_OUTPUT_CHARS = 20_000
CPU_SECONDS = 15
MAX_FILE_BYTES = 10 * 1024 * 1024


def _set_limits() -> None:
    if resource is None:  # Windows: no rlimits.
        return
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))
    # RLIMIT_AS is skipped on macOS: Python reserves large address space up front and
    # a cap there crashes the interpreter on startup rather than the runaway code.
    if platform.system() == "Linux":
        two_gb = 2 * 1024 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (two_gb, two_gb))


def _wrap_no_network(command: list[str], allow_network: bool = False) -> list[str]:
    # Real platform challenges (打题) legitimately need the network — e.g. libc.rip /
    # libcdb online libc identification — so the caller may opt out of the network block.
    # Benchmark (hermetic) challenges keep it fully blocked to stop answer-lookup cheating.
    if allow_network:
        return command
    system = platform.system()
    if system == "Darwin" and shutil.which("sandbox-exec"):
        # Allow everything the interpreter needs, but deny all networking.
        return ["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)", *command]
    if system == "Linux" and shutil.which("unshare"):
        # Best effort: a private net namespace has no route out. Needs user namespaces;
        # if unprivileged, this fails fast and the caller sees the error.
        return ["unshare", "--net", "--", *command]
    # Windows: no sandbox-exec/unshare equivalent here. The hermetic challenges don't
    # touch real network, so this is an acceptable gap; run reverse / pwn-real under
    # WSL2 for real isolation.
    return command


# Include the venv bin (checksec / pwn / ROPgadget / readelf.py / libcdb / asm ...) plus the
# common homebrew paths so sandboxed code can subprocess tools like php/objdump. `sys.executable`
# is the venv interpreter, so its parent IS the venv bin dir — do NOT .resolve() it here, because
# the bin symlinks point out to the homebrew Python and resolve() would lose the venv scripts.
_SANDBOX_ENV = {
    "PATH": os.pathsep.join([
        str(Path(sys.executable).parent),
        "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin",
    ]),
    "LC_ALL": "C.UTF-8",
    "LANG": "C.UTF-8",
}


def _sandbox_env(workdir: Path) -> dict[str, str]:
    if platform.system() == "Windows":
        # Windows needs its inherited environment (SystemRoot, PATH, COMSPEC, ...) for the
        # interpreter and any subprocess the model's code spawns. Keep it, but strip the
        # project's secret keys so sandboxed code can't read them.
        env = dict(os.environ)
        for key in list(env):
            upper = key.upper()
            if "API_KEY" in upper or upper.startswith(("CTF2_", "CTF_")):
                env.pop(key, None)
        env["HOME"] = str(workdir)
        env["TMPDIR"] = str(workdir)
        return env
    return {**_SANDBOX_ENV, "HOME": str(workdir), "TMPDIR": str(workdir)}


def _format_output(proc: subprocess.CompletedProcess[str]) -> str:
    out = proc.stdout
    if proc.stderr:
        out += ("\n" if out else "") + "[stderr]\n" + proc.stderr
    if len(out) > MAX_OUTPUT_CHARS:
        out = out[:MAX_OUTPUT_CHARS] + f"\n[truncated, {len(out)} chars]"
    return f"[exit {proc.returncode}]\n{out}" if out.strip() else f"[exit {proc.returncode}, no output]"


def _execute(command: list[str], workdir: Path, timeout: int,
             stdin: str | None = None) -> str:
    """Run one sandboxed command and render its result as text. With `stdin=None` the
    child inherits our stdin (matching a bare `subprocess.run`)."""
    kwargs: dict = {}
    if resource is not None:  # preexec_fn is POSIX-only.
        kwargs["preexec_fn"] = _set_limits
    if stdin is not None:
        kwargs["input"] = stdin
    try:
        proc = subprocess.run(
            command,
            cwd=workdir,
            env=_sandbox_env(workdir),
            capture_output=True,
            text=True,
            timeout=timeout,
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        return f"[timed out after {timeout}s]"
    except Exception as error:  # sandbox wrapper missing/unusable, etc.
        return f"[could not run: {error}]"
    return _format_output(proc)


def run_python(code: str, timeout: int = DEFAULT_TIMEOUT, workdir: Path | None = None,
               allow_network: bool = False) -> str:
    """Run `code` in the sandbox. By default each call gets a fresh ephemeral temp dir;
    pass a `workdir` to run inside a persistent directory instead, so the code can read
    files a challenge placed there and keep state across calls (for large artifacts).
    `allow_network=True` drops the network block (real platform challenges)."""
    fresh = workdir is None
    if fresh:
        workdir = Path(tempfile.mkdtemp(prefix="ctf-sbx-"))
    script = workdir / f"snippet_{uuid4().hex[:8]}.py"
    # `python -I` drops the script dir from sys.path, so helper modules the task placed in
    # the workdir (e.g. libc_db for pwn) wouldn't be importable. Put the workdir back on
    # sys.path — appended (not front) so it can never shadow stdlib/venv modules.
    script.write_text("import sys\nsys.path.append('.')\n" + code)
    try:
        return _execute(
            _wrap_no_network([sys.executable, "-I", str(script)], allow_network),
            workdir, timeout,
        )
    finally:
        script.unlink(missing_ok=True)
        if fresh:
            shutil.rmtree(workdir, ignore_errors=True)


def run_command(argv: list[str], stdin: str = "", timeout: int = DEFAULT_TIMEOUT,
                allow_network: bool = False) -> str:
    """Run an arbitrary command (e.g. a compiled challenge binary) in the same sandbox
    run_python uses: no network, CPU/file rlimits, a wall-clock timeout, and an ephemeral
    temp cwd/HOME. `stdin` is fed to the process; stdout/stderr/exit code come back as text.
    Used by the reverse category to run a crackme binary."""
    workdir = Path(tempfile.mkdtemp(prefix="ctf-sbx-"))
    try:
        return _execute(
            _wrap_no_network([str(a) for a in argv], allow_network),
            workdir, timeout, stdin=stdin,
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
