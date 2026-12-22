import asyncio
import os
import sys
from contextlib import suppress
from pathlib import Path

from mcp import ClientSession, ConnectionClosedError, types
from mcp.client.stdio import StdioServerParameters, stdio_client

from tandem.guard import READONLY_TOOLS

DESKTOP_ENV = (
    "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS", "I3SOCK", "AT_SPI_BUS_ADDRESS",
    "LANG", "LC_ALL",
)


class CulClient:
    def __init__(self, cul_bin: str | Path, timeout_s: float = 60):
        self.timeout_s = timeout_s
        command = str(cul_bin)
        argv = [command, "mcp"]
        if command.endswith(".py"):
            argv.insert(0, sys.executable)
        self.params = StdioServerParameters(
            command=argv[0], args=argv[1:],
            env={key: os.environ[key] for key in DESKTOP_ENV if key in os.environ},
        )
        self._lock = asyncio.Lock()
        self._owner = None
        self._session = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def _serve(self, ready, stop):
        try:
            async with stdio_client(self.params) as streams, ClientSession(*streams) as session:
                async with asyncio.timeout(15):
                    await session.initialize()
                if not ready.done():
                    ready.set_result(session)
                await stop.wait()
        except Exception as exc:
            while isinstance(exc, ExceptionGroup) and len(exc.exceptions) == 1:
                exc = exc.exceptions[0]
            if not ready.done():
                ready.set_exception(exc)
            elif not ready.cancelled():
                raise

    async def _connect(self):
        ready = asyncio.get_running_loop().create_future()
        self._stop = asyncio.Event()
        self._owner = asyncio.create_task(self._serve(ready, self._stop))
        try:
            self._session = await ready
        except BaseException:
            self._stop.set()
            raise

    async def _disconnect(self):
        if self._owner is not None:
            owner, self._owner = self._owner, None
            self._session = None
            self._stop.set()
            with suppress(Exception):
                await owner

    async def close(self):
        async with self._lock:
            await self._disconnect()

    async def _request(self, operation, *, replay_safe):
        async with self._lock:
            for attempt in range(2):
                if self._session is None:
                    await self._connect()
                elif not replay_safe:
                    try:
                        async with asyncio.timeout(self.timeout_s):
                            await self._session.send_ping()
                    except Exception:
                        await self._disconnect()
                        await self._connect()
                try:
                    async with asyncio.timeout(self.timeout_s):
                        return await operation(self._session)
                except TimeoutError as exc:
                    await self._disconnect()
                    with suppress(Exception):
                        await self._connect()
                    raise TimeoutError(f"cul timeout after {self.timeout_s}s") from exc
                except ConnectionClosedError:
                    await self._disconnect()
                    if attempt or not replay_safe:
                        raise

    async def list_tools(self) -> list[types.Tool]:
        async def fetch(session):
            page = await session.list_tools()
            tools = list(page.tools)
            while page.next_cursor:
                params = types.PaginatedRequestParams(cursor=page.next_cursor)
                page = await session.list_tools(params=params)
                tools.extend(page.tools)
            return tools

        return await self._request(fetch, replay_safe=True)

    async def call_tool(self, name: str, args: dict) -> types.CallToolResult:
        return await self._request(
            lambda session: session.call_tool(name, args), replay_safe=name in READONLY_TOOLS
        )
