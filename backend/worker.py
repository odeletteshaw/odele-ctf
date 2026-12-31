"""Subprocess entry point for one session. Runs the solve for a task spec and streams
structured events back to the parent over `events_q`; reads supervisor guidance from
`guidance_q`. Each session lives in its own process, so a crash or hang is contained.
"""

import re
import sys
from contextlib import ExitStack, suppress
from copy import deepcopy
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.session_tokens import token_ref  # noqa: E402
from backend.worker_events import WorkerChannel  # noqa: E402


# Keep ordinary provider configuration out of isolated no-tool processes.
def solve(*args, **kwargs):
    from agent.loop import solve as run
    return run(*args, **kwargs)


def generate_writeup(*args, **kwargs):
    from agent.loop import generate_writeup as generate
    return generate(*args, **kwargs)


def local_runner(spec):
    from agent.local_benchmarks import local_runner as select
    return select(spec)


def _has_submit_target(spec: dict[str, Any]) -> bool:
    """会话是否有对外提交目标：ctf2 token（打题无人值守提交）或显式 platform 目标
    （非 ctf2 入口的对外提交，审核通过后等真人「采用」再提交）。"""
    return bool(spec.get("ctf2_token")) or bool(spec.get("platform"))


def worker_main(spec: dict[str, Any], events_q: Any, guidance_q: Any,
                approvals_q: Any = None, replies_q: Any = None, solve_memory=None, *,
                preference_review=None, tool_free=None) -> None:
    if tool_free is not None:
        if spec or preference_review is not None:
            raise ValueError("tool-free worker cannot carry other task options")
        from backend.memory.task_worker import worker as run_tasks
        return run_tasks(*tool_free)
    if preference_review is not None:
        if spec:
            raise ValueError("review cannot carry task options")
        from backend.memory.review_worker import worker
        return worker(*preference_review)
    import agent.config as agent_config
    channel = WorkerChannel(events_q, guidance_q, approvals_q, replies_q)
    resources = ExitStack()
    try:
        with agent_config.provider_scope(spec.get("llm_api_key")):
            try:
                task_spec = deepcopy(spec)
                task_spec.pop("llm_api_key", None)
                _run_session(task_spec, channel, resources, solve_memory=solve_memory)
            except Exception as error:
                channel.put({"type": "status", "status": "error",
                             "error": f"{type(error).__name__}: {error}"})
            finally:
                with suppress(Exception):
                    resources.close()
    finally:
        channel.finish()


