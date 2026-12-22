"""Pwn task assembly. Platform tool bindings remain lazy."""

import importlib
import json
import shutil
from pathlib import Path
from typing import Any

from agent.loop import Tool
from agent.tools.files import find_elf
from agent.tools.sandbox import python_tool

from . import agent

from agent.stages import Stage, handoff

DIAGNOSTIC = None
SESSION_TOOL = "send_input"


def accepts_materials(source):
    return source.documents_only


def platform_material_tools(source, root):
    return []


def materials(run):
    if run.source.failed or not (run.source.description.strip() or run.source.attachments):
        run.stop("未提供可阅读的进程运行记录。")
        return
    if run.source.attachments or "\n" in run.source.description:
        run.read("timeline", "日志整理员", "timeline",
            bindings=("pwn-timeline", "kind:recon"))
    run.read("environment", "环境记录员", "environment",
        bindings=("pwn-environment", "kind:expert"), analyst=True)


def validate_input(source):
    if source.failed:
        return "附件下载不完整，不启动交互任务。"
    if not (source.named or source.remote or source.attachments or source.description.strip()):
        return "没有提供任务输入。"


def stages(facts):
    if "send_input" not in facts.available:
        yield Stage("pwn-no-session", "当前任务没有交互通道，仅记录已有材料")
    if facts.recon and not facts.count("send_input"):
        yield handoff("pwn-handoff")
    turns = facts.count("send_input")
    if turns:
        yield Stage("pwn-session", f"本轮交互工具返回 {turns} 次，结束后不重放输入")
    elif "send_input" in facts.available:
        yield Stage("pwn-unused", "本轮没有交互返回记录")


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


def _copy_libc_db(workdir: Path) -> None:
    """Drop the offline libc offset DB (agent/libc_db.py) into a pwn workdir so run_python can
    `import libc_db` to match a leaked address to a libc build without network."""
    try:
        src = Path(__file__).resolve().parents[2] / "libc_db.py"
        shutil.copy2(src, workdir / "libc_db.py")
    except OSError:
        pass


def build(task):
    if task.name:
        challenge = task.fixture()
        process = challenge.make(task.known_flag)
        return agent.pwn_tools(process), agent.SYSTEM_PROMPT, task.prompt(challenge.DESCRIPTION, files=False)

    from agent.tools import pwn_bin
    binary = find_elf(task.workdir)
    tools = [python_tool(task.workdir, allow_network=task.allow_network)]
    system = agent.SYSTEM_PROMPT
    if binary is not None:
        remote = _parse_remote(task.spec.get("remote_service"))
        if remote is None:
            remote = next(filter(None, map(_parse_remote, task.targets)), None)
        _copy_libc_db(task.workdir)
        channel = (pwn_bin.nc_send_input_tool(*remote, task.workdir) if remote
                   else pwn_bin.send_input_tool(binary, workdir=task.workdir))
        tools[:0] = [pwn_bin.disassemble_tool(binary), pwn_bin.run_binary_tool(binary), channel]
        system = agent.REAL_SYSTEM_PROMPT
    return tools, system, task.prompt()


def platform(task):
    _copy_libc_db(task.workdir)
    tools = [python_tool(task.workdir, allow_network=True)]
    return tools + _dynamic_pwn_tools(task.platform, task.workdir), agent.REAL_SYSTEM_PROMPT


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
