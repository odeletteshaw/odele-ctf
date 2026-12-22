"""Crypto owns its intake, role sequence and bounded known-answer checks."""

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from . import verification as skills

DIAGNOSTIC = None


def build(task):
    return [], "", task.description


def platform(task):
    task.platform["documents_only"] = True
    return [], ""


@dataclass(frozen=True)
class Verification:
    verdict: str
    report: str
    summary: str
    challenge_id: object = None
    ground_id: object = None


def verify_session(spec, emit):
    notes = []

    def step(key, role, skill, fn, *args):
        node = "crypto-" + key
        event = dict(type="role", role="worker", role_id=node, name=role, node=node)
        emit(dict(event, status="start"))
        emit(dict(type="message", node=node, kind="stage", **{"from": role}, text=skill))
        try:
            output = fn(*args)
        except skills.InvalidVector as exc:
            emit(dict(event, status="end", summary=str(exc)))
            raise
        except Exception:
            emit(dict(event, status="error", summary=skill + "未完成"))
            raise
        notes.append(f"- {role} · {skill}")
        emit(dict(event, status="end", summary=skill))
        return output

    def read_platform(root):
        from agent.fetch import fetch_challenge
        from agent.taskbuilder import _platform_context

        ctx.update(_platform_context(spec, "crypto", root), documents_only=True)
        fetch_challenge(spec["ctf2_token"], "crypto", root, ctx, alt_tokens=spec.get("tokens"))
        if ctx.get("error") or not ctx.get("challenge_id"):
            raise skills.InvalidVector("平台题目或附件获取失败。")
        if ctx.get("name"):
            emit(dict(type="title", title=ctx["name"]))
        emit(dict(type="status", status="running", challenge_id=ctx["challenge_id"],
                  ground_id=ctx.get("ground_id")))

    ctx = {}
    try:
        if spec.get("ctf2_token"):
            with TemporaryDirectory(prefix="crypto-check-") as folder:
                root = Path(folder)
                step("fetch", "平台接题员", "读取题面与附件", read_platform, root)
                text = step("input", "输入登记员", "检查平台输入", skills.receive,
                            ctx.get("description") or "", ctx.get("attachments") or [], root)
        else:
            text = step("input", "输入登记员", "检查本地输入", skills.receive,
                        spec.get("description") or "", spec.get("attachments") or [])
        doc = step("format", "格式检查员", "解析单份 JSON", skills.parse, text)
        constructor, expected = step("parameters", "参数检查员", "校验算法与期望长度",
                                     skills.parameters, doc)
        message = step("decode", "编码检查员", "读取指定消息编码", skills.decode, doc)
        match = step("verify", "一致性验证员", "调用标准库比对已知答案",
                     skills.verify, constructor, message, expected)
        verdict = "match" if match else "mismatch"
        summary = f"{constructor().name} · 消息 {len(message)} 字节 · 摘要" + ("一致" if match else "不一致")
    except skills.InvalidVector as exc:
        verdict, summary = "invalid", str(exc)
    except Exception as exc:
        verdict, summary = "error", f"验证未完成（{type(exc).__name__}）。"
    report = "\n".join(["# Crypto 一致性验证", "", summary, "", *notes, "",
                        "验证仅核对给定消息和期望摘要，未提取或提交 Flag。"])
    return Verification(verdict, report, summary, ctx.get("challenge_id"), ctx.get("ground_id"))
