#!/usr/bin/env python3
"""依次重跑 needs_human（待人工）的 ctf2 打题会话。

依赖正在运行的 backend 服务（http://127.0.0.1:8765）：逐个 POST /api/sessions/{id}/retry，
轮询到该会话结束（is_running=False）再跑下一题，保证严格串行（平台 max_environments=1）。

- 按 challenge_id 去重：同一道题的多次失败尝试只重跑一次，保留最新一次 session id。
- token 策略沿用 memory：pwn 固定 token #1（spec 已带 token_index=1 + ctf2_token）。
  平台环境释放是异步的（whoami 的 active_environments 有延迟），所以这里不「忙/满就跳过」，
  而是先主动 release_all_envs、再轮询等 token #1 释放（默认最长 4 分钟），仍满才跳过。
- 每题超时 --timeout-min（默认 50 分钟），超时则 POST /stop 终止并记 timeout，继续下一题。

用法：
    python scripts/rerun_needs_human.py --dry-run            # 只打印待重跑清单
    python scripts/rerun_needs_human.py                      # 依次重跑全部 needs_human
    python scripts/rerun_needs_human.py --ids 572,573,574    # 只重跑指定 session id
    python scripts/rerun_needs_human.py --timeout-min 40
"""

import argparse
import json
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8765"
DB = Path.home() / ".odele-ctf" / "sessions.db"
PWN_TOKEN_INDEX = 1  # memory: pwn 打题固定 token #1


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def api(method: str, path: str, body: dict | None = None, timeout: int = 30):
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def api_safe(method: str, path: str, body: dict | None = None, timeout: int = 30):
    """API 调用失败（服务暂不可用等）时返回 None，不抛异常。"""
    try:
        return api(method, path, body, timeout)
    except Exception as e:  # noqa: BLE001
        log(f"  ! API {method} {path} 失败: {e}")
        return None


def needs_human_deduped() -> list[tuple[int, str, str]]:
    """从 DB（只读）取待重跑会话（needs_human 或 cancelled——后者是服务重启中断的
    打题会话），按 challenge_id 去重保留最新 session。

    返回 [(session_id, challenge_id, title), ...]，按 id 升序。
    """
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = conn.execute(
        "SELECT id, title, spec, state FROM sessions "
        "WHERE status IN ('needs_human','cancelled') ORDER BY id"
    ).fetchall()
    conn.close()

    latest: dict[str, tuple[int, str, str]] = {}
    order: list[str] = []
    for sid, title, spec, state in rows:
        sp = json.loads(spec) if spec else {}
        st = json.loads(state) if state else {}
        cid = sp.get("challenge_id") or st.get("challenge_id")
        if not cid:
            continue
        if cid not in latest:
            order.append(cid)
        latest[cid] = (sid, cid, title or "?")
    return [latest[c] for c in order]


def session_status(sessions: list[dict], sid: int) -> dict | None:
    for s in sessions:
        if s.get("id") == sid:
            return s
    return None


def ensure_token1_free(wait_sec: int = 240) -> tuple[bool, str]:
    """轮询等 token #1 可用，仍忙/满才返回 False。

    平台环境删除是异步的（打完题的 worker 已调用 release_environment，但 whoami 的
    active_environments 有传播延迟），且 backend 对 whoami 有 30s 缓存——所以只轮询等待，
    间隔 20s、最长等 wait_sec，保证至少做几次「新鲜」查询。绝不主动 release_all_envs：
    那会同步删掉所有历史会话的环境（上百次 MCP 调用），既打爆平台限流又耗尽服务器文件描述符。
    """
    deadline = time.time() + wait_sec
    waited = 0
    while time.time() < deadline:
        st = api_safe("GET", "/api/tokens/status")
        if st:
            for t in st.get("tokens", []):
                if t.get("index") == PWN_TOKEN_INDEX:
                    if t.get("usable"):
                        if waited:
                            log(f"    token #1 已释放（等了 ~{waited}s）")
                        return True, ""
                    why = ("busy" if t.get("busy")
                           else ("quota_full" if t.get("quota_full") else "不可用"))
                    log(f"    token #1 {why}，等释放…（已等 ~{waited}s）")
        time.sleep(20)
        waited += 20
    return False, "token #1 等待超时仍忙/满"


