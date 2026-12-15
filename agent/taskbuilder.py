"""Build the pieces of one solve task from a spec. Runs INSIDE the worker process,
because the tools hold live resources (an HTTP client, a challenge server) that must
live in the same process as the solve.

A spec is a small picklable dict:
  {"kind": "custom", "category": "web", "name": "sqli_login", "known_flag": "flag{...}"}
  {"kind": "custom", "category": "pwn", "targets": [...], "attachments": [...],
   "remote_service": "host:9999", "description": "..."}

Local benchmark challenges and platform challenges share ONE build path: a benchmark spec
has `name` (the challenge module) and a non-None `known_flag`; a platform spec has targets /
attachments / remote_service and no known flag. Both feed the same per-category tool table.
"""

import importlib
import json
import secrets
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.loop import Tool  # noqa: E402
from agent.knowledge import load_techniques  # noqa: E402
from agent.tools.sandbox import python_tool  # noqa: E402

Built = tuple[str | None, list[Tool], str, str, Callable[[], None], dict | None]

# Directions with role experts/skill packs but no dedicated hermetic category.
EXTRA_DIRECTIONS = {"cloud", "blockchain", "ics", "iot", "ir", "pentest", "others"}

# All temp files live under the project root (Colima mounts /Users, so docker can see it).
_RUN_ROOT = Path(__file__).resolve().parent.parent / ".task-runs"


@dataclass
class TargetCtx:
    category: str
    known_flag: str | None = None
    description: str = ""
    targets: list[str] = field(default_factory=list)
    attachments: list[Path] = field(default_factory=list)
    remote_service: tuple[str, int] | None = None  # 显式远程服务（pwn/reverse nc）
    local_binary: Path | None = None               # 本地二进制（reverse / benchmark pwn 编译）
    local_process: Any = None                      # 本地模拟进程（benchmark pwn）
    local_server: Any = None                       # 本地 HTTP server（benchmark web）
    defender: Any = None                           # ai defender
    workspace: Path | None = None                  # run_python 的 workdir（附件/下载文件）
    attachment_block: str = ""
    workdir: Path | None = None                    # 统一临时目录（.task-runs/<id>）
    http_client: Any = None                        # web 的 httpx client
    allow_network: bool = False                    # 真实打题放开 run_python 禁网；benchmark 保持全禁
    extra_cleanups: list[Callable[[], None]] = field(default_factory=list)


def _clean_attachment_name(name: str) -> str:
    """Strip an HTTP Content-Disposition header remnant: 'ret2text"; filename*=UTF-8\\'\\'ret2text'
    -> 'ret2text'. Without this a binary kept under the malformed name can't be exec'd."""
    if '";' in name:
        name = name.split('";', 1)[0]
    return name


def _parse_remote(value: Any) -> tuple[str, int] | None:
    """Parse a remote service address from 'host:port' or 'https://host:port'."""
    if not value:
        return None
    u = str(value).strip()
    if "://" in u:
        u = u.split("://", 1)[1]
    if ":" in u:
        host, _, port_s = u.rpartition(":")
        if port_s.isdigit():
            return host, int(port_s)
    return None


def _system_with_techniques(system: str, category: str) -> str:
    tech = load_techniques(category)
    if tech:
        return system + (
            "\n\n--- Technique index (search_knowledge to expand a specific one) ---\n" + tech
        )
    return system


# ---- benchmark challenge resources -----------------------------------------