def _run_session(spec: dict[str, Any], channel: WorkerChannel, resources: ExitStack,
                 solve_memory=None) -> None:
    from agent.loop import flag_candidates
    # Real targets may not use flag{...}; honor a custom prefix.
    pattern = None
    if spec.get("kind") == "custom" and not spec.get("ctf2_token"):
        prefix = spec.get("flag_prefix")
        # Manual custom targets with an explicit prefix are strict; otherwise use the
        # generic extractor so CTF2/VNCTF/flag variants are candidates, and submission
        # decides. ctf2 打题 sessions use the generic extractor (platform prefix CTF2{}).
        if prefix:
            pattern = re.compile(re.escape(prefix) + r"\{[^}\n\"']+\}")

    runner = local_runner(spec)
    if runner is not None:
        channel.put({"type": "status", "status": "running"})
        result = runner(spec, model=spec.get("model"), on_event=channel.put,
                        guidance=channel.guidance, max_turns=int(spec.get("max_turns", 30)))
        passed = result.flag == spec["known_flag"]
        channel.put({"type": "status", "status": "solved" if passed else "failed",
                      "flag": result.flag if passed else None,
                      "flags": [result.flag] if passed else [],
                      "error": None if passed else "本地提取的 flag 与期望值不符"})
        return
    from agent.taskbuilder import build_task, prepare_platform, workflow_for
    category = spec.get("category") or "web"
    workflow = workflow_for(category)
    verifier = getattr(workflow, "verify_session", None)
    if verifier is not None:
        channel.put({"type": "status", "status": "running"})
        check = verifier(spec, channel.put)
        channel.put({"type": "writeup", "text": check.report})
        channel.put({"type": "status", "status": "error" if check.verdict == "error" else "needs_human",
                      "flag": None, "flags": [], "verification": check.verdict,
                      "verification_summary": check.summary,
                      "challenge_id": check.challenge_id, "ground_id": check.ground_id})
        return
    platform_task = None
    if spec.get("ctf2_token"):
        platform_task = prepare_platform(spec)
        resources.callback(platform_task.close)
        challenge_ctx = platform_task.platform
        known_flag, tools, system = None, [], ""
        user = platform_task.description or f"用指定 token 打 {category} 方向的题"
    else:
        known_flag, tools, system, user, cleanup, challenge_ctx = build_task(spec)
        resources.callback(cleanup)
    if spec.get("prior_attempts"):
        user = str(spec["prior_attempts"]) + "\n\n---\n\n" + user
    if spec.get("context"):
        user = spec["context"] + "\n\n---\n\n" + user
    # Category-specific "when stuck" checklist, injected by run_loop on repeated calls.
    diagnostic = workflow.DIAGNOSTIC
    channel.put({"type": "status", "status": "running"})
    # The GUI passes a per-session turn budget (default 100). Custom targets also get
    # persist=True so the agent keeps going on text without a flag.
    max_turns = int(spec.get("max_turns", 100))
    report = ""
    outcome = None

    def with_environment_owner(event):
        # The pool may have supplied a different credential for this environment.
        owner = (challenge_ctx or {}).get("token")
        if (event.get("type") == "status" and event.get("challenge_id")
                and isinstance(owner, str) and owner in (spec.get("tokens") or [])):
            return dict(event, environment_token_ref=token_ref(owner))
        return event

    if spec.get("team") or spec.get("ctf2_token"):
        from agent.team import run_team
        from agent.materials import Intake

        # Role team: the lead receives the command, emits a DAG, and flat workers
        # run its nodes (with approval gates when requested). When the host opened a
        # team wave, bind each active role to its NodeClient-backed SolveMemory.
        memory = None
        if solve_memory is not None:
            from backend.memory.client import MemoryClient
            from backend.memory.contracts import Query
            from backend.memory.solve import SOLVE_FIELDS, SolveMemory
            peer, grants = solve_memory
            client = MemoryClient(peer, grants)
            resources.callback(client.close)
            grant_nodes = {g.node for g in grants}
            memory = {}
            for member in (spec.get("team") or []):
                rid = member.get("id")
                if rid in grant_nodes:
                    memory[rid] = SolveMemory(
                        client.bind(rid), query=Query(member.get("kind"), "session", ()),
                        fields=SOLVE_FIELDS)

        outcome = run_team(
            tools, system, user, team=spec.get("team") or [], category=category,
            model=spec.get("model"), max_turns=max_turns,
            on_event=lambda event: channel.observe(with_environment_owner(event)),
            guidance=channel.guidance, flag_pattern=pattern,
            persist=(spec.get("kind") == "custom"), diagnostic=diagnostic,
            approve=channel.approve, ask_user=channel.ask_user,
            ctf2_token=spec.get("ctf2_token"),
            challenge_ctx=challenge_ctx,
            attachment_count=len(spec.get("attachments") or []),
            intake=Intake.manual(spec), platform_task=platform_task,
            alt_tokens=spec.get("tokens"), memory=memory,
        )
        result = outcome.result
        report = outcome.report
        review = outcome.review
        trusted_flags = list(outcome.trusted_flags)
    else:
        memory = None
        if solve_memory is not None:
            # Host opened a P1 solve wave: consume the worker socket + grants and bridge
            # them to agent.loop's Memory seam. Built lazily so the team/ctf2 paths stay
            # untouched (they use legacy memory until the multi-node wave lands).
            from backend.memory.client import MemoryClient
            from backend.memory.solve import SolveMemory, solve_query
            from agent.memory import recall_lesson_tool
            peer, grants = solve_memory
            client = MemoryClient(peer, grants)
            resources.callback(client.close)
            memory = SolveMemory(client.bind("session"),
                                 query=solve_query(tuple(spec.get("memory_keywords") or ())))
            # Explicit recall: the model names the technique to pull precise lessons (R3-2).
            tools.append(recall_lesson_tool(memory))
            # Nudge the model to actually use the tool — without this it solves through and
            # never queries memory (observed on sqli_login). General instruction, not
            # challenge-specific.
            system = system + (
                "\n\n[记忆检索] 识别出漏洞类型、或反复试错失败时，先调用 recall_lesson(query) "
                "用一句话描述该技巧（如「SQL 注入过滤绕过」「认证绕过」「JWT alg:none」），"
                "查看历史经验，避免重走已知死路。")
        result = solve(tools, system, user, on_event=channel.observe, guidance=channel.guidance,
                       flag_pattern=pattern, persist=(spec.get("kind") == "custom"),
                       max_turns=max_turns, diagnostic=diagnostic, memory=memory)
        if solve_memory is not None:
            # The solve loop finished (flag found or not): report the step for the host
            # to confirm, so an interrupted run re-does only the unfinished step.
            channel.put({"type": "step", "key": "solve", "artifact": result.flag or ""})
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
    for event in channel.history:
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

    # ---- A14 提交闸门（非 ctf2 autosolve）------------------------------------
    # 会话存在对外提交目标且 A14 审核通过时，本轮到此结束：候选与审核结论存 state、
    # 状态 needs_human，等真人「采用/驳回」（不阻塞 worker，也不在此提交）。
    # ctf2 autosolve 走无人值守提交（fail-open 见 agent/team.py 的 finish_platform）。
    if (outcome is not None and review is not None and review.verdict == "pass"
            and not spec.get("ctf2_token") and _has_submit_target(spec)):
        review_event = {"verdict": review.verdict, "reasons": list(review.reasons),
                        "needs": review.needs, "flags": list(review.flags)}
        channel.put(with_environment_owner({
            "type": "status", "status": "needs_human", "flag": None,
            "flags": candidates, "review": review_event,
            "pending_adoption": {
                "flags": list(trusted_flags),
                "review": review_event,
            },
            "challenge_id": (challenge_ctx or {}).get("challenge_id"),
            "ground_id": (challenge_ctx or {}).get("ground_id"),
        }))
        if report:
            channel.put({"type": "writeup", "text": report})
        return

    note = None
    submit_result = ((challenge_ctx or {}).get("submit_result")
                     if spec.get("ctf2_token") else None)
    if submit_result is not None:
        # 打题模式：ctf2 角色已提交，按平台提交结果判 solved / 待人工。
        if submit_result.get("accepted"):
            status = "solved"
            if result and submit_result.get("flag"):
                result.flag = submit_result["flag"]
            if submit_result.get("already_solved"):
                note = "平台已解（ALREADY_SOLVED，无法单独校验）"
        elif submit_result.get("tried"):
            # 有实际提交但被平台拒绝 = 没解对（诱饵/假 flag），本质还是要人工介入，而不是「失败」。
            status = "needs_human"
            note = f"需要人工介入：提交被平台拒绝（{submit_result.get('code')} {submit_result.get('message') or ''}）"
        else:
            # 没有任何可提交候选（trusted_flags 为空）＝未取得 flag，别误报成「提交被拒绝」。
            status = "needs_human"
            note = "需要人工介入：未取得 flag"
    elif known_flag is not None:
        status = "solved" if result.flag == known_flag else "failed"
        if status == "failed":
            note = "本地提取的 flag 与期望值不符"
    else:
        # custom / 打题未提交：没拿到 flag 就是要人工介入，不再有模糊的「完成」态。
        status = "solved" if result.flag else "needs_human"
        if status == "needs_human":
            note = "需要人工介入：未取得 flag"
    # A "failed"/"needs_human" run has no real flag: result.flag here is a rejected
    # candidate or a placeholder/test value the model echoed from the challenge text
    # (e.g. flag{token_hex(12)}). Never surface it in the session's flag slot, or
    # the page shows a fake flag as if the challenge were solved.
    shown_flag = result.flag if status not in ("failed", "needs_human") else None
    channel.put(with_environment_owner({
        "type": "status", "status": status, "flag": shown_flag,
        "flags": candidates, "error": note,
        "challenge_id": (challenge_ctx or {}).get("challenge_id"),
        "ground_id": (challenge_ctx or {}).get("ground_id"),
    }))
    # The team's reporter writes the review; otherwise synthesize a writeup so the
    # console can still show a human-readable 题解.
    if report:
        channel.put({"type": "writeup", "text": report})
    elif status == "solved":
        writeup = generate_writeup(user, channel.history, result.flag)
        if writeup:
            channel.put({"type": "writeup", "text": writeup})
    if solve_memory is not None and not (spec.get("team") or spec.get("ctf2_token")):
        # The writeup/report is the last step of the single-agent SOLVE_STEPS manifest.
        # The team path emits its own role-kind steps from run_team instead.
        channel.put({"type": "step", "key": "report", "artifact": report or "writeup"})
