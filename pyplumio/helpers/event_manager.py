"""Contains an event manager class."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Generator
from enum import Enum, auto, unique
import inspect
import logging
from types import MappingProxyType
from typing import Any, Final, Generic, TypeAlias, TypeVar, overload

from pyplumio.helpers.task_manager import TaskManager

EventCallback: TypeAlias = Callable[..., Coroutine[Any, Any, Any]]
UnsubscribeCallback: TypeAlias = Callable[[], None]
_FilterFunc: TypeAlias = Callable[[EventCallback], Any]

_EventCallbackT = TypeVar("_EventCallbackT", bound=EventCallback)

_LOGGER = logging.getLogger(__name__)


@overload
def event_listener(
    name: Callable[..., Any], filter: _FilterFunc | None = None
) -> EventCallback: ...


@overload
def event_listener(
    name: str | None = None, filter: _FilterFunc | None = None
) -> Callable[..., EventCallback]: ...


def event_listener(name: Any = None, filter: Any = None) -> Any:
    """Mark a function as an event listener.

    This decorator attaches metadata to the function, identifying it
    as a subscriber for the specified event.
    """

    def decorator(func: _EventCallbackT) -> _EventCallbackT:
        # Attach metadata to the function to mark it as a listener.
        event = (
            name
            if isinstance(name, str)
            else func.__qualname__.split("on_event_", 1)[1]
        )
        setattr(func, "_on_event", event)
        setattr(func, "_on_event_filter", filter)
        return func

    if callable(name):
        return decorator(name)
    else:
        return decorator


_EventDataT = TypeVar("_EventDataT")
_DefaultT = TypeVar("_DefaultT")


@unique
class StopPropagationType(Enum):
    """Represents a special stop propagation return type."""

    STOP = auto()

    def __repr__(self) -> str:
        """Return a string representation."""
        return "StopPropagation"


StopPropagation: Final = StopPropagationType.STOP


class EventManager(TaskManager, Generic[_EventDataT]):
    """Represents an event manager."""

    __slots__ = ("_data", "_events", "_callbacks", "_listeners")

    _data: dict[str, _EventDataT]
    _events: dict[str, asyncio.Event]
    _callbacks: dict[str, list[EventCallback]]
    _listeners: dict[str, list[EventCallback]]

    def __init__(self) -> None:
        """Initialize a new event manager."""
        super().__init__()
        self._data = {}
        self._events = {}
        self._callbacks = {}
        self._listeners = {}
        self._register_event_listeners()

    def __getattr__(self, name: str) -> _EventDataT:
        """Return attributes from the underlying data dictionary."""
        try:
            return self._data[name]
        except KeyError as e:
            raise AttributeError from e

    def _register_event_listeners(self) -> None:
        """Register the event listeners."""
        for event, callback in self.event_listeners():
            filter_func = getattr(callback, "_on_event_filter", None)
            listeners = self._listeners.setdefault(event, [])
            listeners.append(filter_func(callback) if filter_func else callback)

    def event_listeners(self) -> Generator[tuple[str, EventCallback]]:
        """Get the event listeners."""
        for _, callback in inspect.getmembers(self, predicate=inspect.ismethod):
            if event := getattr(callback, "_on_event", None):
                yield (event, callback)

    async def wait_for(self, name: str, timeout: float | None = None) -> None:
        """Wait for the value to become available.

        :param name: Event name or ID
        :type name: str
        :param timeout: Wait this amount of seconds for a data to
            become available, defaults to `None`
        :type timeout: float, optional
        :raise TimeoutError: when waiting past specified timeout
        """
        if name not in self._data:
            await asyncio.wait_for(self.create_event(name).wait(), timeout=timeout)

    async def get(self, name: str, timeout: float | None = None) -> _EventDataT:
        """Get the value by name.

        :param name: Event name or ID
        :type name: str
        :param timeout: Wait this amount of seconds for a data to
            become available, defaults to `None`
        :type timeout: float, optional
        :return: An event data
        :rtype: _EventDataT
        :raise TimeoutError: when waiting past specified timeout
        """
        await self.wait_for(name, timeout=timeout)
        return self._data[name]

    @overload
    def get_nowait(self, name: str) -> _EventDataT: ...

    @overload
    def get_nowait(self, name: str, default: _DefaultT) -> _EventDataT | _DefaultT: ...

    def get_nowait(self, name: str, default: Any = None) -> Any:
        """Get the value by name without waiting.

        If value is not available, default value will be
        returned instead.

        :param name: Event name or ID
        :type name: str
        :param default: default value to return if data is unavailable,
            defaults to `None`
        :type default: _DefaultT, optional
        :return: An event data
        :rtype: _EventDataT | _DefaultT, optional
        """
        return self._data.get(name, default)

    def subscribe(self, name: str, callback: EventCallback) -> UnsubscribeCallback:
        """Subscribe a callback to the event.

        :param name: Event name or ID
        :type name: str
        :param callback: A coroutine callback function, that will be
            awaited with the event data as an argument.
        :type callback: EventCallback
        :return: A callable that unsubscribes the callback when called.
        :rtype: UnsubscribeCallback
        """
        callbacks = self._callbacks.setdefault(name, [])
        _LOGGER.debug(
            "Registered listener '%s' for event '%s'", callback.__name__, name
        )
        callbacks.append(callback)
        unsubscribed = False

        def _unsubscribe() -> None:
            """Unsubscribe the callback from the event."""
            nonlocal unsubscribed
            if not unsubscribed:
                unsubscribed = True
                callbacks.remove(callback)

        return _unsubscribe

    def subscribe_once(self, name: str, callback: EventCallback) -> UnsubscribeCallback:
        """Subscribe a callback to the event once.

        Callback will be unsubscribed after single event.

        :param name: Event name or ID
        :type name: str
        :param callback: A coroutine callback function, that will be
            awaited with the event data as an argument.
        :type callback: EventCallback
        :return: A callable that unsubscribes the callback when called.
        :rtype: UnsubscribeCallback
        """

        async def _call_once(value: Any = None) -> Any:
            """Unsubscribe callback from the event and call it."""
            unsubscribe()
            return await callback(value)

        unsubscribe = self.subscribe(name, _call_once)
        return unsubscribe

    async def _run_callbacks(
        self,
        callbacks: list[EventCallback],
        value: _EventDataT,
        *,
        update_data_key: str | None = None,
    ) -> tuple[_EventDataT, bool]:
        """Run callbacks sequentially, returning the updated value and stop flag."""
        for callback in list(callbacks):
            try:
                result = await callback(value)
            except Exception as e:
                _LOGGER.exception(
                    "Error in event listener %s: %s", callback.__name__, e
                )
                continue

            if result is None:
                continue
            elif result is StopPropagation:
                return (value, True)
            else:
                value = result
                if update_data_key is not None:
                    self._data[update_data_key] = value

        return (value, False)

    async def dispatch(self, name: str, value: _EventDataT) -> None:
        """Call registered callbacks and dispatch the event."""
        if listeners := self._listeners.get(name):
            value, stopped = await self._run_callbacks(listeners, value)
        else:
            stopped = False

        self._data[name] = value
        self.set_event(name)

        if not stopped and (callbacks := self._callbacks.get(name)):
            await self._run_callbacks(callbacks, value, update_data_key=name)

    def dispatch_nowait(self, name: str, value: _EventDataT) -> None:
        """Call a registered callbacks and dispatch the event without waiting."""
        self.create_task(self.dispatch(name, value))

    async def load(self, data: dict[str, _EventDataT]) -> None:
        """Load event data."""
        await asyncio.gather(
            *(self.dispatch(name, value) for name, value in data.items())
        )

    def load_nowait(self, data: dict[str, _EventDataT]) -> None:
        """Load event data without waiting."""
        self.create_task(self.load(data))

    def create_event(self, name: str) -> asyncio.Event:
        """Create an event."""
        if event := self._events.get(name, None):
            return event

        event = asyncio.Event()
        self._events[name] = event
        return event

    def set_event(self, name: str) -> None:
        """Set an event."""
        if event := self._events.get(name, None):
            event.set()

    @property
    def events(self) -> MappingProxyType[str, asyncio.Event]:
        """Return the events."""
        return MappingProxyType(self._events)

    @property
    def data(self) -> MappingProxyType[str, _EventDataT]:
        """Return the event data."""
        return MappingProxyType(self._data)


__all__ = (
    "event_listener",
    "EventCallback",
    "EventManager",
    "StopPropagation",
    "StopPropagationType",
    "UnsubscribeCallback",
)