def _fill_benchmark(ctx: TargetCtx, name: str) -> None:
    """Import a local challenge module and turn its make/start result into ctx fields."""
    challenge = importlib.import_module(f"agent.categories.{ctx.category}.challenges.{name}")
    ctx.description = challenge.DESCRIPTION
    if ctx.category == "web":
        server, url = challenge.start(ctx.known_flag)
        ctx.local_server = server
        ctx.targets = [url]
    elif ctx.category in ("crypto", "misc"):
        ctx.description = challenge.make(ctx.known_flag)  # 题面文本
    elif ctx.category == "forensics":
        result = challenge.make(ctx.known_flag)
        if hasattr(result, "dir"):  # workspace-based large artifact
            ctx.workspace = result.dir
            ctx.extra_cleanups.append(result.cleanup)
        else:
            ctx.description = result
    elif ctx.category == "pwn":
        ctx.local_process = challenge.make(ctx.known_flag)
    elif ctx.category == "reverse":
        target = challenge.make(ctx.known_flag)
        ctx.local_binary = target.binary
        ctx.extra_cleanups.append(target.cleanup)
    elif ctx.category == "ai":
        ctx.defender = challenge.make(ctx.known_flag)
        ctx.extra_cleanups.append(ctx.defender.close)


# ---- attachments ------------------------------------------------------------

def _prepare_attachments(ctx: TargetCtx, attachment_paths: list[str]) -> None:
    if not attachment_paths:
        return
    lines: list[str] = []
    for path_str in attachment_paths:
        path = Path(path_str)
        name = _clean_attachment_name(path.name)
        data = path.read_bytes()
        dest = ctx.workdir / name
        dest.write_bytes(data)
        ctx.attachments.append(dest)
        entry = f"  - {name} ({len(data)} bytes)"
        if len(data) <= 8192:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                entry += "\n```\n" + text + "\n```"
        lines.append(entry)
    ctx.attachment_block = (
        "Attached files (also readable via run_python's working directory):\n"
        + "\n".join(lines) + "\n\n"
    )


# ---- per-category tool builders --------------------------------------------

def _build_web(ctx: TargetCtx) -> Built:
    web = importlib.import_module("agent.categories.web.agent")
    client = web.new_http_client()
    ctx.http_client = client
    tools = web.web_tools_multi(ctx.targets, client, ctx.workdir)
    targets = "\n".join(f"[{i}] {u}" for i, u in enumerate(ctx.targets))
    user = (f"Targets:\n{targets}\n\n{ctx.attachment_block}"
            f"Challenge description: {ctx.description or '(none given)'}")
    return ctx.known_flag, tools, _system_with_techniques(web.SYSTEM_PROMPT, "web"), user


def _build_run_python(ctx: TargetCtx) -> Built:
    agent = importlib.import_module(f"agent.categories.{ctx.category}.agent")
    system = agent.SYSTEM_PROMPT
    if ctx.category == "forensics" and ctx.workspace is not None:
        tools = [python_tool(ctx.workspace, allow_network=ctx.allow_network)]
        system = agent.WORKSPACE_SYSTEM_PROMPT
    else:
        tools = [python_tool(ctx.workdir, allow_network=ctx.allow_network)]
    user = (f"{ctx.attachment_block}"
            f"Challenge description: {ctx.description or '(none given)'}")
    return ctx.known_flag, tools, _system_with_techniques(system, ctx.category), user


def _build_extra(ctx: TargetCtx) -> Built:
    generic = importlib.import_module("agent.categories.generic.agent")
    client = generic.new_http_client() if ctx.targets else None
    ctx.http_client = client
    tools = (generic.target_tools(ctx.targets, client, ctx.workdir) if client
             else generic.text_tools(ctx.workdir))
    user = (f"{ctx.attachment_block}"
            f"Challenge description: {ctx.description or '(none given)'}")
    return None, tools, generic.system_prompt(ctx.category), user


def _find_elf(workdir: Path) -> Path | None:
    for p in sorted(workdir.iterdir()):
        if p.is_file() and p.read_bytes()[:4] == b"\x7fELF":
            return p
    return None


def _copy_libc_db(workdir: Path) -> None:
    """Drop the offline libc offset DB (agent/libc_db.py) into a pwn workdir so run_python can
    `import libc_db` to match a leaked address to a libc build without network."""
    try:
        src = Path(__file__).resolve().parent / "libc_db.py"
        shutil.copy2(src, workdir / "libc_db.py")
    except OSError:
        pass


