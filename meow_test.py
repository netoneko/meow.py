import pytest
from meow import Meow, API

class MockAPI(API):
    pass

@pytest.fixture()
def api():
    return MockAPI()

def test_loop(api):
    assert api != None

    m = Meow(api=api)
    res = m.tick("ping")
    assert res != none
