"""Contains device classes."""

from __future__ import annotations

from abc import ABC
import asyncio
from collections.abc import Callable, Mapping
from datetime import timedelta
from functools import cache
import logging
import time
from typing import Any, ClassVar, NamedTuple, TypeVar

from pyplumio.const import ATTR_FRAME_ERRORS, DeviceType, FrameType, State
from pyplumio.exceptions import RequestError, UnknownDeviceError
from pyplumio.frames import Frame, Request, is_known_frame_type
from pyplumio.helpers.event_manager import EventManager, event_listener
from pyplumio.parameters import Numeric, Parameter
from pyplumio.structures.frame_versions import ATTR_FRAME_VERSIONS
from pyplumio.utils import create_instance, to_camelcase

_LOGGER = logging.getLogger(__name__)


@cache
def is_known_device_type(device_type: int) -> bool:
    """Check if device type is known."""
    try:
        DeviceType(device_type)
        return True
    except ValueError:
        return False


@cache
def get_device_handler(device_type: int) -> str:
    """Return module name and class name for a given device type."""
    if not is_known_device_type(device_type):
        raise UnknownDeviceError(f"Unknown device type ({device_type})")

    type_name = to_camelcase(
        DeviceType(device_type).name,
        overrides={
            "ecomax": "EcoMAX",
            "ecoster": "EcoSTER",
            "econet": "EcoNET",
        },
    )
    return f"devices.{type_name.lower()}.{type_name}"


class Device(ABC, EventManager):
    """Represents a device."""

    __slots__ = ("_write_queue",)

    _write_queue: asyncio.Queue[Frame]

    def __init__(self, write_queue: asyncio.Queue[Frame]) -> None:
        """Initialize a new device."""
        super().__init__()
        self._write_queue = write_queue

    def queue_send(self, frame: Frame) -> None:
        """Send frame to the write queue."""
        self._write_queue.put_nowait(frame)

    async def set(
        self,
        name: str,
        value: Numeric | State | bool,
        retries: int = 0,
        timeout: float | None = None,
    ) -> bool:
        """Set a parameter value.

        :param name: Name of the parameter
        :type name: str
        :param value: New value for the parameter
        :type value: int | float | bool | Literal["on", "off"]
        :param retries: Try setting parameter for this amount of
            times, defaults to 0 (disabled)
        :type retries: int, optional
        :param timeout: Wait this amount of seconds for confirmation,
            defaults to `None`
        :type timeout: float, optional
        :return: `True` if parameter was successfully set, `False`
            otherwise.
        :rtype: bool
        :raise TimeoutError: when waiting past specified timeout
        :raise ValueError: when a new value is outside of allowed range
        :raise TypeError: when found data is not valid parameter
        """
        parameter = await self.get(name, timeout)
        if not isinstance(parameter, Parameter):
            raise TypeError(f"The parameter '{name}' is not valid or does not exist.")

        return await parameter.set(value, retries=retries)

    def set_nowait(
        self,
        name: str,
        value: Numeric | State | bool,
        retries: int = 0,
        timeout: float | None = None,
    ) -> None:
        """Set a parameter value without waiting for the result.

        :param name: Name of the parameter
        :type name: str
        :param value: New value for the parameter
        :type value: int | float | bool | Literal["on", "off"]
        :param retries: Try setting parameter for this amount of
            times, defaults to 0 (disabled)
        :type retries: int, optional
        :param timeout: Wait this amount of seconds for confirmation.
            As this method operates in the background without waiting,
            this value is used to determine failure when
            retrying and doesn't block, defaults to `None`
        :type timeout: float, optional
        """
        self.create_task(self.set(name, value, retries, timeout))

    async def shutdown(self) -> None:
        """Cancel device tasks."""
        self.cancel_tasks()
        await self.wait_until_done()


class _FrameVersion(NamedTuple):
    """Represents a frame version."""

    version: int
    updated_at: float