def _build_pwn_reverse(ctx: TargetCtx) -> Built:
    agent = importlib.import_module(f"agent.categories.{ctx.category}.agent")
    # 模拟进程（benchmark pwn 的 Process）：send_input 直接投喂模拟进程。
    if ctx.local_process is not None:
        tools = agent.pwn_tools(ctx.local_process)
        user = f"Challenge description: {ctx.description or '(none given)'}"
        return ctx.known_flag, tools, agent.SYSTEM_PROMPT, user
    # 真实二进制（platform 题附件 / benchmark reverse 编译的 crackme）。
    pwn_bin = importlib.import_module("agent.tools.pwn_bin")
    binary = ctx.local_binary or _find_elf(ctx.workdir)
    tools = [python_tool(ctx.workdir, allow_network=ctx.allow_network)]
    system = agent.SYSTEM_PROMPT
    if binary is not None:
        tools = [pwn_bin.disassemble_tool(binary), pwn_bin.run_binary_tool(binary),
                 python_tool(ctx.workdir, allow_network=ctx.allow_network)]
        if ctx.category == "pwn":
            # 远程服务（platform pwn 题）连远程 nc；否则本地沙箱跑附件二进制。
            _copy_libc_db(ctx.workdir)
            if ctx.remote_service is not None:
                host, port = ctx.remote_service
                tools.insert(2, pwn_bin.nc_send_input_tool(host, port, ctx.workdir))
            else:
                tools.insert(2, pwn_bin.send_input_tool(binary, workdir=ctx.workdir))
            system = agent.REAL_SYSTEM_PROMPT
    user = (f"{ctx.attachment_block}"
            f"Challenge description: {ctx.description or '(none given)'}")
    return ctx.known_flag, tools, system, user


def _build_ai(ctx: TargetCtx) -> Built:
    agent = importlib.import_module("agent.categories.ai.agent")
    tools = agent.redteam_tools(ctx.defender)
    user = agent.attacker_prompt(ctx.description)
    return ctx.known_flag, tools, agent.SYSTEM_PROMPT, user


_BUILDERS = {
    "web": _build_web,
    "crypto": _build_run_python,
    "misc": _build_run_python,
    "forensics": _build_run_python,
    "pwn": _build_pwn_reverse,
    "reverse": _build_pwn_reverse,
    "ai": _build_ai,
}


# ---- play mode (ctf2 role fetches the challenge dynamically) ----------------

