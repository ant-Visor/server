import aiohttp


class OrchestratorClient:
  def __init__(self, base_url: str, token: str):
    self.base_url = base_url.rstrip("/")
    self.token = token

  async def _call(self, method: str, path: str, timeout: int, error: str, body: dict | None = None) -> dict:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
      async with session.request(
        method,
        f"{self.base_url}{path}",
        json=body,
        headers={"Authorization": f"Bearer {self.token}"},
      ) as response:
        payload = await response.json()
        if response.status >= 400:
          raise RuntimeError(payload.get("detail", error))
        return payload

  async def start_user(self, telegram_id: int, modules: list[str]) -> dict:
    return await self._call("POST", f"/users/{telegram_id}/start", 30, "Worker start failed", {"modules": modules})

  async def user_status(self, telegram_id: int) -> dict:
    return await self._call("GET", f"/users/{telegram_id}/status", 10, "Worker status failed")

  async def get_settings(self, telegram_id: int) -> dict:
    return await self._call("GET", f"/users/{telegram_id}/settings", 10, "Settings request failed")

  async def apply_settings(self, telegram_id: int, settings: dict) -> dict:
    return await self._call("POST", f"/users/{telegram_id}/settings", 60, "Settings update failed", settings)

  async def restart(self, telegram_id: int) -> dict:
    return await self._call("POST", f"/users/{telegram_id}/restart", 30, "Restart failed")
