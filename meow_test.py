"""Tests for meow.py with the network fully mocked.

The transport fixture replaces requests.post with a scripted fake, so no
test talks to the internet. Enqueue responses in the order the API should
return them, and inspect the recorded requests via transport.calls.

Fix meow.py until this suite is green. Failures carrying a BROKEN comment
point at the current bugs:

* Tool.to_json must build a valid OpenAI function schema (parameters with
  properties and required under function.parameters).
* Meow must receive and store its tools and use them in find_tool, instead
  of reading a module level global that only exists under __main__.
* Tool result events go back into _in for the next tick; progress events
  go to out. With no tool calls requested, done() turns True.
* An unknown tool must not crash the loop.
* BashTool.run must survive commands containing quotes.
"""

import copy
import json
import queue
from collections import deque
from types import SimpleNamespace

import pytest

import meow
from meow import API, BashTool, Meow, Tool, print_event


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def close(self):
        pass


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
        except queue.Empty:
            return items


class EchoTool(Tool):
    """Deterministic tool so most tests do not need a shell."""

    def __init__(self):
        super().__init__("echo", {"text": {"type": "string"}}, ["text"])

    def run(self, text):
        return f"echo: {text}"


@pytest.fixture()
def transport(monkeypatch):
    """Scripted replacement for requests.post."""
    calls = []
    responses = deque()

    def post(url=None, headers=None, json=None, **kwargs):
        # deep copy: the payload references the live message history,
        # which keeps growing after the request returns
        calls.append({"url": url, "headers": headers, "json": copy.deepcopy(json)})
        if not responses:
            raise AssertionError(f"unexpected HTTP request to {url}: {json}")
        return FakeResponse(responses.popleft())

    handle = SimpleNamespace(calls=calls, responses=responses, enqueue=responses.append)
    monkeypatch.setattr(meow.requests, "post", post)
    return handle


@pytest.fixture()
def api(transport):
    return API(OPENAI_API_KEY="test-token", tools=[EchoTool()])


@pytest.fixture()
def inc():
    return queue.Queue()


@pytest.fixture()
def out():
    return queue.Queue()


# ------------------------------------------------------------------ Tool

def test_tool_name():
    tool = Tool("echo", {"text": {"type": "string"}}, ["text"])
    assert tool.name() == "echo"


