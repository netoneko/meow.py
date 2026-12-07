import pytest
from meow import Meow, API
import queue

class MockAPI(API):
    pass

@pytest.fixture()
def api():
    return MockAPI()

@pytest.fixture()
def inc():
    return queue.Queue()

@pytest.fixture()
def out():
    return queue.Queue()

def test_loop(api, inc, out):
    assert api != None

    m = Meow(api=api, _in=inc, out=out)
    inc.put("ping")
    m.tick()
    assert "pong" == out.get()
