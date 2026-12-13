"""Open and close real TCP listeners on demand.

An open port is an ``asyncio`` server that accepts and immediately closes each connection.
A closed port has no listener, so the kernel answers with RST: a genuine "closed" result.
Filtered ports (silently dropped packets) can't be simulated without iptables; see cuts.
"""

import asyncio
import errno


class ListenerError(Exception):
    pass


class PortReserved(ListenerError):
    pass


class PortInUse(ListenerError):
    pass


class PortNotOpen(ListenerError):
    pass


async def _accept_and_close(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    writer.close()


class ListenerManager:
    def __init__(self, host: str = "0.0.0.0", reserved: set[int] | None = None):
        self.host = host
        self.reserved = reserved or set()
        self._servers: dict[int, asyncio.Server] = {}
        self._lock = asyncio.Lock()

    def open_ports(self) -> list[int]:
        return sorted(self._servers)

    async def open(self, port: int) -> bool:
        """Open ``port``. Returns False if it was already open (idempotent)."""
        async with self._lock:
            return await self._open(port)

    async def close(self, port: int) -> None:
        async with self._lock:
            if port not in self._servers:
                raise PortNotOpen(f"port {port} is not open")
            await self._close(port)

    async def set(self, ports: set[int]) -> list[int]:
        """Make exactly ``ports`` open. Validates everything before changing anything."""
        async with self._lock:
            if bad := sorted(ports & self.reserved):
                raise PortReserved(f"port(s) {bad} are reserved (control port)")
            for port in set(self._servers) - ports:
                await self._close(port)
            for port in sorted(ports - set(self._servers)):
                await self._open(port)
            return self.open_ports()

    async def close_all(self) -> None:
        async with self._lock:
            for port in list(self._servers):
                await self._close(port)

    async def _open(self, port: int) -> bool:
        if port in self.reserved:
            raise PortReserved(f"port {port} is reserved (control port) and can't be changed")
        if port in self._servers:
            return False
        try:
            server = await asyncio.start_server(_accept_and_close, self.host, port)
        except PermissionError as exc:
            raise ListenerError(
                f"port {port} needs privileges; set sysctl net.ipv4.ip_unprivileged_port_start=0"
            ) from exc
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise PortInUse(f"port {port} is already in use by another process") from exc
            raise ListenerError(f"can't open port {port}: {exc}") from exc
        self._servers[port] = server
        return True

    async def _close(self, port: int) -> None:
        server = self._servers.pop(port)
        server.close()
        await server.wait_closed()
