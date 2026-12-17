import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import HTTPException


@dataclass
class UserOperationState:
  lock: asyncio.Lock = field(default_factory=asyncio.Lock)
  generation: int = 0
  deleting: bool = False


class UserOperations:
  """Serialize one user's mutations; deletion invalidates already queued requests."""

  def __init__(self):
    self._states: dict[int, UserOperationState] = {}

  def _state(self, user_id: int) -> UserOperationState:
    return self._states.setdefault(user_id, UserOperationState())

  @asynccontextmanager
  async def operation(self, user_id: int):
    state = self._state(user_id)
    generation = state.generation
    if state.deleting:
      raise HTTPException(status_code=409, detail="Пользователь удаляется. Повторите действие позже.")
    async with state.lock:
      if state.deleting or state.generation != generation:
        raise HTTPException(status_code=409, detail="Действие отменено удалением пользователя. Откройте страницу заново.")
      yield

  @asynccontextmanager
  async def deletion(self, user_id: int):
    state = self._state(user_id)
    if state.deleting:
      raise HTTPException(status_code=409, detail="Удаление этого пользователя уже выполняется.")
    state.deleting = True
    state.generation += 1
    try:
      async with state.lock:
        yield
    finally:
      state.deleting = False
