"""Serve a synthetic memory review queue for browser tests."""
import json
import signal
import threading

from tests.test_memory_review import MemoryReviewHTTPTests
from tests.test_memory_synthesis import Model, item
from personal_vault.memory_synthesis import MemorySynthesis


def main():
    fixture = MemoryReviewHTTPTests()
    fixture.setUp()
    model = Model(lambda messages, previous: [
        item(messages[0], "回答风格偏好为直接简明。", topic="回答风格", kind="preference", usage="standing")
    ] if "直接" in messages[0]["text"] else [])
    MemorySynthesis(fixture.vault).run(model)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    print(json.dumps({'url': fixture.base_url}), flush=True)
    try:
        stop.wait()
    finally:
        fixture.tearDown()


if __name__ == '__main__':
    main()
