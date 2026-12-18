from collections import OrderedDict
from threading import Lock
from time import monotonic


class SearchCache:
    def __init__(self, size=128, ttl=120):
        self.size = size
        self.ttl = ttl
        self.entries = OrderedDict()
        self.lock = Lock()

    def get(self, key):
        with self.lock:
            current = monotonic()
            for expired in [k for k, (until, _) in self.entries.items() if until <= current]:
                del self.entries[expired]
            found = self.entries.get(key)
            if found:
                self.entries.move_to_end(key)
                return found[1]

    def put(self, key, result):
        with self.lock:
            self.entries[key] = (monotonic() + self.ttl, result)
            self.entries.move_to_end(key)
            while len(self.entries) > self.size:
                self.entries.popitem(last=False)
