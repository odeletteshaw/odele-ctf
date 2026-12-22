"""Shared compile helper for pwn challenge authors: compile a vulnerable C program into an
x86_64 Linux ELF inside the Colima container, so the agent exploits a REAL binary with a
fixed win address (unlike the arm64 host, Linux honors -no-pie). The agent never imports
this module — it only sees disassemble / run_binary / send_input bound to the binary."""

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

# A slim x86_64 alpine image with gcc/binutils/musl-dev preinstalled (built once).
BUILDER_IMAGE = "pwn-builder:latest"
RUNNER_IMAGE = "alpine:latest"


@dataclass
class PwnTarget:
    """A compiled x86_64 pwn binary plus the flag, which the runner passes in as the FLAG
    environment variable (so the flag is never baked into the binary the agent disassembles)."""

    binary: Path
    workdir: Path
    flag: str

    def env(self) -> dict[str, str]:
        return {"FLAG": self.flag}

    def cleanup(self) -> None:
        shutil.rmtree(self.workdir, ignore_errors=True)


def compile_c(source: str, flag: str, name: str = "pwn") -> PwnTarget:
    """Write C source into a temp dir and compile it into a static x86_64 ELF
    (-O0, -fno-stack-protector, -no-pie, -static) via docker. Static + -no-pie means a
    fixed win/gadget address the agent can read from `nm`/objdump and jump to."""
    if not shutil.which("docker"):
        raise RuntimeError(
            "pwn 真二进制题需要 docker 编译 x86_64 Linux ELF，但未找到 docker；"
            "请安装 Docker Desktop，或在 WSL2 / Linux 下运行。"
        )
    # Colima only mounts /Users (not /var/folders), so the temp dir must live under the
    # project root for `docker -v` to see it.
    run_root = Path(__file__).resolve().parents[3] / ".pwn-runs"
    run_root.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="ctf-pwn-", dir=run_root))
    src = workdir / f"{name}.c"
    src.write_text(source)
    proc = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{workdir}:/work",
         "--platform", "linux/amd64", "-w", "/work", BUILDER_IMAGE,
         "sh", "-c",
         f"gcc -O0 -fno-stack-protector -no-pie -o {name} {name}.c"],
        capture_output=True, text=True, timeout=180,
    )
    if proc.returncode != 0:
        shutil.rmtree(workdir, ignore_errors=True)
        raise RuntimeError(f"compile failed:\n{proc.stderr}")
    return PwnTarget(binary=workdir / name, workdir=workdir, flag=flag)
