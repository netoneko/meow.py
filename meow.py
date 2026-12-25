import time
import os
import sys
import time
import requests
import json
import _thread

class QueueEmpty(Exception):
    pass

class Queue:
    def __init__(self):
        self._q = []
        self._lock = _thread.allocate_lock() 

    def put(self, item):
        with self._lock:
            self._q.append(item)

    def __len__(self):
        with self._lock:
           return len(self._q)

    def get(self, **kwargs):
        return self.get_nowait()

    def get_nowait(self):
        with self._lock:
            if len(self._q) == 0:
                raise QueueEmpty()
            return self._q.pop(0)

class Tool:
    def __init__(self, name, params, required):
        self._name = name
        self._params = params
        self._required = required

    def name(self):
        return self._name

    def to_json(self):
        return {
            "type": "function",
            "function": {
                "name": self._name,
                "parameters": {
                    "type": "object",
                    "properties": self._params,
                    "required": self._required,
                },
            },
        }

class API:
    def __init__(self, **kwargs):
        self._token = kwargs.get("OPENAI_API_KEY")
        self._host = kwargs.get("OPENAI_HOST", "https://api.z.ai")
        self._model = kwargs.get("OPENAI_MODEL", "glm-5.3-flash")
        self._base_path = kwargs.get("OPENAI_BASE_PATH", "api/coding/paas/v4/chat/completions")
        self._messages = []
        self._tools = kwargs.get("tools", [])
        # One JSON line per round trip: request body, response, timing. Never the Authorization header.
        self._log_path = kwargs.get("MEOW_LOG")
        self._max_requests = int(kwargs.get("MEOW_MAX_REQUESTS") or 60)
        self._requests = 0
        # Compaction: when the last response's prompt + completion tokens reach this, summarize the earlier turns
        # before sending the next message (0 = never). The summary request keeps the tools and the history as its
        # prefix, so the server serves it from its prompt cache.
        self._compact_at = int(kwargs.get("MEOW_COMPACT_AT") or 0)
        self._compact_max_tokens = int(kwargs.get("MEOW_COMPACT_MAX_TOKENS") or 400)
        # summary (default): the model summarizes the earlier turns before the next request. bg: the same summary,
        # made in the background on a second server slot (below).
        self._compact_mode = kwargs.get("MEOW_COMPACT_MODE") or "summary"
        # bg mode: two server slots (llama-server -np 2). The conversation lives on self._slot; when a reply with a
        # tool call reaches the trigger, a background thread summarizes on that slot (its cache holds the history)
        # and prefills the compacted base on the other slot while the tool runs. The next turn waits for it, then
        # goes to the other slot as base + that reply + the tool result.
        self._slot = 0
        self._bg = None  # (thread, result dict) while a background compaction is in flight
        self._instruction_text = None  # the user's instruction as first given, before any summary was attached
        self._last_total = 0
        self._compactions = 0

    def _log(self, body, t0, status, response, kind="turn"):
        if not self._log_path:
            return
        t1 = time.time()
        record = {"seq": self._requests, "kind": kind, "t_start": t0, "t_end": t1, "latency_s": t1 - t0,
                  "url": f"{self._host}/{self._base_path}", "status": status,
                  "request": body, "response": response}
        with open(self._log_path, "a") as f:
            f.write(json.dumps(record) + "\n")

    def _post(self, body, kind):
        t0 = time.time()
        res = requests.post(url=f"{self._host}/{self._base_path}", headers={
                                "Authorization": f"Bearer {self._token}",
                            }, json=body)
        try:
            data = res.json()
            self._log(body, t0, res.status_code, data, kind)
            err = data.get('error')
            if err:
                raise Exception(err)
            usage = data.get("usage") or {}
            if kind == "turn":
                self._last_total = usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
            return data["choices"][0]["message"]
        finally:
            res.close()

    def _summarize(self):
        """Replace the turns between the instruction and the last assistant message with a summary."""
        msgs = self._messages
        first_user = next((i for i, m in enumerate(msgs) if m.get("role") == "user"), None)
        last_asst = max((i for i, m in enumerate(msgs) if m.get("role") == "assistant"), default=None)
        if first_user is None or last_asst is None or last_asst <= first_user + 1:
            return  # nothing between the instruction and the last turn to summarize
        # The history up to the last assistant message ends with tool results, so it is a valid conversation;
        # same tools, so the prefix is a cache hit.
        body = {
            "model": self._model,
            "messages": msgs[:last_asst] + [{"role": "user", "content": (
                "Pause the task. Summarize the progress so far for yourself, to continue from: the commands run "
                "and the key facts their output showed, what is established, and what remains to do. Be brief; "
                "plain text, no tool calls.")}],
            "tools": [t.to_json() for t in self._tools],
            "tool_choice": "none",
            # a thinking model spends the whole budget reasoning and leaves content empty: ask for the answer only
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": self._compact_max_tokens,
        }
        summary = self._summary_text(self._post(body, "compact"))
        instruction = dict(msgs[first_user])
        instruction["content"] = f"{instruction['content']}\n\nProgress so far (summary of earlier steps):\n{summary}"
        last = {k: v for k, v in msgs[last_asst].items() if k != "reasoning_content"}
        self._messages = msgs[:first_user] + [instruction, last] + msgs[last_asst + 1:]
        self._compactions += 1

    def _summary_request(self, history, slot):
        body = {
            "model": self._model,
            "messages": history + [{"role": "user", "content": (
                "Pause the task. Summarize the progress so far for yourself, to continue from: the commands run "
                "and the key facts their output showed, what is established, and what remains to do. Be brief; "
                "plain text, no tool calls.")}],
            "tools": [t.to_json() for t in self._tools],
            "tool_choice": "none",
            # a thinking model spends the whole budget reasoning and leaves content empty: ask for the answer only
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": self._compact_max_tokens,
        }
        if slot is not None:
            body["id_slot"] = slot
        return self._summary_text(self._post(body, "compact-summary"))

    @staticmethod
    def _summary_text(msg):
        """The summary's content, or its reasoning when the content is empty (cut off while still thinking)."""
        return (msg.get("content") or "").strip() or (msg.get("reasoning_content") or "").strip()

    def _bg_start(self):
        """Start the background compaction for the reply just received (the last message)."""
        msgs = list(self._messages)
        first_user = next((i for i, m in enumerate(msgs) if m.get("role") == "user"), None)
        if first_user is None or len(msgs) - 1 <= first_user + 1:
            return
        spare = 1 - self._slot
        result = {}
        if self._instruction_text is None:
            self._instruction_text = msgs[first_user].get("content") or ""
        instruction_text = self._instruction_text

        def work():
            try:
                t0 = time.time()
                summary = self._summary_request(msgs[:-1], self._slot)
                instruction = dict(msgs[first_user])
                instruction["content"] = f"{instruction_text}\n\nProgress so far (summary of earlier steps):\n{summary}"
                base = msgs[:first_user] + [instruction]
                t1 = time.time()
                self._post({"model": self._model, "messages": base, "tools": [t.to_json() for t in self._tools],
                            "tool_choice": "auto", "max_tokens": 0, "id_slot": spare}, "compact-prefill")
                result.update(base=base, spare=spare, summary_s=t1 - t0, prefill_s=time.time() - t1)
            except Exception as e:
                result["error"] = repr(e)

        th = _thread.allocate_lock()
        th.acquire()

        def run():
            try:
                work()
            finally:
                th.release()

        _thread.start_new_thread(run, ())
        self._bg = (th, result)

    def _bg_finish(self):
        """Wait for the background compaction and switch the conversation to the prepared slot."""
        th, result = self._bg
        self._bg = None
        t0 = time.time()
        th.acquire()
        wait_s = time.time() - t0
        self._log({"compact": "bg", "wait_s": wait_s, **{k: v for k, v in result.items() if k != "base"}},
                  t0, 0, {}, "compact-switch")
        if "base" not in result:
            return  # failed: keep going on the current slot
        reply = self._messages[-1]
        self._messages = result["base"] + [reply]
        self._slot = result["spare"]
        self._compactions += 1

    def message(self, data):
        if self._compact_mode == "bg":
            if self._bg:
                self._bg_finish()
        elif self._compact_at and self._last_total >= self._compact_at:
            self._summarize()
        self._messages.append(data)
        self._requests += 1
        if self._requests > self._max_requests:
            raise RequestCap(f"request cap {self._max_requests} reached")
        body = {
            "model": self._model,
            "messages": self._messages,
            "tools": [t.to_json() for t in self._tools],
            "tool_choice": "auto",
        }
        if self._compact_mode == "bg":
            body["id_slot"] = self._slot
        try:
            last_message = self._post(body, "turn")
        except Exception:
            self._messages.pop()  # the worker retries this turn (Meow.tick puts it back): send it once
            raise
        self._messages.append(last_message)
        if (self._compact_mode == "bg" and self._compact_at and self._last_total >= self._compact_at
                and last_message.get("tool_calls")):
            self._bg_start()
        return last_message


