"""Tests for meow.py with the network fully mocked.

The Transport helper swaps meow.requests for a scripted fake, so no test
talks to the internet. Enqueue responses in the order the API should
return them via transport.enqueue(), and inspect the recorded requests
via transport.calls.

Ported from pytest to plain unittest: no fixtures, no monkeypatch, no
capsys, no third-party imports. Stdlib only, so the suite can later run
under MicroPython's unittest with minimal changes.

What the suite locks in:

* Tool.to_json builds a valid OpenAI function schema (parameters with
  properties and required under function.parameters).
* Meow receives and stores its tools and uses them in find_tool.
* Tool result events go back into _in for the next tick; progress events
  go to out. With no tool calls requested, done() turns True.
* An unknown tool must not crash the loop; the error event names it.
* BashTool.run must survive commands containing quotes.
"""

import json
# import queue
import unittest
from collections import deque

import meow
from meow import API, BashTool, Meow, Tool, print_event
from meow import Queue, QueueEmpty

class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def close(self):
        pass


def snapshot(payload):
    # deep copy via a JSON round trip: the payload references the live
    # message history, which keeps growing after the request returns
    # (and micropython has no copy module)
    return json.loads(json.dumps(payload))


def user_message(content):
    return {"role": "user", "content": content}


def assistant_message(content="", tool_calls=None):
    message = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}]}


def tool_call(id, name, **arguments):
    return {
        "id": id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def drain(q):
    items = []
    while True:
        try:
            items.append(q.get_nowait())
        except QueueEmpty:
            return items


class EchoTool(Tool):
    """Deterministic tool so most tests do not need a shell."""

    def __init__(self):
        super().__init__("echo", {"text": {"type": "string"}}, ["text"])

    def run(self, text):
        return "echo: " + text


class Transport:
    """Scripted replacement for the requests module meow talks to.

    install() points meow.requests at the fake, restore() puts the real
    module back. Run per test from MeowTestCase.setUp.
    """

    def __init__(self):
        self.calls = []
        self.responses = deque([], 64)
        self._original = meow.requests

    def install(self):
        transport = self

        class FakeRequests:
            def post(self, url=None, headers=None, json=None, **kwargs):
                transport.calls.append(
                    {"url": url, "headers": headers, "json": snapshot(json)}
                )
                if not transport.responses:
                    raise AssertionError(
                        "unexpected HTTP request to %s: %s" % (url, json)
                    )
                return FakeResponse(transport.responses.popleft())

        meow.requests = FakeRequests()

    def restore(self):
        meow.requests = self._original

    def enqueue(self, payload):
        self.responses.append(payload)


class MeowTestCase(unittest.TestCase):
    """Shared plumbing: mocked transport plus fresh queues per test."""

    def setUp(self):
        self.transport = Transport()
        self.transport.install()
        self.addCleanup(self.transport.restore)
        self.inc = Queue()
        self.out = Queue()

    def make_api(self):
        return API(OPENAI_API_KEY="test-token", tools=[EchoTool()])


# ------------------------------------------------------------------ Tool

class ToolTests(unittest.TestCase):
    def test_tool_name(self):
        tool = Tool("echo", {"text": {"type": "string"}}, ["text"])
        self.assertEqual("echo", tool.name())

    def test_tool_to_json_openai_schema(self):
        # to_json must nest the parameters object under function.parameters;
        # properties and required scattered across the top-level dict are a
        # schema no OpenAI-compatible API accepts.
        tool = Tool("echo", {"text": {"type": "string"}}, ["text"])
        self.assertEqual(
            {
                "type": "function",
                "function": {
                    "name": "echo",
                    "parameters": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                    },
                },
            },
            tool.to_json(),
        )

    # same schema contract for the real tool
    def test_bash_tool_schema(self):
        self.assertEqual(
            {
                "type": "function",
                "function": {
                    "name": "bash",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "timeout": {"type": "integer"},
                        },
                        "required": ["command"],
                    },
                },
            },
            BashTool().to_json(),
        )


# ------------------------------------------------------------------- API

