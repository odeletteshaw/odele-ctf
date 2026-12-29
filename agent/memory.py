"""P1 显式记忆召回工具。

`recall_lesson` 由模型命名技巧，注入的 P1 记忆适配器（worker 依赖注入）召回对应教训。
本模块不再含 legacy 语义教训层（sentence-transformers 向量 + `lessons` 表）——已退役，
记忆统一走 `backend/memory` 的 P1 路径。
"""

from agent.loop import Tool


def recall_lesson_tool(memory) -> Tool:
    """P1 explicit recall: the model names the technique and the injected memory adapter
    recalls matching lessons. ``memory`` is duck-typed (has ``recall(query_text) -> str``),
    injected by the worker, so this stays in the agent layer without importing backend."""
    def handler(args):
        return memory.recall(str(args.get("query", "")).strip())

    return Tool(
        name="recall_lesson",
        description=(
            "Recall distilled lessons from past solves by naming the situation or technique "
            "you are dealing with (e.g. 'SQL 注入过滤绕过', 'ret2libc 对齐', 'JWT alg:none'). "
            "Call it when you identify a vulnerability type or hit a familiar failure, to "
            "pull up what worked (or failed) before."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "The technique or situation, in your own words."},
            },
            "required": ["query"],
        },
        handler=handler,
        flag_source=False,
    )
