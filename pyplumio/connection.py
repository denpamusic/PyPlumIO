"""Contains a connection class."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
import logging
import time
from types import MappingProxyType
from typing import Any, Final

import serialx
from serialx import Parity, StopBits

from pyplumio.devices import PhysicalDevice
from pyplumio.exceptions import ConnectionFailedError
from pyplumio.helpers.task_manager import TaskManager
from pyplumio.protocol import AsyncProtocol, Protocol
from pyplumio.utils import timeout

_LOGGER = logging.getLogger(__name__)

CONNECT_COOLDOWN: Final = timedelta(seconds=5)
CONNECT_TIMEOUT: Final = timedelta(seconds=5)
RECONNECT_TIMEOUT: Final = timedelta(seconds=20)

DEFAULT_BAUDRATE: Final = 115200


class Connection(ABC, TaskManager):
    """Represents a connection.

    All specific connection classes MUST be inherited from this class.
    """

    __slots__ = (
        "_last_connect",
        "_options",
        "_protocol",
        "_reconnect_on_failure",
        "_retries",
    )

    _last_connect: float | None
    _protocol: Protocol
    _reconnect_on_failure: bool
    _options: dict[str, Any]
    _retries: int

    def __init__(
        self,
        protocol: Protocol | None = None,
        reconnect_on_failure: bool = True,
        **options: Any,
    ) -> None:
        """Initialize a new connection."""
        super().__init__()
        if protocol is None:
            protocol = AsyncProtocol()

        if reconnect_on_failure:
            protocol.on_connection_lost.add(self._reconnect)

        self._last_connect = None
        self._protocol = protocol
        self._reconnect_on_failure = reconnect_on_failure
        self._options = options
        self._retries = 0

    async def __aenter__(self) -> Connection:
        """Provide an entry point for the context manager."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        """Provide an exit point for the context manager."""
        await self.close()

    def __getattr__(self, name: str) -> Any:
        """Return an attributes from the underlying protocol object."""
        return getattr(self.protocol, name)

    async def _connect(self) -> None:
        """Establish connection and initialize the protocol object."""
        if self._last_connect is not None:
            cooldown = CONNECT_COOLDOWN.total_seconds() - (
                time.monotonic() - self._last_connect
            )
            if cooldown > 0:
                await asyncio.sleep(cooldown)

        self._last_connect = time.monotonic()

        try:
            reader, writer = await self._open_connection()
            self.protocol.connection_established(reader, writer)
        except (OSError, TimeoutError) as err:
            raise ConnectionFailedError from err

    async def _reconnect(self) -> None:
        """Try to connect and reconnect on failure."""
        try:
            await self._connect()
            if self._retries > 0:
                _LOGGER.info(
                    "Connection to device restored after %i retries", self._retries
                )
                self._retries = 0
        except ConnectionFailedError:
            if self._retries == 0:
                _LOGGER.error(
                    (
                        "Unable to connect to the device. Connection we be retried "
                        "automatically every %i seconds in background."
                    ),
                    RECONNECT_TIMEOUT.total_seconds(),
                )
            self._retries += 1
            await asyncio.sleep(RECONNECT_TIMEOUT.total_seconds())
            self.create_task(self._reconnect(), name="reconnect_task")

    async def connect(self) -> None:
        """Open the connection.

        Initialize a connection via connect or reconnect
        routines, depending on '_reconnect_on_failure' property.
        """
        await (self._reconnect if self._reconnect_on_failure else self._connect)()

    async def close(self) -> None:
        """Close the connection."""
        self.cancel_tasks()
        await self._protocol.shutdown()
        self._last_connect = None

    @asynccontextmanager
    async def device(
        self, name: str, timeout: float | None = None
    ) -> AsyncGenerator[PhysicalDevice]:
        """Get the device in context manager."""
        if not isinstance(self._protocol, AsyncProtocol):
            raise NotImplementedError

        yield await self._protocol.get(name, timeout=timeout)

    @property
    def protocol(self) -> Protocol:
        """Return the protocol object."""
        return self._protocol

    @property
    def options(self) -> MappingProxyType[str, Any]:
        """Return connection options."""
        return MappingProxyType(self._options)

    @timeout(CONNECT_TIMEOUT.total_seconds())
    @abstractmethod
    async def _open_connection(
        self,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open the connection and return reader and writer objects."""


DEFAULT_OPTIONS: dict[str, Any] = {
    "baudrate": DEFAULT_BAUDRATE,
    "byte_size": 8,
    "parity": Parity.NONE,
    "stopbits": StopBits.ONE,
}


class SerialConnection(Connection):
    """Represents a serial connection."""

    __slots__ = ("url",)

    url: str

    def __init__(
        self,
        url: str,
        *,
        protocol: Protocol | None = None,
        reconnect_on_failure: bool = True,
        **options: Any,
    ) -> None:
        """Initialize a new serial connection."""
        super().__init__(protocol, reconnect_on_failure, **options)
        self.url = url.strip()
        self._options = DEFAULT_OPTIONS | self._options

    def __repr__(self) -> str:
        """Return a serializable string representation."""
        return f"SerialConnection(url={self.url}, options={self.options})"

    @timeout(CONNECT_TIMEOUT.total_seconds())
    async def _open_connection(
        self,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open the connection and return reader and writer objects."""
        return await serialx.open_serial_connection(self.url, **self.options)


__all__ = ("Connection", "SerialConnection")
