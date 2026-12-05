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
    def __init__(self, api=None, incoming=None, out=None):
        self._api = api
        self._ticks = 0
        self._incoming = incoming
        self._out =out
    
    def tick(self):
#        print(f"tick {self._ticks}")
        self._ticks += 1

        try:
            prompt = self._incoming.get_nowait()
            value = api.message(prompt)
            self._out.put(value)
        except queue.Empty as e:
            pass # ignoring empty

if __name__ == "__main__":
    api = API()
    incoming = queue.Queue()
    meow = Meow(api=api, incoming=incoming)

    def work(ms: int):
        while True:
            try:
                meow.tick()
                time.sleep(ms / 1000)
            except Exception as e:
                print(e)

    pool = ThreadPoolExecutor(max_workers=1)
    pool.submit(work, 100)

    while True:
        line = input("meow > ").strip()
        if line == "/exit":
            break
        incoming.put(line)

    print("shutting down...")
    pool.shutdown()
