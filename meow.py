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

    def _log(self, body, t0, status, response):
        if not self._log_path:
            return
        t1 = time.time()
        record = {"seq": self._requests, "t_start": t0, "t_end": t1, "latency_s": t1 - t0,
                  "url": f"{self._host}/{self._base_path}", "status": status,
                  "request": body, "response": response}
        with open(self._log_path, "a") as f:
            f.write(json.dumps(record) + "\n")

    def message(self, data):
        self._messages.append(data)
        self._requests += 1
        if self._requests > self._max_requests:
            raise Exception(f"request cap {self._max_requests} reached")
        res = None
        body = {
            "model": self._model,
            "messages": self._messages,
            "tools": [t.to_json() for t in self._tools],
            "tool_choice": "auto",
        }
        t0 = time.time()
        try:
            res = requests.post(url=f"{self._host}/{self._base_path}", headers={
                          "Authorization": f"Bearer {self._token}",
                      },
                      json = body)
            data = res.json()
            self._log(body, t0, res.status_code, data)
            err = data.get('error')
            if err:
                raise Exception(err)
            last_message = data["choices"][0]["message"]
            self._messages.append(last_message)
            return last_message
        except Exception as e:
            raise e # will deal with it later
        finally:
            if res:
                res.close()        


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
            self._out.put(prompt)
            message = self._api.message(prompt)
            self._out.put(message)
            tool_calls = message.get("tool_calls", [])
            self.run_tools(tool_calls)
        except QueueEmpty as e:
            pass # ignoring empty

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
            with open(out_file) as f:
                output = f.read().strip()
        except Exception as e:
            return f"Failed to open file {out_file}: {e}"
        finally:
            os.remove(out_file)

        result = f"{output}\nExit status: {exit_code}"
        if not signal_num:
            return result
        return f"{result}\nKilled by signal {signal_num}"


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
              MEOW_MAX_REQUESTS=os.getenv("MEOW_MAX_REQUESTS"), tools=tools, **endpoint)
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
    def work(ms: int):
        work_finished.acquire()
        try:
            while not stop.is_set():
                try:
                    meow.tick()
                    stop.wait_ms(ms)
                except Exception as e:
                    print(e)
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
