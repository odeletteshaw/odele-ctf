"""Subprocess entry point for one session. Runs the solve for a task spec and streams
structured events back to the parent over `events_q`; reads supervisor guidance from
`guidance_q`. Each session lives in its own process, so a crash or hang is contained.
"""

import importlib
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.loop import flag_candidates, generate_writeup, solve  # noqa: E402
from agent.taskbuilder import build_task  # noqa: E402
from agent.team import run_team  # noqa: E402
import agent.config as agent_config  # noqa: E402


def worker_main(spec: dict[str, Any], events_q: Any, guidance_q: Any,
                approvals_q: Any = None, replies_q: Any = None) -> None:
    events_log: list[dict[str, Any]] = []
    target_gone = False
    # 方向绑定了专用 LLM key 时，本 worker 用那个 key（否则沿用 primary）。
    if spec.get("llm_api_key"):
        agent_config.API_KEY = spec["llm_api_key"]

    def on_event(event: dict[str, Any]) -> None:
        nonlocal target_gone
        events_log.append(event)
        # 实例失效：工具响应里出现 "target not found" 时，发一个错误状态让 controller
        # 重新启动环境（而不是让 agent 在死实例上空耗到回合耗尽）。
        if (not target_gone
                and event.get("type") == "tool_result"
                and event.get("trusted", True) is not False
                and "target not found" in str(event.get("output", "")).lower()):
            target_gone = True
            events_q.put({"type": "status", "status": "error", "error": "TARGET_NOT_FOUND"})
        events_q.put(event)

    def guidance() -> str | None:
        try:
            return guidance_q.get_nowait()
        except Exception:
            return None

    # Real targets may not use flag{...}; honor a custom prefix.
    pattern = None
    if (spec.get("kind") == "custom"
            and not spec.get("platform_challenge_id")
            and not spec.get("ctf2_token")):
        prefix = spec.get("flag_prefix")
        # Manual custom targets with an explicit prefix are strict. Platform specs
        # (even ones created before flag_prefix was emptied) use the generic extractor
        # so CTF2/VNCTF/flag variants are candidates; submission decides. ctf2 打题
        # sessions use the same generic extractor: the platform flag prefix is CTF2{}.
        if prefix:
            pattern = re.compile(re.escape(prefix) + r"\{[^}\n\"']+\}")

    cleanup = lambda: None  # noqa: E731
    try:
        known_flag, tools, system, user, cleanup, challenge_ctx = build_task(spec)
        if spec.get("context"):
            user = spec["context"] + "\n\n---\n\n" + user
        # Category-specific "when stuck" checklist, injected by run_loop on repeated calls.
        category = spec.get("category") or "web"
        diagnostic = None
        try:
            diagnostic = getattr(importlib.import_module(f"agent.categories.{category}.agent"), "DIAGNOSTIC", None)
        except Exception:
            diagnostic = None
        events_q.put({"type": "status", "status": "running"})
        # The GUI passes a per-session turn budget (default 100). Custom targets also get
        # persist=True so the agent keeps going on text without a flag.
        max_turns = int(spec.get("max_turns", 100))
        report = ""
        outcome = None
        if spec.get("team"):
            def ask_user_callback(request: dict[str, Any]) -> str:
                """Emit an @mention and block until the user replies on the Calls page."""
                if replies_q is None:
                    return "No user is attached to this run; proceed with best effort."
                events_q.put({"type": "mention", "status": "pending", **request})
                deadline = time.time() + 300
                while time.time() < deadline:
                    try:
                        text = replies_q.get(timeout=1)
                    except Exception:
                        continue
                    events_q.put({"type": "mention", "status": "answered",
                                  "reply": text, **request})
                    return text
                events_q.put({"type": "mention", "status": "timeout", **request})
                return "No reply from the user (timeout); proceed with best effort and state assumptions."

            def approve_request(request: dict[str, Any]) -> bool:
                """Block until the user approves/rejects this DAG node (or time out)."""
                if approvals_q is None:
                    return True
                deadline = time.time() + 900
                while time.time() < deadline:
                    try:
                        node, approved = approvals_q.get(timeout=1)
                    except Exception:
                        continue
                    if str(node) in (str(request.get("node")), "*"):
                        return bool(approved)
                events_q.put({"type": "approval", "status": "timeout", **request})
                return False

            # Role team: the lead receives the command, emits a DAG, and flat workers
            # run its nodes (with approval gates when requested).
            outcome = run_team(
                tools, system, user, team=spec["team"], category=category,
                model=spec.get("model"), max_turns=max_turns,
                on_event=on_event, guidance=guidance, flag_pattern=pattern,
                persist=(spec.get("kind") == "custom"), diagnostic=diagnostic,
                approve=approve_request, ask_user=ask_user_callback,
                ctf2_token=spec.get("ctf2_token"),
                challenge_ctx=challenge_ctx,
                alt_tokens=spec.get("tokens"),
            )
            result = outcome.result
            report = outcome.report
        else:
            result = solve(tools, system, user, on_event=on_event, guidance=guidance,
                           flag_pattern=pattern, persist=(spec.get("kind") == "custom"),
                           max_turns=max_turns, diagnostic=diagnostic)
        # A run often surfaces a decoy or a wrong first guess before the real flag.
        # Collect every candidate so the platform can decide; the reporter's flags
        # come first because the report saw the whole run.
        candidates: list[str] = []
        if outcome is not None:
            candidates.extend(outcome.flags)
        if result.flag and result.flag not in candidates:
            # With a team the report already ordered candidates best-first; a lone
            # runner's own extracted flag is the only candidate it has.
            if outcome is None:
                candidates.insert(0, result.flag)
            else:
                candidates.append(result.flag)
        for event in events_log:
            # ask_user results carry the human's text; a flag there is a hint, not ours.
            if event.get("type") != "tool_result" or not event.get("trusted", True):
                continue
            for flag in flag_candidates(str(event.get("output", "")), pattern):
                if flag not in candidates:
                    candidates.append(flag)
        # Don't submit an unbounded pile of strings; a handful of plausible candidates
        # is enough, and every extra wrong submission costs a platform attempt.
        candidates = candidates[:8]
        if known_flag is not None and known_flag in candidates:
            result.flag = known_flag
        note = None
        submit_result = ((challenge_ctx or {}).get("submit_result")
                         if spec.get("ctf2_token") else None)
        if submit_result is not None:
            # 打题模式：ctf2 角色已提交，按平台提交结果判 solved/failed。
            if submit_result.get("accepted"):
                status = "solved"
                if result and submit_result.get("flag"):
                    result.flag = submit_result["flag"]
                if submit_result.get("already_solved"):
                    note = "平台已解（ALREADY_SOLVED，无法单独校验）"
            else:
                status = "failed"
                note = f"提交失败：{submit_result.get('code')} {submit_result.get('message') or ''}"
        elif spec.get("platform_challenge_id"):
            # Only the controller/platform may claim success for a platform task; a
            # local flag-shaped string can still be a decoy. "done" lets _submit_slot
            # verify the candidates and set solved/failed.
            status = "done"
        elif known_flag is not None:
            status = "solved" if result.flag == known_flag else "failed"
            if status == "failed":
                note = "本地提取的 flag 与期望值不符"
        else:
            status = "solved" if result.flag else "done"  # custom: can't verify, just report
            if status == "done":
                note = "已跑完，但结果无法验证（自定义目标无平台校验）"
        # A "failed" run has no real flag: result.flag here is a rejected candidate —
        # often a placeholder/test value the model echoed from the challenge text
        # (e.g. flag{token_hex(12)}). Never surface it in the session's flag slot, or
        # the page shows a fake flag as if the challenge were solved. Only a confirmed
        # (solved) or unverifiable-but-reported (done/custom) flag belongs there.
        shown_flag = result.flag if status != "failed" else None
        events_q.put({"type": "status", "status": status, "flag": shown_flag,
                      "flags": candidates, "error": note,
                      "challenge_id": (challenge_ctx or {}).get("challenge_id"),
                      "ground_id": (challenge_ctx or {}).get("ground_id")})
        # The team's reporter writes the review; otherwise synthesize a writeup so the
        # console can still show a human-readable 题解.
        if report:
            events_q.put({"type": "writeup", "text": report})
        elif status == "solved":
            writeup = generate_writeup(user, events_log, result.flag)
            if writeup:
                events_q.put({"type": "writeup", "text": writeup})
    except Exception as error:
        events_q.put({"type": "status", "status": "error",
                      "error": f"{type(error).__name__}: {error}"})
    finally:
        try:
            cleanup()
        except Exception:
            pass
        events_q.put({"type": "__done__"})