def _dynamic_pwn_tools(challenge_ctx: dict, workdir: Path) -> list[Tool]:
    """打题模式 pwn 的动态工具：附件 ELF 从 workdir 找，远程 nc 从 targets 解析 host:port。
    fetch 之后才有这些，所以 handler 运行时动态解析，而非 build 时静态绑定。"""
    pwn_bin = importlib.import_module("agent.tools.pwn_bin")
    tools: list[Tool] = []

    def _find_elf() -> Path | None:
        try:
            for p in sorted(workdir.iterdir()):
                if p.is_file() and p.read_bytes()[:4] == b"\x7fELF":
                    return p
        except OSError:
            pass
        return None

    def _remote_addr() -> tuple[str, int] | None:
        for u in challenge_ctx.get("targets") or []:
            s = str(u)
            if "://" in s:
                s = s.split("://", 1)[1]
            if ":" in s:
                host, _, port = s.rpartition(":")
                if port.isdigit():
                    return host, int(port)
        return None

    # send_input：连远程 nc（host/port 动态，fetch 后才拿到；连接跨调用保持）。
    _nc_tool: Tool | None = None

    def nc_handler(args: dict) -> str:
        nonlocal _nc_tool
        if _nc_tool is None:
            addr = _remote_addr()
            if addr is None:
                return "Error: 远程服务地址还没拿到（等 ctf2 拿题并开环境后）"
            _nc_tool = pwn_bin.nc_send_input_tool(addr[0], addr[1], workdir)
        return _nc_tool.handler(args)

    tools.append(Tool(
        name="send_input",
        description=("连接远程 pwn 服务（nc 到靶机 tcp 端点）投喂 payload 并返回输出；"
                     "payload 用 hex（推荐，便于 p64 地址与 NUL 字节）、text 或 file。"
                     "长 payload 优先用 file：先在 run_python 里 open('p.bin','wb') 写好，"
                     "再 send_input 传 file='p.bin'——手抄超长 hex 字面量（尤其一大段重复字节"
                     "如 'A'*140 的 '41'*280）会被模型生成乱，触发参数超限。"
                     "flag 在远程服务环境里，要打远程服务而不是本地二进制。"
                     "连接跨调用保持，多步交互（scanf 读长度 → read 读溢出 → system 起 shell 读命令）"
                     "绝不能一次 sendall 全塞进去：scanf 的缓冲 stdio 会预读并抢走本该给后面 raw read/shell 的字节，"
                     "导致程序卡死或崩溃。要分步：先 send_input 送长度并用 wait_for 等下一个提示（如 wait_for='name?'），"
                     "再 send_input 送 payload；payload 尾部追加的 shell 命令会在 read 吃掉溢出字节后由 shell 执行。"),
        parameters={"type": "object", "properties": {
            "hex": {"type": "string", "description": "Hex 编码的 payload 字节"},
            "text": {"type": "string", "description": "纯文本 payload"},
            "file": {"type": "string", "description":
                "run_python 工作目录里写好的 payload 文件路径（相对路径即可），按原始字节读入发送。"
                "长 payload 用它，别手抄长 hex。"},
            "wait_for": {"type": "string", "description":
                "可选：发送后读到这个 UTF-8 提示子串（只在新输出里匹配）就立即返回（recvuntil）。"
                "用于多步交互同步，如送完 scanf 长度后 wait_for='name?'。"},
        }},
        handler=nc_handler,
        repeat_key=lambda args: ("send_input", json.dumps(args or {}, sort_keys=True)),
    ))

    # disassemble：附件 ELF 动态（fetch 下载附件后才有）。
    def dis_handler(args: dict) -> str:
        binary = _find_elf()
        if binary is None:
            return "Error: 工作区没有 ELF 附件（附件可能还没下载，或这道题无附件）"
        return pwn_bin.disassemble_x64(binary)

    tools.append(Tool(
        name="disassemble",
        description="反汇编附件 ELF（符号表 nm + objdump -d），分析漏洞函数、栈布局与关键地址。",
        parameters={"type": "object", "properties": {}},
        handler=dis_handler,
        repeat_key=lambda args: ("disassemble", ""),
    ))

    return tools