class ApiTests(MeowTestCase):
    def test_api_sends_expected_request(self):
        api = self.make_api()
        self.transport.enqueue(assistant_message("ok"))
        api.message(user_message("hello"))

        call = self.transport.calls[0]
        self.assertEqual(
            "https://api.z.ai/api/coding/paas/v4/chat/completions", call["url"]
        )
        self.assertEqual({"Authorization": "Bearer test-token"}, call["headers"])

        payload = call["json"]
        self.assertEqual("glm-5.3-flash", payload["model"])
        self.assertEqual([user_message("hello")], payload["messages"])
        self.assertEqual("auto", payload["tool_choice"])
        self.assertEqual(
            ["echo"], [t["function"]["name"] for t in payload["tools"]]
        )

    def test_api_custom_endpoint(self):
        api = API(
            OPENAI_API_KEY="k",
            OPENAI_HOST="http://localhost:1234",
            OPENAI_BASE_PATH="v1/chat/completions",
            OPENAI_MODEL="test-model",
        )
        self.transport.enqueue(assistant_message("ok"))
        api.message(user_message("hi"))

        self.assertEqual(
            "http://localhost:1234/v1/chat/completions",
            self.transport.calls[0]["url"],
        )
        self.assertEqual(
            "test-model", self.transport.calls[0]["json"]["model"]
        )

    def test_api_returns_last_message_and_keeps_history(self):
        api = self.make_api()
        self.transport.enqueue(assistant_message("first"))
        self.transport.enqueue(assistant_message("second"))

        self.assertEqual(
            {"role": "assistant", "content": "first"},
            api.message(user_message("one")),
        )
        self.assertEqual(
            {"role": "assistant", "content": "second"},
            api.message(user_message("two")),
        )

        self.assertEqual(
            [
                user_message("one"),
                {"role": "assistant", "content": "first"},
                user_message("two"),
            ],
            self.transport.calls[1]["json"]["messages"],
        )


# ------------------------------------------------------------------ Meow

class MeowTests(MeowTestCase):
    def test_tick_without_prompt_is_quiet(self):
        m = Meow(api=self.make_api(), _in=self.inc, out=self.out)

        m.tick()  # must not raise on an empty queue

        self.assertEqual([], self.transport.calls)
        self.assertEqual([], drain(self.out))
        self.assertIs(False, m.done())

    def test_loop(self):
        # the prompt echo on out is deliberately not asserted either way;
        # what matters is that the assistant reply arrives and the loop finishes
        m = Meow(api=self.make_api(), _in=self.inc, out=self.out)
        self.transport.enqueue(assistant_message("pong"))
        self.inc.put(user_message("ping"))

        m.tick()

        self.assertEqual(
            user_message("ping"), self.transport.calls[0]["json"]["messages"][0]
        )
        self.assertIn({"role": "assistant", "content": "pong"}, drain(self.out))
        self.assertIs(True, m.done())

    def test_tick_runs_tool_and_queues_result(self):
        # Meow must accept and store its tools; find_tool reads them from
        # the instance, not from a module level global.
        m = Meow(api=self.make_api(), _in=self.inc, out=self.out, tools=[EchoTool()])
        self.transport.enqueue(
            assistant_message(tool_calls=[tool_call("call_1", "echo", text="hi")])
        )
        self.inc.put(user_message("say hi"))

        m.tick()

        self.assertIs(False, m.done())

        events = drain(self.out)
        assistant = [e for e in events if e.get("role") == "assistant"]
        self.assertEqual(1, len(assistant))
        self.assertEqual("call_1", assistant[0]["tool_calls"][0]["id"])
        self.assertTrue(
            any(
                e.get("role") == "tool"
                and e.get("content", "").startswith("executing echo")
                for e in events
            )
        )

        # the actual tool result goes back into _in, not _out
        self.assertEqual(
            [{"role": "tool", "tool_call_id": "call_1", "content": "echo: hi"}],
            drain(self.inc),
        )

    def test_unknown_tool_reports_error(self):
        # an unknown tool must not crash the loop; the queued error event
        # has to name the missing tool.
        m = Meow(api=self.make_api(), _in=self.inc, out=self.out, tools=[EchoTool()])
        self.transport.enqueue(
            assistant_message(tool_calls=[tool_call("call_9", "does_not_exist")])
        )
        self.inc.put(user_message("use the missing tool"))

        m.tick()

        self.assertIs(False, m.done())
        results = drain(self.inc)
        self.assertEqual(1, len(results))
        self.assertEqual("tool", results[0]["role"])
        self.assertEqual("call_9", results[0]["tool_call_id"])
        self.assertTrue(results[0]["content"].startswith("tool failed"))
        self.assertIn("does_not_exist", results[0]["content"])

    def test_multiple_tool_calls_all_results_queued(self):
        m = Meow(api=self.make_api(), _in=self.inc, out=self.out, tools=[EchoTool()])
        self.transport.enqueue(
            assistant_message(
                tool_calls=[
                    tool_call("call_1", "echo", text="hi"),
                    tool_call("call_2", "echo", text="bye"),
                ]
            )
        )
        self.inc.put(user_message("greet twice"))

        m.tick()

        self.assertIs(False, m.done())
        self.assertEqual(
            [
                {"role": "tool", "tool_call_id": "call_1", "content": "echo: hi"},
                {"role": "tool", "tool_call_id": "call_2", "content": "echo: bye"},
            ],
            drain(self.inc),
        )

    def test_full_loop_tool_then_finish(self):
        m = Meow(api=self.make_api(), _in=self.inc, out=self.out, tools=[EchoTool()])
        tool_msg = {
            "role": "assistant",
            "content": "",
            "tool_calls": [tool_call("call_1", "echo", text="hi")],
        }
        self.transport.enqueue({"choices": [{"message": dict(tool_msg)}]})
        self.transport.enqueue(assistant_message("All done!"))

        self.inc.put(user_message("say hi"))
        m.tick()
        m.tick()

        self.assertEqual(2, len(self.transport.calls))
        follow_up = self.transport.calls[1]["json"]["messages"]
        self.assertEqual(tool_msg, follow_up[-2])
        self.assertEqual(
            {"role": "tool", "tool_call_id": "call_1", "content": "echo: hi"},
            follow_up[-1],
        )

        self.assertEqual(
            {"role": "assistant", "content": "All done!"}, drain(self.out)[-1]
        )
        self.assertIs(True, m.done())


