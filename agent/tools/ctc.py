"""ctc_decode — offline Chinese Telegraph Code (CTC) lookup.

The sandbox has no network and no CTC/Unihan table on disk, so a model solving a
Chinese-telegraph challenge gets stuck and asks the user for the table. This tool bundles
Unihan's kMainlandTelegraph data (7078 codewords) and lets the model look codewords up
directly. The lookup runs in the parent process, so the table never enters the untrusted
sandbox (the model's code must not be able to reach project files).
"""

import json
from pathlib import Path

from agent.loop import Tool

_DATA = Path(__file__).resolve().parent.parent / "knowledge" / "data" / "ctc.json"
_table: dict[str, str] | None = None


def _load() -> dict[str, str]:
    global _table
    if _table is None:
        _table = json.loads(_DATA.read_text(encoding="utf-8"))
    return _table


def ctc_decode_tool() -> Tool:
    def handler(args: dict) -> str:
        codes = args.get("codes")
        if isinstance(codes, str):
            codes = [codes]
        if not isinstance(codes, list) or not codes:
            return "Error: 'codes' must be a non-empty list of 4-digit strings."
        table = _load()
        lines = []
        for c in codes:
            key = str(c).strip().zfill(4)
            lines.append(f"{key} -> {table.get(key, '?')}")
        return "\n".join(lines)

    return Tool(
        name="ctc_decode",
        description=(
            "Look up Chinese Telegraph Code (CTC) codewords offline. Pass a list of "
            "4-digit decimal codewords (e.g. ['6060','4615']) and get the Chinese character "
            "for each. Split a pure-digit ciphertext into 4-digit groups first, then decode "
            "each group. Returns '?' for an unknown codeword."
        ),
        parameters={
            "type": "object",
            "properties": {
                "codes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "4-digit CTC codewords to look up",
                },
            },
            "required": ["codes"],
        },
        handler=handler,
    )
