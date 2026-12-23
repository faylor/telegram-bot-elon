"""Shopping list logic on top of a Home Assistant to-do list. No Telegram code.

`ha` is anything with these async methods (see ha.py, and FakeHA in the tests):
    items()            -> [{"summary": str, "uid": str, "status": "needs_action"|"completed"}]
                          only the items still to buy, in list order
    add(summary)
    complete(uid)      mark bought (HA keeps it under "completed")
"""
import html
import re


def norm(text):
    """Comparison form: collapsed spaces, case-insensitive."""
    return " ".join((text or "").split()).casefold()


def parse_items(text):
    """'Milk, eggs\\n Semi-skimmed  milk' -> ['Milk', 'eggs', 'Semi-skimmed milk'] (case kept)."""
    out, seen = [], set()
    for part in re.split(r"[,\n;]", text or ""):
        item = " ".join(part.split())
        if item and norm(item) not in seen:
            seen.add(norm(item))
            out.append(item)
    return out


def resolve(items, ref):
    """Item for a number from /pickup, an exact name, or a unique part of a name."""
    if ref.isdigit():
        n = int(ref)
        return items[n - 1] if 1 <= n <= len(items) else None
    key = norm(ref)
    exact = [i for i in items if norm(i["summary"]) == key]
    if exact:
        return exact[0]
    partial = [i for i in items if key in norm(i["summary"])]
    return partial[0] if len(partial) == 1 else None


async def add_items(ha, text):
    """Returns (added, already_on_list)."""
    current = {norm(i["summary"]) for i in await ha.items()}
    added, already = [], []
    for item in parse_items(text):
        if norm(item) in current:
            already.append(item)
        else:
            await ha.add(item)
            current.add(norm(item))
            added.append(item)
    return added, already


async def remove_items(ha, text):
    """Mark bought by number, name or unique partial name. Numbers refer to the list
    as it was before this command. Returns (removed summaries, refs not found)."""
    items = await ha.items()
    targets, missing = [], []
    for ref in parse_items(text):
        item = resolve(items, ref)
        if item is None or any(t["uid"] == item["uid"] for t in targets):
            missing.append(ref)
        else:
            targets.append(item)
    for item in targets:
        await ha.complete(item["uid"])
    return [t["summary"] for t in targets], missing


async def tick(ha, text):
    """Keyboard tap in /shop: mark that exact item bought. Returns (found, remaining items)."""
    items = await ha.items()
    match = [i for i in items if norm(i["summary"]) == norm(text)]
    if not match:
        return False, items
    await ha.complete(match[0]["uid"])
    return True, [i for i in items if i["uid"] != match[0]["uid"]]


async def clear(ha):
    """Mark everything bought. Returns the summaries that were on the list."""
    items = await ha.items()
    for item in items:
        await ha.complete(item["uid"])
    return [i["summary"] for i in items]


def format_list(items, title="🛒 <b>Pickup</b>", empty="🛒 Nothing to pick up. Add things with /+ milk, eggs"):
    if not items:
        return empty
    lines = [f"{n:>2}. {html.escape(i['summary'])}" for n, i in enumerate(items, 1)]
    return title + "\n<pre>" + "\n".join(lines) + "</pre>"