# BROKEN: to_json must nest the parameters object under function.parameters;
# right now properties and required are scattered across the top-level dict,
# which no OpenAI-compatible API accepts.
def test_tool_to_json_openai_schema():
    tool = Tool("echo", {"text": {"type": "string"}}, ["text"])
    assert tool.to_json() == {
        "type": "function",
        "function": {
            "name": "echo",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
    }


# BROKEN: same schema contract for the real tool.
def test_bash_tool_schema():
    assert BashTool().to_json() == {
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
    }


# ------------------------------------------------------------------- API

def test_api_sends_expected_request(api, transport):
    transport.enqueue(assistant_message("ok"))
    api.message(user_message("hello"))

    call = transport.calls[0]
    assert call["url"] == "https://api.z.ai/api/coding/paas/v4/chat/completions"
    assert call["headers"] == {"Authorization": "Bearer test-token"}

    payload = call["json"]
    assert payload["model"] == "glm-5.3-flash"
    assert payload["messages"] == [user_message("hello")]
    assert payload["tool_choice"] == "auto"
    assert [t["function"]["name"] for t in payload["tools"]] == ["echo"]


def test_api_custom_endpoint(transport):
    api = API(
        OPENAI_API_KEY="k",
        OPENAI_HOST="http://localhost:1234",
        OPENAI_BASE_PATH="v1/chat/completions",
        OPENAI_MODEL="test-model",
    )
    transport.enqueue(assistant_message("ok"))
    api.message(user_message("hi"))

    assert transport.calls[0]["url"] == "http://localhost:1234/v1/chat/completions"
    assert transport.calls[0]["json"]["model"] == "test-model"

def test_api_returns_last_message_and_keeps_history(api, transport):
    transport.enqueue(assistant_message("first"))
    transport.enqueue(assistant_message("second"))

    assert api.message(user_message("one")) == {"role": "assistant", "content": "first"}
    assert api.message(user_message("two")) == {"role": "assistant", "content": "second"}

    assert transport.calls[1]["json"]["messages"] == [
        user_message("one"),
        {"role": "assistant", "content": "first"},
        user_message("two"),
    ]


# ------------------------------------------------------------------ Meow

def test_tick_without_prompt_is_quiet(api, transport, inc, out):
    m = Meow(api=api, _in=inc, out=out)

    m.tick()  # must not raise on an empty queue

    assert transport.calls == []
    assert drain(out) == []
    assert m.done() is False


def test_loop(api, transport, inc, out):
    # the prompt echo on out is deliberately not asserted either way;
    # what matters is that the assistant reply arrives and the loop finishes
    m = Meow(api=api, _in=inc, out=out)
    transport.enqueue(assistant_message("pong"))
    inc.put(user_message("ping"))

    m.tick()

    assert user_message("ping") == transport.calls[0]["json"]["messages"][0]
    assert {"role": "assistant", "content": "pong"} in drain(out)
    assert m.done() is True


# BROKEN: Meow must accept and store its tools; find_tool currently reads a
# module level tools global that only exists under __main__, so any tool
# call dies with NameError (and Meow(tools=...) does not even exist).
def test_tick_runs_tool_and_queues_result(api, transport, inc, out):
    m = Meow(api=api, _in=inc, out=out, tools=[EchoTool()])
    transport.enqueue(assistant_message(tool_calls=[tool_call("call_1", "echo", text="hi")]))
    inc.put(user_message("say hi"))

    m.tick()

    assert m.done() is False

    events = drain(out)
    assistant = [e for e in events if e.get("role") == "assistant"]
    assert len(assistant) == 1
    assert assistant[0]["tool_calls"][0]["id"] == "call_1"
    assert any(
        e.get("role") == "tool" and e.get("content", "").startswith("executing echo")
        for e in events
    )

    # the actual tool result goes back into _in, not _out
    assert drain(inc) == [
        {"role": "tool", "tool_call_id": "call_1", "content": "echo: hi"},
    ]


# BROKEN: an unknown tool must not crash the loop; the queued error event
# has to name the missing tool.
def test_unknown_tool_reports_error(api, transport, inc, out):
    m = Meow(api=api, _in=inc, out=out, tools=[EchoTool()])
    transport.enqueue(assistant_message(tool_calls=[tool_call("call_9", "does_not_exist")]))
    inc.put(user_message("use the missing tool"))

    m.tick()

    assert m.done() is False
    results = drain(inc)
    assert len(results) == 1
    assert results[0]["role"] == "tool"
    assert results[0]["tool_call_id"] == "call_9"
    assert results[0]["content"].startswith("tool failed")
    assert "does_not_exist" in results[0]["content"]


def test_multiple_tool_calls_all_results_queued(api, transport, inc, out):
    m = Meow(api=api, _in=inc, out=out, tools=[EchoTool()])
    transport.enqueue(assistant_message(tool_calls=[
        tool_call("call_1", "echo", text="hi"),
        tool_call("call_2", "echo", text="bye"),
    ]))
    inc.put(user_message("greet twice"))

    m.tick()

    assert m.done() is False
    assert drain(inc) == [
        {"role": "tool", "tool_call_id": "call_1", "content": "echo: hi"},
        {"role": "tool", "tool_call_id": "call_2", "content": "echo: bye"},
    ]


def test_full_loop_tool_then_finish(api, transport, inc, out):
    m = Meow(api=api, _in=inc, out=out, tools=[EchoTool()])
    tool_msg = {
        "role": "assistant",
        "content": "",
        "tool_calls": [tool_call("call_1", "echo", text="hi")],
    }
    transport.enqueue({"choices": [{"message": dict(tool_msg)}]})
    transport.enqueue(assistant_message("All done!"))

    inc.put(user_message("say hi"))
    m.tick()
    m.tick()

    assert len(transport.calls) == 2
    follow_up = transport.calls[1]["json"]["messages"]
    assert follow_up[-2] == tool_msg
    assert follow_up[-1] == {"role": "tool", "tool_call_id": "call_1", "content": "echo: hi"}

    assert drain(out)[-1] == {"role": "assistant", "content": "All done!"}
    assert m.done() is True


# -------------------------------------------------------------- BashTool

def test_bash_tool_run():
    assert BashTool().run(command="echo hello") == "hello\nExit status: 0"


def test_bash_tool_reports_exit_status():
    assert BashTool().run(command="exit 3").endswith("Exit status: 3")


# BROKEN: the command is interpolated into /bin/bash -c <single quoted>,
# which falls apart as soon as the command itself contains a quote.
def test_bash_tool_handles_quotes():
    command = "echo " + chr(34) + "it" + chr(39) + "s alive" + chr(34)
    result = BashTool().run(command=command)
    assert result == "it" + chr(39) + "s alive" + "\nExit status: 0"


# ------------------------------------------------------------ print_event

def test_print_event_outputs_content_and_reasoning(capsys):
    print_event(**{"role": "assistant", "content": "hello"})
    assert capsys.readouterr().out == "hello\n"

    print_event(**{"role": "assistant", "content": "", "reasoning": "thinking"})
    assert capsys.readouterr().out == "thinking\n"