def run_one(sid: int, title: str, timeout_min: int, token_wait_sec: int = 240) -> str:
    """重跑一个 session，返回最终结果标记。"""
    ok, why = ensure_token1_free(wait_sec=token_wait_sec)
    if not ok:
        log(f"  跳过 #{sid} {title}（{why}）")
        return "skipped"

    r = api_safe("POST", f"/api/sessions/{sid}/retry")
    if r is None:
        return "api_error"
    if "error" in (r or {}):
        log(f"  重跑 #{sid} {title} 失败：{r.get('error')}")
        return "api_error"

    log(f"  ▶ 开始 #{sid} {title}")
    deadline = time.time() + timeout_min * 60
    final = None
    while time.time() < deadline:
        sessions = api_safe("GET", "/api/sessions")
        if sessions is None:
            time.sleep(5)
            continue
        s = session_status(sessions, sid)
        if s is None:
            log(f"  ✗ #{sid} 会话不见了")
            return "gone"
        if s.get("is_running"):
            time.sleep(5)
            continue
        final = s
        break

    if final is None:
        log(f"  ⏱ 超时（>{timeout_min}min），终止 #{sid} {title}")
        api_safe("POST", f"/api/sessions/{sid}/stop")
        return "timeout"

    status = final.get("status")
    detail = api_safe("GET", f"/api/sessions/{sid}")
    err = (detail or {}).get("error") if status != "solved" else ""
    flag = final.get("flag")
    if status == "solved":
        # 不在日志里落 flag：这个日志文件若被 agent 的 run_python 沙箱读到（沙箱只禁网
        # 不禁文件读），会把上一题的 flag 漏给下一题，导致 WRONG_FLAG。flag 已存 DB。
        log(f"  ✔ SOLVED #{sid} {title}  （flag 见 session 详情，不打印）")
    else:
        log(f"  ✗ {status} #{sid} {title}  {err}")
    return status or "?"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只打印待重跑清单，不真正执行")
    ap.add_argument("--timeout-min", type=int, default=50, help="每题超时（分钟，默认 50）")
    ap.add_argument("--token-wait-sec", type=int, default=240,
                    help="等 token #1 释放的最长秒数（默认 240；若在等另一道已开跑的题收尾可调大，如 1800）")
    ap.add_argument("--ids", type=str, default="", help="只重跑指定 session id（逗号/空格分隔）")
    args = ap.parse_args()

    items = needs_human_deduped()
    if args.ids.strip():
        wanted = {int(x) for x in args.ids.replace(",", " ").split()}
        items = [it for it in items if it[0] in wanted]

    if not items:
        log("没有需要重跑的会话。")
        return

    log(f"待重跑共 {len(items)} 道题：")
    for sid, cid, title in items:
        log(f"  #{sid}  {title}  ({cid[:8]})")

    if args.dry_run:
        log("dry-run：不执行重跑。")
        return

    results: dict[str, int] = {}
    t0 = time.time()
    for i, (sid, cid, title) in enumerate(items, 1):
        log(f"[{i}/{len(items)}] 重跑 #{sid} {title}")
        res = run_one(sid, title, args.timeout_min, token_wait_sec=args.token_wait_sec)
        results[res] = results.get(res, 0) + 1
        time.sleep(3)

    log("=" * 60)
    log(f"全部跑完，用时 {int((time.time() - t0) / 60)} 分钟。结果分布：")
    for k, v in sorted(results.items(), key=lambda kv: -kv[1]):
        log(f"  {k}: {v}")


if __name__ == "__main__":
    main()
