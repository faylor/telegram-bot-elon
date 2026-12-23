"""Home Assistant to-do list over the REST API (local network, long-lived token)."""
import aiohttp


class HAError(RuntimeError):
    pass


class HomeAssistantTodo:
    def __init__(self, url, token, entity_id="todo.shopping_list", timeout=10):
        self.base = url.rstrip("/")
        self.entity_id = entity_id
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session = None

    async def _call(self, service, data, response=False):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers=self.headers, timeout=self.timeout)
        url = f"{self.base}/api/services/todo/{service}" + ("?return_response" if response else "")
        body = {"entity_id": self.entity_id, **data}
        try:
            async with self._session.post(url, json=body) as resp:
                if resp.status >= 400:
                    raise HAError(f"Home Assistant {service}: {resp.status} {(await resp.text())[:200]}")
                return await resp.json() if response else None
        except aiohttp.ClientError as e:
            raise HAError(f"Can't reach Home Assistant at {self.base}: {e}") from e

    async def call(self, domain, service, data):
        """Any Home Assistant action, e.g. call("script", "announce", {"message": "hi"})."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers=self.headers, timeout=self.timeout)
        try:
            async with self._session.post(f"{self.base}/api/services/{domain}/{service}", json=data) as resp:
                if resp.status >= 400:
                    raise HAError(f"Home Assistant {domain}.{service}: {resp.status} {(await resp.text())[:200]}")
        except aiohttp.ClientError as e:
            raise HAError(f"Can't reach Home Assistant at {self.base}: {e}") from e

    async def items(self):
        data = await self._call("get_items", {"status": "needs_action"}, response=True)
        return data["service_response"][self.entity_id]["items"]

    async def all_items(self):
        """Every item including completed ones (seeds the purchase history)."""
        data = await self._call("get_items", {"status": ["needs_action", "completed"]}, response=True)
        return data["service_response"][self.entity_id]["items"]

    async def add(self, summary, description=None, due_date=None):
        data = {"item": summary}
        if description:
            data["description"] = description
        if due_date:
            data["due_date"] = due_date
        await self._call("add_item", data)

    async def complete(self, uid):
        await self._call("update_item", {"item": uid, "status": "completed"})

    async def check(self):
        """Raises HAError if the API, token or entity is wrong."""
        await self.items()

    async def close(self):
        if self._session is not None:
            await self._session.close()
