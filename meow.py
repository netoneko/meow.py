from concurrent.futures import ThreadPoolExecutor
import time
import queue
import os
import sys

class API:
    def __init__(self, **kwargs):
        pass

    def message(self, prompt):
        return "pong"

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
#        print(f"tick {self._ticks}")
        self._ticks += 1

        try:
            prompt = self._in.get_nowait()
            value = self._api.message(prompt)
            self._out.put(value)
        except queue.Empty as e:
            pass # ignoring empty

if __name__ == "__main__":
    api = API()
    incoming = queue.Queue()
    out = queue.Queue()
    meow = Meow(api=api, _in=incoming, out=out)

    def work(ms: int):
        while True:
            try:
                meow.tick()
                time.sleep(ms / 1000)
            except Exception as e:
                print(e)

    pool = ThreadPoolExecutor(max_workers=1)
    pool.submit(work, 100)

    line = input("meow > ").strip()
    incoming.put(line)

    while not meow.done():
        try:
            event = out.get(block=True, timeout=1)
            print(event)
        except Exception as e:
            pass

    print("shutting down...")
    pool.shutdown()
