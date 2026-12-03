"""Fan out committed export changes over one PostgreSQL connection per API process."""

import asyncio
import logging
from collections import defaultdict

import asyncpg

from .config import settings

logger = logging.getLogger(__name__)
CHANNEL = "material_export_events"


class ExportNotifications:
    def __init__(self):
        self.connection: asyncpg.Connection | None = None
        self.lock = asyncio.Lock()
        self.subscribers: dict[str, set[asyncio.Event]] = defaultdict(set)
        self.retry_at = 0.0

    def subscribe(self, export_id: str) -> asyncio.Event:
        event = asyncio.Event()
        self.subscribers[export_id].add(event)
        return event

    def unsubscribe(self, export_id: str, event: asyncio.Event) -> None:
        subscribers = self.subscribers[export_id]
        subscribers.remove(event)
        if not subscribers:
            del self.subscribers[export_id]

    def notify(self, _connection, _pid, _channel, export_id: str) -> None:
        for event in self.subscribers.get(export_id, ()):
            event.set()

    def disconnected(self, connection: asyncpg.Connection) -> None:
        if connection is self.connection:
            self.connection = None
            for subscribers in self.subscribers.values():
                for event in subscribers:
                    event.set()

    async def ensure_connected(self) -> bool:
        dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        if not dsn.startswith(("postgresql://", "postgres://")):
            return False

        async with self.lock:
            if self.connection is not None and not self.connection.is_closed():
                return True
            loop = asyncio.get_running_loop()
            if loop.time() < self.retry_at:
                return False
            connection = None
            try:
                connection = await asyncpg.connect(dsn, timeout=2)
                await asyncio.wait_for(connection.add_listener(CHANNEL, self.notify), timeout=2)
                connection.add_termination_listener(self.disconnected)
                self.connection = connection
                return True
            except (OSError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError):
                self.retry_at = loop.time() + 5
                logger.warning("导出事件监听暂不可用")
                return False
            finally:
                if connection is not None and connection is not self.connection:
                    connection.terminate()

    async def close(self) -> None:
        if self.connection is not None:
            await self.connection.close(timeout=2)


export_notifications = ExportNotifications()
