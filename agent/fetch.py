"""Deterministic challenge fetching for the ctf2 role.

The ctf2 role does NOT free-form the platform calls; instead this function runs the fixed
play loop (whoami → next_challenges → get_practice_challenge → start_environment → download
attachments) and returns a structured challenge_ctx. The team lead plans from it, and the
experts' tools read targets/attachments out of it dynamically — because each direction's
returned data is shaped differently.
"""

import time
from pathlib import Path
from typing import Any

import httpx

from agent.mcp_client import McpError, get_client

# CTF2 平台现有的五个明确打题方向；其余分类统一归到「其它」(others)。
PLAY_CATEGORIES = {"web", "pwn", "crypto", "misc", "reverse"}
OTHER = "others"


def _download(url: str, dest: Path, name: str | None = None) -> str:
    resp = httpx.get(url, follow_redirects=True, timeout=180)
    resp.raise_for_status()
    if not name:
        name = "attachment.bin"
        cd = resp.headers.get("content-disposition", "")
        if "filename=" in cd:
            name = cd.split("filename=", 1)[1].strip('";')
    # 防重名覆盖：同名文件加序号后缀（多附件题不能互相覆盖）。
    name = Path(name).name or "attachment.bin"
    path = dest / name
    if path.exists():
        stem, suffix = path.stem, path.suffix
        i = 1
        while (dest / f"{stem}.{i}{suffix}").exists():
            i += 1
        path = dest / f"{stem}.{i}{suffix}"
    path.write_bytes(resp.content)
    return str(path)


def _with_scheme(u: str) -> str:
    """平台 access_url 常是裸 host:port（无 scheme），而 web 工具（httpx）必须有 scheme。
    tcp-ctf2 端点走 TLS、http-ctf2 走明文 HTTP，据此补 scheme。"""
    u = str(u).strip()
    if not u or "://" in u:
        return u
    if ".tcp-ctf2." in u or u.endswith(":9999"):
        return f"https://{u}"
    return f"http://{u}"


def _tcp_mode_url(u: str) -> str | None:
    """http-ctf2 端点经 OpenResty 代理会覆盖 X-Forwarded-For；tcp-ctf2:9999 直连绕过代理。
    从 http 地址推导出 https 的 tcp 地址（与 backend.autosolve 一致）。"""
    if ".http-ctf2." not in u:
        return None
    host = u.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
    return f"https://{host.replace('http-ctf2', 'tcp-ctf2')}:9999"


def _append_target(ctx: dict[str, Any], u: str) -> None:
    """规范化 URL 并去重追加；http 端点额外补 tcp 直连地址（绕过 XFF 覆盖代理）。"""
    if not u:
        return
    norm = _with_scheme(u)
    for candidate in (norm, _tcp_mode_url(norm)):
        if candidate and candidate not in ctx["targets"]:
            ctx["targets"].append(candidate)


def _fetch_with_client(client, category: str, workdir: Path, ctx: dict[str, Any]) -> dict[str, Any]:
    def call(tool: str, args: dict) -> dict:
        try:
            return client.call(tool, args)
        except McpError as e:
            return {"_error": e.code, "_message": e.message}

    if ctx.get("challenge_id") and ctx.get("ground_id"):
        # retry 原题：跳过 next_challenges，直接用保存的题目 id 重新开环境。
        pass
    else:
        failed = set(ctx.get("failed") or [])
        solved = set(ctx.get("solved") or [])
        nc_args: dict[str, Any] = {"limit": 30, "source": "practice"}
        if category != OTHER:
            nc_args["category"] = category
        if ctx.get("difficulty"):
            nc_args["difficulty"] = ctx["difficulty"]
        nc = call("ctf2_agent_next_challenges", nc_args)
        items = nc.get("items") or []
        if category == OTHER:
            # 「其它」＝五个明确方向之外的分类：不传 category 拉全部，客户端过滤。
            items = [it for it in items
                     if str(it.get("category", "")).lower() not in PLAY_CATEGORIES]
        # 跳过反复失败（卡死/未解）与已解出的题，避免空转/重复解。
        skip = failed | solved
        item = next((it for it in items if it.get("id") not in skip), None)
        if item is None:
            label = "其它" if category == OTHER else category
            ctx["error"] = f"没有 {label} 方向的未解题了（或都在失败/已解黑名单里）"
            return ctx
        ctx["challenge_id"] = item.get("id")
        ctx["ground_id"] = item.get("practice_ground_id")
        ctx["name"] = item.get("name")
        ctx["category"] = item.get("category")

    ch_resp = call("ctf2_get_practice_challenge",
                   {"practice_ground_id": ctx["ground_id"], "challenge_id": ctx["challenge_id"]})
    if ch_resp.get("_error"):
        ctx["error"] = "读取平台题面失败"
        return ctx
    ch = ch_resp.get("challenge", ch_resp)  # 兼容嵌套 {"challenge": {...}} 与平铺
    ctx["description"] = ch.get("description", "")
    ctx["name"] = ch.get("name") or ctx["name"]
    ctx["category"] = ch.get("category") or ctx.get("category")

    # 附件：文件对象通常自带 url/download_url；否则走 get_attachment_url。
    for f in ch.get("files") or []:
        fid = f.get("id")
        url = f.get("url") or f.get("download_url") or f.get("file_url")
        if not url and fid:
            u = call("ctf2_get_attachment_url",
                     {"practice_ground_id": ctx["ground_id"],
                      "challenge_id": ctx["challenge_id"], "file_id": fid})
            url = u.get("url") if isinstance(u, dict) else u
        if not url:
            ctx["attachments"].append("[下载失败] 缺少附件地址")
        if url:
            try:
                fname = (f.get("file") or {}).get("original_name") or None
                ctx["attachments"].append(_download(url, workdir, fname))
            except Exception as e:
                ctx["attachments"].append(f"[下载失败] {e}")

    if ctx.get("documents_only"):
        return ctx

    # 容器环境：启动并轮询 access_url。
    if ch.get("has_container"):
        # start_environment 可能撞限流/瞬时错误，重试几次并检查结果。
        start_ok = False
        for _ in range(3):
            start_resp = call("ctf2_start_challenge_environment",
                              {"practice_ground_id": ctx["ground_id"],
                               "challenge_id": ctx["challenge_id"]})
            if not start_resp.get("_error"):
                start_ok = True
                break
            time.sleep(5)
        if not start_ok:
            ctx["error"] = f"开环境失败：{start_resp.get('_message') or start_resp.get('_error')}"
            return ctx
        for _ in range(24):
            env_resp = call("ctf2_get_environment",
                            {"practice_ground_id": ctx["ground_id"],
                             "challenge_id": ctx["challenge_id"]})
            env = env_resp.get("environment", env_resp)  # 兼容嵌套 {"environment": {...}}
            if env.get("_error"):
                time.sleep(5)
                continue
            if env.get("access_ready"):
                _append_target(ctx, env.get("access_url"))
                for au in env.get("access_urls") or []:
                    _append_target(ctx, au.get("url") if isinstance(au, dict) else au)
                break
            time.sleep(5)
        if not ctx["targets"]:
            ctx["error"] = "环境启动超时（120 秒内未 access_ready）"

    return ctx