class Meow:
    def __init__(self, api=None, _in=None, out=None, tools=None):
        self._api = api
        self._ticks = 0
        self._in = _in
        self._out =out
        self._done = False
        self._tools = tools

    def done(self):
        return self._done
    
    def tick(self):
        self._ticks += 1

        try:
            prompt = self._in.get_nowait()
        except QueueEmpty as e:
            return # ignoring empty
        self._out.put(prompt)
        try:
            message = self._api.message(prompt)
        except RequestCap:
            raise
        except Exception:
            # Put the turn back so the worker retries it: dropped, the session had nothing left to do
            # and idled until the caller's timeout (a log write that failed on a full disk did that).
            self._in.put(prompt)
            raise
        self._out.put(message)
        tool_calls = message.get("tool_calls", [])
        self.run_tools(tool_calls)

    def run_tools(self, tool_calls):
        if len(tool_calls) == 0:
            self._done = True

        for tool_call in tool_calls:
            event = None
            try:
#                print(tool_call)
                func = tool_call["function"]
                tool = self.find_tool(func["name"])
                if not tool:
                    raise Exception(f"tool {func.get("name")} not found")

                params = json.loads(func.get("arguments", "{}"))
                # this is a fake event for printing 
                self._out.put({
                                  "role": "tool",
                                  "content": f"executing {tool.name()} with arguments {params}"
                              })
                
                result = tool.run(**params)
                event = {
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": result,
                }

            except Exception as e:
                event = {
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": f"tool failed: {e}",
                }
            finally:
                # print(event)
                self._in.put(event)
                # we are not putting it into self._out because it will be processed on the next tick

    def find_tool(self, name):
        for tool in self._tools:
            if name == tool.name():
                return tool

