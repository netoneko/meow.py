from concurrent.futures import ThreadPoolExecutor
import time
import queue
import os
import sys
import requests
import json
import threading

class Tool:
    def __init__(self, name, params, required):
        self._name = name
        self._params = params
        self._required = required

    def to_json(self):
        return {
            "type": "function",
            "function": {
                "name": self._name,
                "properties": self._params,
            },
            "required": self._required,
        }

class API:
    def __init__(self, **kwargs):
        self._token = kwargs.get("OPENAI_API_KEY")
        self._host = kwargs.get("OPENAI_HOST", "https://api.z.ai")
        self._model = kwargs.get("OPENAI_MODEL", "glm-5.3-flash")
        self._base_path = kwargs.get("OPENAI_BASE_PATH", "api/coding/paas/v4/chat/completions")
        self._messages = []
        self._tools = kwargs.get("tools", [])

    def message(self, prompt):
        self._messages.append({
                                  "role": "user",
                                  "content": prompt,
                              })

        try:
            res = requests.post(url=f"{self._host}/{self._base_path}", headers={
                          "Authorization": f"Bearer {self._token}",
                      },
                      json = {
                          "model": self._model,
                          "messages": self._messages,
                          "tools": [t.to_json() for t in self._tools],
                          "tool_choice": "auto",
                      })
            data = res.json()
            print(data)
            last_message = data["choices"][0]["message"]
            self._messages.append(last_message)
            return last_message
        except Exception as e:
            raise e # will deal with it later
        

class Meow:
    def __init__(self, api=None, _in=None, out=None):
        self._api = api
        self._ticks = 0
        self._in = _in
        self._out =out
        self._done = False

    def done(self):
        return self._done
    
    def tick(self):
        self._ticks += 1

        try:
            prompt = self._in.get_nowait()
            message = self._api.message(prompt)
            self._out.put(message)
            tool_calls = message.get("tool_calls", [])

            if len(tool_calls) == 0:
                self._done = True

            for tool_call in tool_calls:
                print(tool_call)
                tool = find_tool(tool_call["name"])
                params = tool_call["parameters"]
                tool.run(**params)
                
        except queue.Empty as e:
            pass # ignoring empty

    def find_tool(self):
        return self._api._tools[0]

class BashTool(Tool):
    def __init__(self):
        super().__init__("bash", [{
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                    },
                    "timeout": {
                        "type": "integer",
                    }
                }
             }], ["command"])

    def run(self, command: str, timeout: int):
        print(f"command={command} timeout={timeout}")
        return "oof"
        

if __name__ == "__main__":
    tools = [BashTool()]
    api = API(OPENAI_API_KEY=os.environ.get("OPENAI_API_KEY"), tools=tools)
    incoming = queue.Queue()
    out = queue.Queue()
    meow = Meow(api=api, _in=incoming, out=out)

    stop = threading.Event()
    def work(ms: int):
        while not stop.is_set():
            try:
                meow.tick()
                stop.wait(ms / 1000)
            except Exception as e:
                print(e)

    pool = ThreadPoolExecutor(max_workers=1)
    pool.submit(work, 100)

    line = input().strip()
    incoming.put(line)

    print("processing request...")
    while not stop.is_set():
        print('draining')
        try:
            event = out.get(block=True, timeout=1)
            print(json.dumps(event, 2, 2))
        except Exception as e:
            pass
        finally:
            if meow.done():
                stop.set() 


    print("shutting down...")
    pool.shutdown(wait=True)
