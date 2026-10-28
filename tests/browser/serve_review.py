"""Serve a synthetic memory review queue for browser tests."""
import json
import signal
import threading

from tests.test_memory_review import MemoryReviewHTTPTests


def main():
    fixture = MemoryReviewHTTPTests()
    fixture.setUp()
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
