"""What gets bought and how often, for /fav and inline autosuggest.

Stored as a small JSON file (default /data/history.json, a volume on the NAS):
  {"items": {"milk": {"name": "Milk", "added": 9, "bought": 7, "bought_at": [ts, ...]}},
   "users": [telegram user ids seen in allowed chats]}
"""
import json
import os
import tempfile
import time

from .core import norm

KEEP_TIMES = 12          # purchase timestamps kept per item, for "due again"
DAY = 86400


class History:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        self.data = {"items": {}, "users": []}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    loaded = json.load(f)
                self.data["items"] = dict(loaded.get("items", {}))
                self.data["users"] = list(loaded.get("users", []))
            except (OSError, ValueError):
                pass  # unreadable file: start fresh rather than crash

    # ---------- recording ----------

    def _entry(self, name):
        key = norm(name)
        entry = self.data["items"].setdefault(key, {"name": " ".join(name.split()), "added": 0,
                                                    "bought": 0, "bought_at": []})
        return entry

    def added(self, names):
        for name in names:
            self._entry(name)["added"] += 1
        self.save()

    def bought(self, names):
        now = self.clock()
        for name in names:
            entry = self._entry(name)
            entry["bought"] += 1
            entry["bought_at"] = (entry["bought_at"] + [now])[-KEEP_TIMES:]
        self.save()

    def seed(self, names):
        """First run: count what's already in Home Assistant once each."""
        if self.data["items"]:
            return False
        for name in names:
            self._entry(name)["added"] += 1
        self.save()
        return True

    def saw_user(self, user_id):
        if user_id not in self.data["users"]:
            self.data["users"].append(user_id)
            self.save()

    def knows_user(self, user_id):
        return user_id in self.data["users"]

    def save(self):
        if not self.path:
            return
        folder = os.path.dirname(self.path) or "."
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".history-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)  # atomic: a crash can't leave half a file

    # ---------- suggestions ----------

    @staticmethod
    def _score(entry):
        return entry["bought"] * 2 + entry["added"]

    def due(self, exclude=(), now=None):
        """Items bought at least twice whose usual gap since last purchase has passed,
        most overdue first."""
        now = self.clock() if now is None else now
        skip = {norm(x) for x in exclude}
        out = []
        for key, entry in self.data["items"].items():
            times = entry["bought_at"]
            if key in skip or len(times) < 2:
                continue
            gaps = [b - a for a, b in zip(times, times[1:])]
            usual = sum(gaps) / len(gaps)
            if usual < DAY / 2:
                continue  # bought twice in one trip, not a rhythm
            overdue = (now - times[-1]) / usual
            if overdue >= 1:
                out.append((overdue, entry["name"]))
        return [name for _, name in sorted(out, reverse=True)]

    def favourites(self, limit=12, exclude=()):
        skip = {norm(x) for x in exclude}
        ranked = sorted((e for k, e in self.data["items"].items() if k not in skip),
                        key=lambda e: (-self._score(e), e["name"].casefold()))
        return [e["name"] for e in ranked[:limit]]

    def search(self, text, limit=10):
        """Autosuggest: names starting with the text first, then containing it,
        each ranked by how often they're bought."""
        q = norm(text)
        entries = self.data["items"].values()
        if not q:
            return [e["name"] for e in sorted(entries, key=lambda e: -self._score(e))][:limit]
        starts = [e for e in entries if norm(e["name"]).startswith(q)
                  or any(w.startswith(q) for w in norm(e["name"]).split())]
        contains = [e for e in entries if q in norm(e["name"]) and e not in starts]
        rank = lambda es: sorted(es, key=lambda e: (-self._score(e), e["name"].casefold()))
        return [e["name"] for e in rank(starts) + rank(contains)][:limit]
