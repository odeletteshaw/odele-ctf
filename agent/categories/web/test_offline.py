"""Offline test of the shared agent loop: a scripted fake model drives the real
http_request tool against the real local challenge. No API key, no network to a model.

Usage: python agent/categories/web/test_offline.py
"""

import secrets
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.loop import FLAG_PATTERN  # noqa: E402
from agent.offline import tool_call  # noqa: E402
from agent.categories.web import local  # noqa: E402


def main() -> None:
    flag = f"flag{{{secrets.token_hex(12)}}}"
    events = []

    # The fake model: first turn sends the SQLi, second turn reads the tool result
    # off the message list and reports the flag it contains.
    def fake_chat(messages, schemas):
        if not any(m["role"] == "tool" for m in messages):
            return SimpleNamespace(
                content="Trying an auth bypass.",
                tool_calls=[
                    tool_call(
                        "c1",
                        "http_request",
                        {
                            "method": "POST",
                            "path": "/login",
                            "headers": {"Content-Type": "application/x-www-form-urlencoded"},
                            "body": "username=admin'--&password=x",
                        },
                    )
                ],
            )
        last_tool = [m for m in messages if m["role"] == "tool"][-1]["content"]
        found = FLAG_PATTERN.search(last_tool)
        return SimpleNamespace(content=f"Done.\n{found.group(0)}", tool_calls=None)

    with patch("agent.loop.config.API_KEY", "offline"), patch("agent.loop.OpenAI"), \
            patch("agent.loop._openai_chat_fn", return_value=fake_chat):
        result = local.run_spec({"name": "sqli_login", "known_flag": flag},
                                max_turns=10, on_event=events.append)
    final_text, calls = result.final_text, result.tool_calls
    assert [e["node"] for e in events if e["type"] == "role" and e["status"] == "start"] == [
        "web-local", "web-review"]

    recovered = FLAG_PATTERN.findall(final_text)
    ok = bool(recovered) and recovered[-1] == flag
    print(f"tool calls: {calls}  recovered flag matches: {ok}")
    assert ok, f"expected {flag!r}, got {final_text!r}"
    print("PASS offline loop test")


if __name__ == "__main__":
    main()