class BashTool(Tool):
    def __init__(self, name="bash", shell="/bin/bash"):
        self._name = name
        self._shell = shell
        self._params = {
                 "command": {
                    "type": "string",
                },
                "timeout": {
                    "type": "integer",
                },
            }
        self._required = ["command"]

    def wrap_command(self, command: str):
        escaped = command.replace("'", "'\\''")
        out_file = f"/tmp/meow.py-{time.time_ns()}.out"
        return (out_file, f"env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=$HOME {self._shell} -c '{escaped}' > {out_file} 2>&1")

    # timeout is ignored
    def run(self, command: str, timeout=None):
        # print(f"command={command} timeout={timeout}")
        out_file, wrapped_command = self.wrap_command(command)
        status = os.system(wrapped_command)
        exit_code = status >> 8 # magic number
        signal_num = status & 0x7f # non zero if killed

        output = ""
        try:
            with open(out_file, errors="replace") as f:  # binary output (a download) must not fail the tool
                output = f.read().strip()
        except Exception as e:
            return f"Failed to open file {out_file}: {e}"
        finally:
            os.remove(out_file)

        # MEOW_TOOL_MAX_CHARS: keep the head and tail of a long output, so one page dump cannot fill the context
        cap = int(os.getenv("MEOW_TOOL_MAX_CHARS") or 0)
        if cap and len(output) > cap:
            output = (f"{output[:cap // 2]}\n[... {len(output) - cap} of {len(output)} characters cut: "
                      f"use grep, sed -n or head/tail to read the part you need ...]\n{output[-cap // 2:]}")
        result = f"{output}\nExit status: {exit_code}"
        if not signal_num:
            return result
        return f"{result}\nKilled by signal {signal_num}"