# -------------------------------------------------------------- BashTool

class BashToolTests(unittest.TestCase):
    def test_bash_tool_run(self):
        self.assertEqual(
            "hello\nExit status: 0", BashTool().run(command="echo hello")
        )

    def test_bash_tool_reports_exit_status(self):
        result = BashTool().run(command="exit 3")
        self.assertTrue(result.endswith("Exit status: 3"), result)

    def test_bash_tool_handles_quotes(self):
        # the command is interpolated into /bin/bash -c <single quoted>, so
        # quotes inside the command must be escaped, not break the command
        command = "echo " + chr(34) + "it" + chr(39) + "s alive" + chr(34)
        result = BashTool().run(command=command)
        self.assertEqual("it" + chr(39) + "s alive" + "\nExit status: 0", result)


# ------------------------------------------------------------ print_event

class PrintEventTests(unittest.TestCase):
    def capture_print(self, **event):
        # sys.stdout is read-only on micropython (pinned qstr, cannot be
        # reassigned), so patch a print global in meow instead -- the same
        # attribute swap pattern the Transport helper uses for meow.requests.
        # Builtins are not module attributes on micropython, so fall back to
        # the real builtin print when meow has no print global yet.
        chunks = []
        had_patch = hasattr(meow, "print")
        original = getattr(meow, "print", print)
        meow.print = lambda *args: chunks.append(
            " ".join(str(a) for a in args) + "\n"
        )
        try:
            print_event(**event)
        finally:
            if had_patch:
                meow.print = original
            else:
                try:
                    delattr(meow, "print")
                except AttributeError:
                    meow.print = original
        return "".join(chunks)

    def test_print_event_outputs_content_and_reasoning(self):
        self.assertEqual(
            "hello\n", self.capture_print(role="assistant", content="hello")
        )
        self.assertEqual(
            "thinking\n",
            self.capture_print(role="assistant", content="", reasoning="thinking"),
        )


if __name__ == "__main__":
    unittest.main()
