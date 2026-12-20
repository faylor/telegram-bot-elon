"""Shopping list logic with no Telegram dependencies (tested in tests/test_shopcore.py).

The list lives in the chat's config JSON (Redis key = chat id) under "shop_list",
alongside other per-chat settings (bets uses the same key), so every change is a
read-modify-write done in a Redis transaction to avoid losing a concurrent edit.
"""
import html
import json
import re

FIELD = "shop_list"


def _decode(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


def parse_items(text):
    """'Milk, eggs\\n semi-skimmed  milk' -> ['milk', 'eggs', 'semi-skimmed milk']."""
    items = []
    for part in re.split(r"[,\n;]", text or ""):
        item = " ".join(part.split()).lower()
        if item and item not in items:
            items.append(item)
    return items


def _load(raw):
    try:
        config = json.loads(_decode(raw)) if raw is not None else {}
    except ValueError:
        config = {}
    if not isinstance(config, dict):
        config = {}
    if not isinstance(config.get(FIELD), list):
        config[FIELD] = []
    return config


def get_list(r, chat_id):
    return list(_load(r.get(str(chat_id)))[FIELD])


def _update(r, chat_id, change):
    """Apply change(list) -> result inside a WATCH/MULTI transaction; returns result."""
    key = str(chat_id)
    out = {}

    def txn(pipe):
        config = _load(pipe.get(key))
        out["result"] = change(config[FIELD])
        pipe.multi()
        pipe.set(key, json.dumps(config))

    r.transaction(txn, key)
    return out["result"]


def add_items(r, chat_id, text):
    """Returns (added, already_on_list)."""
    items = parse_items(text)

    def change(shop):
        added, already = [], []
        for item in items:
            (already if item in shop else added).append(item)
            if item not in shop:
                shop.append(item)
        return added, already

    return _update(r, chat_id, change)


def _resolve(shop, ref):
    """Find the list entry for a number ('2'), exact name, or unique partial name."""
    if ref.isdigit():
        n = int(ref)
        return shop[n - 1] if 1 <= n <= len(shop) else None
    if ref in shop:
        return ref
    partial = [item for item in shop if ref in item]
    return partial[0] if len(partial) == 1 else None


def remove_items(r, chat_id, text):
    """Remove by number, name or unique part of a name. Returns (removed, not_found).
    Numbers refer to the list as it was before this command."""
    refs = parse_items(text)

    def change(shop):
        targets, missing = [], []
        for ref in refs:
            item = _resolve(shop, ref)
            if item is None or item in targets:
                missing.append(ref)
            else:
                targets.append(item)
        for item in targets:
            shop.remove(item)
        return targets, missing

    return _update(r, chat_id, change)


def tick(r, chat_id, item):
    """Remove one exact item (from the /shop keyboard). Returns (found, remaining list)."""
    item = " ".join((item or "").split()).lower()

    def change(shop):
        found = item in shop
        if found:
            shop.remove(item)
        return found, list(shop)

    return _update(r, chat_id, change)


def clear(r, chat_id):
    """Empty the list. Returns how many items were on it."""
    def change(shop):
        n = len(shop)
        del shop[:]
        return n

    return _update(r, chat_id, change)


def format_list(shop):
    """Numbered HTML list for /pickup (items escaped so '<' or '&' can't break it)."""
    if not shop:
        return "🛒 Nothing to pick up. Add things with /+ milk, eggs"
    lines = [f"{i:>2}. {html.escape(item)}" for i, item in enumerate(shop, 1)]
    return "🛒 <b>Pickup</b>\n<pre>" + "\n".join(lines) + "</pre>"