def fetch_challenge(token: str, category: str, workdir: Path,
                    ctx: dict[str, Any] | None = None,
                    alt_tokens: list[str] | None = None) -> dict[str, Any]:
    """Run the ctf2 play loop for one token + direction, filling the shared challenge_ctx.

    当前 token 环境配额满时，自动换成 alt_tokens 里的空闲 token（避免「提示换 token
    却不真换」）。ctx["token"] 记下实际用的 token，后续提交/释放都用它。
    """
    if ctx is None:
        ctx = {"targets": [], "attachments": [], "challenge_id": None, "ground_id": None,
               "name": None, "description": "", "token_busy": False, "error": None}

    client = get_client(token)
    who = client.call("ctf2_agent_whoami", {})
    quotas = who.get("quotas") or {}
    chosen = token
    # 配额满 → 换 alt_tokens 里第一个空闲的 token。
    if quotas.get("active_environments", 0) >= quotas.get("max_environments", 1):
        for alt in (alt_tokens or []):
            if alt == token:
                continue
            alt_client = get_client(alt)
            try:
                alt_who = alt_client.call("ctf2_agent_whoami", {})
            except Exception:
                continue
            alt_q = alt_who.get("quotas") or {}
            if alt_q.get("active_environments", 0) < alt_q.get("max_environments", 1):
                chosen, client, who, quotas = alt, alt_client, alt_who, alt_q
                break
    ctx["token_busy"] = (
        quotas.get("active_environments", 0) >= quotas.get("max_environments", 1)
    )
    ctx["agent_name"] = (who.get("agent") or {}).get("name")
    ctx["token"] = chosen  # 实际用的 token，提交/释放跟着它走

    return _fetch_with_client(client, category, workdir, ctx)


def release_environment(token: str, ground_id: str, challenge_id: str) -> bool:
    """打完题释放容器环境，避免 active_environments 累积占满配额。

    删除是异步的，瞬时失败/限流可能吞掉一次删除，导致容器泄漏占住 token 配额；
    失败重试几次再放弃，别静默吞掉（泄漏后只能等下次启动兜底清）。
    """
    client = get_client(token)
    last: Exception | None = None
    for _ in range(3):
        try:
            client.call("ctf2_user_delete_practice_id_challenges_challengeid_environment",
                        {"practice_ground_id": ground_id, "challenge_id": challenge_id})
            return True
        except Exception as e:
            last = e
            time.sleep(2)
    print(f"[env] release failed after retries {challenge_id[:8]}: {last}")
    return False


def submit_challenge(token: str, ground_id: str, challenge_id: str, flag: str) -> dict[str, Any]:
    """Deterministic flag submission (not free-form by the LLM). Returns:
      accepted         — True if the platform took the flag (solved) or it was already solved
      already_solved   — True when the platform answered ALREADY_SOLVED
      code / message   — the business error when accepted is False
    """
    client = get_client(token)
    try:
        result = client.call(
            "ctf2_submit_flag",
            {"practice_ground_id": ground_id, "challenge_id": challenge_id,
             "flag": flag, "confirmation": True},
        )
        # 平台返回 JSON 里自带 accepted / is_solved；MCP 调用成功 ≠ flag 被接受。
        if result.get("accepted") or result.get("is_solved"):
            return {"accepted": True, "already_solved": False, "result": result}
        return {"accepted": False, "already_solved": False,
                "code": result.get("code") or "WRONG_FLAG",
                "message": result.get("message") or "flag 未被平台接受"}
    except McpError as e:
        if e.code in ("ALREADY_SOLVED",):
            return {"accepted": True, "already_solved": True, "code": e.code}
        return {"accepted": False, "already_solved": False,
                "code": e.code, "message": e.message}
