"""R3-0 seam test: the optional `memory` adapter in agent.loop is invoked around each
model call, in order, with the right payload — and the default (no adapter) is a
no-op with zero regression. No API key needed: a fake chat drives the loop.
"""

import unittest

from agent.loop import Memory, Tool, run_loop


class _Fn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _Call:
    def __init__(self, id_, name, arguments):
        self.id = id_
        self.function = _Fn(name, arguments)


class _Msg:
    def __init__(self, content, tool_calls=()):
        self.content = content
        self.tool_calls = tool_calls


class _ToolThenFinal:
    """Turn 1: call the `probe` tool (which prints the flag); turn 2: report the flag.

    Mirrors a real solve: a tool output surfaces the flag, the loop nudges "report it",
    then the model stops with the flag as its final text.
    """

    def __init__(self):
        self.calls = 0
        self.messages_seen = []

    def __call__(self, messages, schemas):
        self.calls += 1
        self.messages_seen.append(list(messages))
        if self.calls == 1:
            return _Msg("", (_Call("t1", "probe", "{}"),))
        return _Msg("flag{seam-ok}", ())


def _probe_tool():
    return Tool(
        name="probe",
        description="probe",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: "flag{seam-ok}",
    )


class RecordingMemory(Memory):
    def __init__(self):
        self.events = []
        self.n = 0

    def inject(self, messages, schemas):
        self.n += 1
        self.events.append(("inject", len(messages), len(schemas)))
        messages = list(messages)
        messages.append({"role": "user", "content": "[memory] retrieved"})
        return messages, {"marker": self.n}

    def record(self, ctx, response_text, tool_outputs):
        self.events.append(("record", ctx, response_text, list(tool_outputs)))


class TestMemorySeam(unittest.TestCase):
    def test_no_adapter_is_noop(self):
        chat = _ToolThenFinal()
        final_text, tool_calls = run_loop(
            chat, [_probe_tool()], "sys", "user", max_turns=4)
        self.assertEqual(final_text, "flag{seam-ok}")
        self.assertEqual(tool_calls, 1)
        self.assertEqual(chat.calls, 2)  # tool turn + final report turn

    def test_adapter_invoked_around_each_call(self):
        chat = _ToolThenFinal()
        mem = RecordingMemory()
        final_text, tool_calls = run_loop(
            chat, [_probe_tool()], "sys", "user", max_turns=4, memory=mem)
        self.assertEqual(final_text, "flag{seam-ok}")
        self.assertEqual(tool_calls, 1)

        # inject/record alternate, once per model turn, in order.
        kinds = [e[0] for e in mem.events]
        self.assertEqual(kinds, ["inject", "record", "inject", "record"])

        # Turn 1: tool output is captured; response text is empty (tool-call message).
        self.assertEqual(mem.events[1][0], "record")
        self.assertEqual(mem.events[1][1], {"marker": 1})
        self.assertEqual(mem.events[1][2], "")
        self.assertEqual(mem.events[1][3], [("probe", "flag{seam-ok}")])

        # Turn 2: final text, no tool output, and a fresh ctx threaded back.
        self.assertEqual(mem.events[3][1], {"marker": 2})
        self.assertEqual(mem.events[3][2], "flag{seam-ok}")
        self.assertEqual(mem.events[3][3], [])

        # The injected memory block reached the model both times.
        self.assertTrue(all(
            any(m.get("content") == "[memory] retrieved" for m in msgs)
            for msgs in chat.messages_seen))

    def test_broken_adapter_does_not_kill_solve(self):
        chat = _ToolThenFinal()

        class Broken(Memory):
            def inject(self, messages, schemas):
                raise RuntimeError("boom")

            def record(self, ctx, response_text, tool_outputs):
                raise RuntimeError("boom")

        final_text, _ = run_loop(
            chat, [_probe_tool()], "sys", "user", max_turns=4, memory=Broken())
        self.assertEqual(final_text, "flag{seam-ok}")


if __name__ == "__main__":
    unittest.main()