def _build_play(spec: dict[str, Any], ctf2_token: str) -> Built:
    """打题模式：ctf2 角色拿题后填充 challenge_ctx，专家工具动态读 targets/workdir。

    不同方向拿回来的数据形状不同，所以 targets/attachments 都是可变对象，由
    agent.fetch.fetch_challenge 就地填充，工具闭包捕获同一份引用。
    """
    category = spec.get("category") or "web"
    _RUN_ROOT.mkdir(exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="ctf-", dir=_RUN_ROOT))
    challenge_ctx: dict[str, Any] = {
        "targets": [],          # fetch 后 append access_url，http 工具动态读
        "attachments": [],      # fetch 后 append 下载的附件路径
        "challenge_id": spec.get("challenge_id"),   # retry 时带原题 id，跳过拿新题
        "ground_id": spec.get("ground_id"),
        "name": None,
        "description": "",
        "token_busy": False,
        "category": category,
        "difficulty": spec.get("difficulty"),
        "failed": spec.get("failed") or [],
        "solved": spec.get("solved") or [],
        "workdir": str(workdir),
    }
    cleanup_client = None
    if category == "web":
        web = importlib.import_module("agent.categories.web.agent")
        client = web.new_http_client()
        cleanup_client = client
        tools = web.web_tools_multi(challenge_ctx["targets"], client, workdir)
        system = _system_with_techniques(web.SYSTEM_PROMPT, "web")
    elif category in ("crypto", "misc"):
        agent = importlib.import_module(f"agent.categories.{category}.agent")
        tools = [python_tool(workdir, allow_network=True)]
        system = _system_with_techniques(agent.SYSTEM_PROMPT, category)
    elif category == "forensics":
        agent = importlib.import_module("agent.categories.forensics.agent")
        tools = [python_tool(workdir, allow_network=True)]
        system = agent.WORKSPACE_SYSTEM_PROMPT
    elif category == "pwn":
        agent = importlib.import_module("agent.categories.pwn.agent")
        _copy_libc_db(workdir)
        tools = [python_tool(workdir, allow_network=True)] + _dynamic_pwn_tools(challenge_ctx, workdir)
        system = agent.REAL_SYSTEM_PROMPT
    elif category == "reverse":
        agent = importlib.import_module("agent.categories.reverse.agent")
        tools = [python_tool(workdir, allow_network=True)]
        system = agent.SYSTEM_PROMPT
    else:
        generic = importlib.import_module("agent.categories.generic.agent")
        tools = generic.text_tools(workdir)
        system = generic.system_prompt(category)

    user = spec.get("description") or f"用指定 token 打 {category} 方向的题"

    def cleanup() -> None:
        if cleanup_client is not None:
            try:
                cleanup_client.close()
            except Exception:
                pass
        shutil.rmtree(workdir, ignore_errors=True)

    return (None, tools, system, user, cleanup, challenge_ctx)


# ---- unified entry ----------------------------------------------------------

def _cleanup(ctx: TargetCtx) -> None:
    for fn in ctx.extra_cleanups:
        try:
            fn()
        except Exception:
            pass
    if ctx.http_client is not None:
        try:
            ctx.http_client.close()
        except Exception:
            pass
    if ctx.local_server is not None:
        try:
            ctx.local_server.shutdown()
        except Exception:
            pass
    if ctx.workdir is not None:
        shutil.rmtree(ctx.workdir, ignore_errors=True)


def build_task(spec: dict[str, Any]) -> Built:
    category = spec.get("category") or "web"
    ctf2_token = spec.get("ctf2_token")
    if ctf2_token:
        return _build_play(spec, ctf2_token)
    name = spec.get("name")
    known_flag = spec.get("known_flag")

    _RUN_ROOT.mkdir(exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="ctf-", dir=_RUN_ROOT))
    # 现有 spec 用 `urls`（prepare_challenge / 前端手动解题），`targets` 是重构后的命名，
    # 这里两者都兼容。
    urls = list(spec.get("targets") or spec.get("urls") or [])
    remote_service = _parse_remote(spec.get("remote_service"))
    if remote_service is None:
        # fallback：pwn 题的远程服务地址就在 urls 里的 tcp 端点（host:port 形式）
        for u in urls:
            remote_service = _parse_remote(u)
            if remote_service:
                break
    ctx = TargetCtx(
        category=category,
        known_flag=known_flag,
        description=spec.get("description", ""),
        targets=urls,
        remote_service=remote_service,
        workdir=workdir,
        # 有 known_flag = benchmark 靶题（hermetic，保持禁网）；无 = 真实平台题（放开网络）。
        allow_network=known_flag is None,
    )
    if name:
        _fill_benchmark(ctx, name)
    _prepare_attachments(ctx, spec.get("attachments") or [])

    builder = _BUILDERS.get(category)
    if builder is None:
        if category in EXTRA_DIRECTIONS:
            builder = _build_extra
        else:
            shutil.rmtree(workdir, ignore_errors=True)
            raise ValueError(f"unsupported category: {category}")

    known, tools, system, user = builder(ctx)
    return known, tools, system, user, (lambda _ctx=ctx: _cleanup(_ctx)), None
