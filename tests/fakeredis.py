"""Tiny in-memory stand-in for the parts of redis-py the game uses.

Values come back as bytes and scan_iter yields bytes keys, like the real client
built with redis.from_url() (no decode_responses).
"""
import fnmatch


class FakeRedis:
    def __init__(self):
        self.store = {}

    @staticmethod
    def _b(value):
        if isinstance(value, bytes):
            return value
        return str(value).encode("utf-8")

    def get(self, key):
        return self.store.get(self._b(key).decode())

    def set(self, key, value):
        self.store[self._b(key).decode()] = self._b(value)
        return True

    def delete(self, *keys):
        n = 0
        for key in keys:
            n += self.store.pop(self._b(key).decode(), None) is not None
        return n

    def scan_iter(self, match="*"):
        for key in list(self.store):
            if fnmatch.fnmatchcase(key, match):
                yield key.encode("utf-8")

    def keys(self, pattern="*"):
        return list(self.scan_iter(pattern))

    # Enough of redis-py's transaction() for read-modify-write helpers: the
    # callback gets a "pipeline" (here just this object) and calls multi() before writing.
    def multi(self):
        pass

    def transaction(self, func, *watches, **kwargs):
        func(self)
        return []