class RequestCap(Exception):
    """MEOW_MAX_REQUESTS reached: the session ends (the worker loop would otherwise retry forever)."""


class ThreadingEvent():
    def __init__(self):
        self._is_set = False
        self._lock = _thread.allocate_lock()

    def set(self):
        with self._lock:
            self._is_set = True

    def is_set(self):
        with self._lock:
            return self._is_set

    def wait_ms(self, milliseconds):
        time.sleep(milliseconds / 1000)

def print_event(**event):
#    print(event)
    role = event.get('role')
    content = event.get('content')
    reasoning = event.get('reasoning')
    if reasoning:
        print(reasoning)
    if content:
        print(content)

def find_shell(shell_env, path_env, shell_options):
    for shell in shell_options:
        for d in path_env.split(":"):
            try:
                possible_shell_path = f"{d}/{shell}"
                if os.stat(possible_shell_path):
                    return (shell, possible_shell_path)
            except Exception as e:
                # file not found
                pass

    # would resolve to (sh, /bin/sh) on the most basic system
    return (shell_env.split("/")[-1], shell_env)


if __name__ == "__main__":
    shell_name, shell = find_shell(shell_env=os.getenv("SHELL", "/bin/sh"),
                                   path_env=os.getenv("PATH", "/usr/local/bin:/usr/bin:/bin"),
                                   shell_options=["bash", "zsh", "sh"])
    tools = [BashTool(name=shell_name, shell=shell)]
    endpoint = {k: os.getenv(k) for k in ("OPENAI_HOST", "OPENAI_MODEL", "OPENAI_BASE_PATH") if os.getenv(k)}
    api = API(OPENAI_API_KEY=os.getenv("OPENAI_API_KEY"), MEOW_LOG=os.getenv("MEOW_LOG"),
              MEOW_MAX_REQUESTS=os.getenv("MEOW_MAX_REQUESTS"), MEOW_COMPACT_AT=os.getenv("MEOW_COMPACT_AT"),
              MEOW_COMPACT_MAX_TOKENS=os.getenv("MEOW_COMPACT_MAX_TOKENS"),
              MEOW_COMPACT_MODE=os.getenv("MEOW_COMPACT_MODE"),
              tools=tools, **endpoint)
    # Optional system prompt, read from the file MEOW_SYSTEM names; none by default.
    system_path = os.getenv("MEOW_SYSTEM")
    if system_path:
        with open(system_path) as f:
            api._messages.append({"role": "system", "content": f.read().strip()})
    incoming = Queue()
    out = Queue()
    meow = Meow(api=api, _in=incoming, out=out, tools=tools)

    stop = ThreadingEvent()
    work_finished = _thread.allocate_lock()
    # MEOW_MAX_ERRORS: consecutive failed turns (server errors, a log that cannot be written) before
    # the session ends, waiting a second longer after each; a success resets the count.
    max_errors = int(os.getenv("MEOW_MAX_ERRORS") or 5)
    def work(ms: int):
        work_finished.acquire()
        errors = 0
        try:
            while not stop.is_set():
                try:
                    meow.tick()
                    errors = 0
                    stop.wait_ms(ms)
                except RequestCap as e:
                    print(e)
                    stop.set()
                except Exception as e:
                    errors += 1
                    print(f"turn failed ({errors}/{max_errors}): {e}")
                    if errors >= max_errors:
                        print("too many failed turns, ending the session")
                        stop.set()
                    else:
                        stop.wait_ms(1000 * errors)
        finally:
            work_finished.release()

    
    _thread.start_new_thread(work, (100,))

    line = input().strip()
    incoming.put({
                     "role": "user",
                     "content": line,
                 })

    print("processing request...")
    while not stop.is_set():
#        print('draining')
        try:
            event = out.get()
            print_event(**event)
        except QueueEmpty as e:
            stop.wait_ms(1000)
        except Exception as e:
            print(e)
        finally:
            if meow.done() and len(out) == 0:
                stop.set() 


    print("shutting down...")
    sys.exit(0)