class PhysicalDevice(Device, ABC):
    """Represents a physical device.

    Physical device have network address and can have multiple
    logical devices associated with them via parent property.
    """

    __slots__ = ("_frame_versions",)

    address: ClassVar[int]
    update_cooldowns: ClassVar[Mapping[int, timedelta]] = {}

    _frame_versions: dict[int, _FrameVersion]

    def __init__(self, write_queue: asyncio.Queue[Frame]) -> None:
        """Initialize a new physical device."""
        super().__init__(write_queue)
        self._frame_versions = {}

    @event_listener
    async def on_event_frame_versions(self, versions: dict[int, int]) -> dict[int, int]:
        """Check frame versions and update outdated frames."""
        for frame_type, version in versions.items():
            if (
                is_known_frame_type(frame_type)
                and self.supports_frame_type(frame_type)
                and not self.has_frame_version(frame_type, version)
                and not self.update_on_cooldown(frame_type)
            ):
                request_frame_type = (
                    FrameType.REQUEST_ECOMAX_PARAMETERS
                    if frame_type == FrameType.REQUEST_ECOMAX_PARAMETER_CHANGES
                    else frame_type
                )
                await self._request_frame_version(request_frame_type, version)
                self._frame_versions[frame_type] = _FrameVersion(
                    version=version, updated_at=time.monotonic()
                )

        return self.get_nowait(ATTR_FRAME_VERSIONS, {}) | versions

    async def _request_frame_version(
        self, frame_type: FrameType | int, version: int
    ) -> None:
        """Request frame version from the device."""
        _LOGGER.debug("Updating frame %s to version %i", repr(frame_type), version)
        request = await Request.create(frame_type, recipient=self.address)
        self.queue_send(request)

    def update_on_cooldown(self, frame_type: FrameType | int) -> bool:
        """Return True if frame update is on the cooldown."""
        if (cooldown := self.update_cooldowns.get(frame_type)) is None:
            return False

        return frame_type in self._frame_versions and (
            (time.monotonic() - self._frame_versions[frame_type].updated_at)
            < cooldown.total_seconds()
        )

    def has_frame_version(self, frame_type: FrameType | int, version: int) -> bool:
        """Return True if frame data is up to date, False otherwise."""
        return (
            frame_type in self._frame_versions
            and self._frame_versions[frame_type].version == version
        )

    def supports_frame_type(self, frame_type: int) -> bool:
        """Check if frame type is supported by the device."""
        return frame_type not in self.data.get(ATTR_FRAME_ERRORS, [])

    def handle_frame(self, frame: Frame) -> None:
        """Handle frame received from the device."""
        frame.assign_to(self)
        data = frame.data
        _LOGGER.debug("Decoded frame: %s", frame)
        for name, value in data.items():
            self.dispatch_nowait(name, value)

    async def request(
        self, name: str, frame_type: FrameType, retries: int = 3, timeout: float = 3.0
    ) -> Any:
        """Send request and wait for a value to become available.

        If value is not available before timeout, retry request.
        """
        _LOGGER.info("Requesting '%s' with %s", name, repr(frame_type))
        request = await Request.create(frame_type, recipient=self.address)
        initial_retries = retries
        while retries > 0:
            try:
                self.queue_send(request)
                return await self.get(name, timeout=timeout)
            except TimeoutError:
                retries -= 1

        raise RequestError(
            f"Failed to request '{name}' with frame type '{frame_type}' after "
            f"{initial_retries} retries.",
            frame_type=frame_type,
        )

    @classmethod
    async def create(cls, device_type: DeviceType, **kwargs: Any) -> PhysicalDevice:
        """Create a physical device handler object."""
        return await create_instance(get_device_handler(device_type), cls=cls, **kwargs)


class LogicalDevice(Device, ABC):
    """Represents a logical device associated with physical device."""

    __slots__ = ("parent", "index")

    parent: PhysicalDevice
    index: int

    def __init__(
        self, write_queue: asyncio.Queue[Frame], parent: PhysicalDevice, index: int = 0
    ) -> None:
        """Initialize a new sub-device."""
        super().__init__(write_queue)
        self.parent = parent
        self.index = index


_PhysicalDeviceT = TypeVar("_PhysicalDeviceT", bound=PhysicalDevice)


def device_handler(
    device_type: DeviceType,
) -> Callable[[type[_PhysicalDeviceT]], type[_PhysicalDeviceT]]:
    """Specify device type (address) for the physical device class."""

    def wrapper(cls: type[_PhysicalDeviceT]) -> type[_PhysicalDeviceT]:
        """Wrap the physical device class."""
        setattr(cls, "address", device_type)
        return cls

    return wrapper


__all__ = (
    "Device",
    "PhysicalDevice",
    "LogicalDevice",
    "device_handler",
    "get_device_handler",
    "is_known_device_type",
)
