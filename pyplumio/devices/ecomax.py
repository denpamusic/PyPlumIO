"""Contains an ecoMAX class."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Coroutine, Generator, Iterable
from datetime import timedelta
import logging
import time
from typing import Any, Final, NamedTuple

from pyplumio.const import (
    ATTR_FRAME_ERRORS,
    ATTR_PASSWORD,
    ATTR_SENSORS,
    ATTR_SETUP,
    STATE_OFF,
    STATE_ON,
    DeviceState,
    DeviceType,
    FrameType,
    State,
)
from pyplumio.devices import PhysicalDevice, device_handler
from pyplumio.devices.mixer import Mixer
from pyplumio.devices.thermostat import Thermostat
from pyplumio.exceptions import RequestError
from pyplumio.filters import on_change
from pyplumio.frames import Frame
from pyplumio.helpers.event_manager import event_listener
from pyplumio.parameters import ParameterValues
from pyplumio.parameters.ecomax import (
    ECOMAX_CONTROL_PARAMETER,
    THERMOSTAT_PROFILE_PARAMETER,
    EcomaxNumber,
    EcomaxServiceNumber,
    EcomaxServiceSwitch,
    EcomaxSwitch,
    EcomaxSwitchDescription,
    ServiceParameter,
    get_ecomax_parameter_types,
    get_service_parameter_types,
)
from pyplumio.structures.alerts import ATTR_TOTAL_ALERTS
from pyplumio.structures.ecomax_parameters import (
    ATTR_ECOMAX_CONTROL,
    ATTR_ECOMAX_PARAMETERS,
)
from pyplumio.structures.ecomax_service_parameters import ATTR_ECOMAX_SERVICE_PARAMETERS
from pyplumio.structures.frame_versions import ATTR_FRAME_VERSIONS
from pyplumio.structures.mixer_parameters import ATTR_MIXER_PARAMETERS
from pyplumio.structures.product_info import ATTR_PRODUCT
from pyplumio.structures.regulator_data_schema import ATTR_REGDATA_SCHEMA
from pyplumio.structures.schedules import (
    ATTR_SCHEDULES,
    SCHEDULE_PARAMETERS,
    SCHEDULES,
    Schedule,
    ScheduleDay,
    ScheduleNumber,
    ScheduleSwitch,
    ScheduleSwitchDescription,
)
from pyplumio.structures.sensor_data import (
    ATTR_MIXER_SENSORS,
    ATTR_MIXERS_CONNECTED,
    ATTR_THERMOSTAT_SENSORS,
    ATTR_THERMOSTATS_CONNECTED,
)
from pyplumio.structures.thermostat_parameters import ATTR_THERMOSTAT_PARAMETERS

_LOGGER = logging.getLogger(__name__)


ATTR_MIXERS: Final = "mixers"
ATTR_THERMOSTATS: Final = "thermostats"
ATTR_FUEL_BURNED: Final = "fuel_burned"

MAX_TIME_SINCE_LAST_FUEL_UPDATE: Final = 15


class _FuelMeter:
    """Represents a fuel meter.

    Calculates the fuel burned based on the time elapsed and average
    consumption rate between sensor messages. If the elapsed time is
    within the acceptable range, it returns the fuel burned data.
    Otherwise, it logs a warning and returns None.
    """

    __slots__ = ("_last_fuel_consumption", "_last_update_time")

    _last_fuel_consumption: float | None
    _last_update_time: float | None

    def __init__(self) -> None:
        """Initialize a new fuel meter."""
        self._last_fuel_consumption = None
        self._last_update_time = None

    def reset(self) -> None:
        """Reset the fuel meter baseline."""
        self._last_fuel_consumption = None
        self._last_update_time = None

    def calculate(self, fuel_consumption: float) -> float | None:
        """Calculate the amount of burned fuel since last update."""
        current_time = time.monotonic()
        if self._last_update_time is None or self._last_fuel_consumption is None:
            self._last_update_time = current_time
            self._last_fuel_consumption = fuel_consumption
            return None

        time_since_update = current_time - self._last_update_time
        prev_consumption = self._last_fuel_consumption
        self._last_update_time = current_time
        self._last_fuel_consumption = fuel_consumption

        if time_since_update < MAX_TIME_SINCE_LAST_FUEL_UPDATE:
            return ((prev_consumption + fuel_consumption) / 2) * (
                time_since_update / 3600
            )

        _LOGGER.warning(
            "Skipping outdated fuel consumption data (was %f seconds old)",
            time_since_update,
        )
        return None


class DataKey(NamedTuple):
    """Map a data key to frame type and optional prerequisite sensor key."""

    key: str
    provided_by: FrameType
    prerequisite: str | None = None


REQUIRED_KEYS: tuple[DataKey, ...] = (
    DataKey(ATTR_PRODUCT, FrameType.REQUEST_UID),
    DataKey(ATTR_REGDATA_SCHEMA, FrameType.REQUEST_REGULATOR_DATA_SCHEMA),
    DataKey(ATTR_ECOMAX_PARAMETERS, FrameType.REQUEST_ECOMAX_PARAMETERS),
    DataKey(
        ATTR_ECOMAX_SERVICE_PARAMETERS, FrameType.REQUEST_ECOMAX_SERVICE_PARAMETERS
    ),
    DataKey(ATTR_TOTAL_ALERTS, FrameType.REQUEST_ALERTS),
    DataKey(ATTR_SCHEDULES, FrameType.REQUEST_SCHEDULES),
    DataKey(
        ATTR_MIXER_PARAMETERS,
        FrameType.REQUEST_MIXER_PARAMETERS,
        ATTR_MIXERS_CONNECTED,
    ),
    DataKey(
        ATTR_THERMOSTAT_PARAMETERS,
        FrameType.REQUEST_THERMOSTAT_PARAMETERS,
        ATTR_THERMOSTATS_CONNECTED,
    ),
    DataKey(ATTR_PASSWORD, FrameType.REQUEST_PASSWORD),
)

SETUP_TIMEOUT: Final = timedelta(minutes=1)


@device_handler(DeviceType.ECOMAX)
class EcoMAX(PhysicalDevice):
    """Represents an ecoMAX controller."""

    __slots__ = (
        "_fuel_meter",
        "_parameters_lock",
        "_sensor_frame_types",
        "_setup_keys",
        "_setup_task",
    )

    update_cooldowns = {FrameType.REQUEST_ALERTS: timedelta(seconds=30)}

    _fuel_meter: _FuelMeter
    _parameters_lock: asyncio.Lock
    _sensor_frame_types: frozenset[int]
    _setup_keys: deque[DataKey]
    _setup_task: asyncio.Task | None

    def __init__(self, write_queue: asyncio.Queue[Frame]) -> None:
        """Initialize a new ecoMAX controller."""
        super().__init__(write_queue)
        self._fuel_meter = _FuelMeter()
        self._parameters_lock = asyncio.Lock()
        self._sensor_frame_types = frozenset()
        self._setup_keys = deque(REQUIRED_KEYS)
        self._setup_task = None

    def reset_fuel_meter(self) -> None:
        """Reset the fuel meter baseline."""
        self._fuel_meter.reset()

    def _mixers(self, indexes: Iterable[int]) -> Generator[Mixer]:
        """Iterate through indexes and yield a Mixer instance.

        For each index, return or create an instance of the mixer class.
        Once done, dispatch the 'mixers' event without waiting.
        """
        mixers: dict[int, Mixer] = self._data.setdefault(ATTR_MIXERS, {})
        for index in indexes:
            yield mixers.setdefault(
                index, Mixer(self._write_queue, parent=self, index=index)
            )

        return self.dispatch_nowait(ATTR_MIXERS, mixers)

    def _thermostats(self, indexes: Iterable[int]) -> Generator[Thermostat]:
        """Iterate through indexes and yield a Thermostat instance.

        For each index, return or create an instance of the thermostat
        class. Once done, dispatch the 'thermostats' event without
        waiting.
        """
        thermostats: dict[int, Thermostat] = self._data.setdefault(ATTR_THERMOSTATS, {})
        for index in indexes:
            yield thermostats.setdefault(
                index, Thermostat(self._write_queue, parent=self, index=index)
            )

        return self.dispatch_nowait(ATTR_THERMOSTATS, thermostats)

    async def _request_frame_version(
        self, frame_type: FrameType | int, version: int
    ) -> None:
        """Request frame version from the device."""
        if not any(key.provided_by == frame_type for key in self._setup_keys):
            await super()._request_frame_version(frame_type, version)

    async def _set_ecomax_state(self, state: State) -> bool:
        """Try to set the ecoMAX control state."""
        try:
            return await self.set(ATTR_ECOMAX_CONTROL, state, timeout=0.0)
        except TimeoutError:
            _LOGGER.error("ecoMAX control is not available. Please try again later.")

        return False

    async def turn_on(self) -> bool:
        """Turn on the ecoMAX controller."""
        return await self._set_ecomax_state(STATE_ON)

    async def turn_off(self) -> bool:
        """Turn off the ecoMAX controller."""
        return await self._set_ecomax_state(STATE_OFF)

    def turn_on_nowait(self) -> None:
        """Turn on the ecoMAX controller without waiting."""
        self.create_task(self.turn_on())

    def turn_off_nowait(self) -> None:
        """Turn off the ecoMAX controller without waiting."""
        self.create_task(self.turn_off())

    async def shutdown(self) -> None:
        """Shutdown tasks for the ecoMAX controller and sub-devices."""
        mixers: dict[str, Mixer] = self.get_nowait(ATTR_MIXERS, {})
        thermostats: dict[str, Thermostat] = self.get_nowait(ATTR_THERMOSTATS, {})
        devices = (mixers | thermostats).values()
        await asyncio.gather(*(device.shutdown() for device in devices))
        await super().shutdown()

    def _should_request_setup_key(self, data_key: DataKey) -> bool:
        """Return True if the setup data key needs to be requested."""
        if not self.supports_frame_type(data_key.provided_by):
            return False

        if data_key.prerequisite is not None:
            return bool(self.get_nowait(data_key.prerequisite, 0))

        return True

    async def _setup(self) -> None:
        """Request frames required to set up an ecoMAX entry."""
        _LOGGER.debug("Setting up device entry")
        try:
            await self.wait_for(ATTR_SENSORS, timeout=SETUP_TIMEOUT.total_seconds())
            while self._setup_keys:
                data_key = self._setup_keys[0]
                if self._should_request_setup_key(data_key):
                    try:
                        await self.request(data_key.key, data_key.provided_by)
                    except RequestError as request_error:
                        await self.dispatch(
                            ATTR_FRAME_ERRORS,
                            [
                                *self.get_nowait(ATTR_FRAME_ERRORS, ()),
                                request_error.frame_type,
                            ],
                        )

                self._setup_keys.popleft()

            _LOGGER.debug("Device entry setup done")
            await self.dispatch(ATTR_SETUP, True)
        except TimeoutError:
            _LOGGER.error(
                "Could not setup device entry; no response from device for %u seconds",
                SETUP_TIMEOUT.total_seconds(),
            )
            await self.dispatch(ATTR_SETUP, False)
        finally:
            if self._setup_task is asyncio.current_task():
                self._setup_task = None

    @event_listener(filter=on_change)
    async def on_event_connected(self, connected: bool) -> None:
        """Start or cancel device setup on connection state change."""
        if connected and self._setup_keys:
            self._setup_task = self.create_task(self._setup(), name="ecomax_setup_task")
            return

        if self._setup_task is not None and not self._setup_task.done():
            self._setup_task.cancel()
            self._setup_task = None

    @event_listener
    async def on_event_ecomax_parameters(
        self, parameters: list[tuple[int, ParameterValues]]
    ) -> bool:
        """Update ecoMAX parameters and dispatch the events."""
        _LOGGER.debug("Received device parameters")
        product_info = await self.get(ATTR_PRODUCT)
        async with self._parameters_lock:
            parameter_types = await get_ecomax_parameter_types(product_info)

            def _ecomax_parameter_events() -> Generator[Coroutine[Any, Any, None]]:
                """Get dispatch calls for ecoMAX parameter events."""
                for index, values in parameters:
                    try:
                        description = parameter_types[index]
                    except IndexError:
                        _LOGGER.warning(
                            "Encountered unknown ecoMAX parameter (%i): %s. "
                            "Your device isn't fully compatible with this software "
                            "and may not work properly. Please visit the issue tracker "
                            "and open a feature request to support %s",
                            index,
                            values,
                            product_info.model,
                        )
                        return

                    if isinstance(self.get_nowait(description.name), ServiceParameter):
                        continue

                    handler = (
                        EcomaxSwitch
                        if isinstance(description, EcomaxSwitchDescription)
                        else EcomaxNumber
                    )
                    yield self.dispatch(
                        description.name,
                        handler.create_or_update(
                            device=self,
                            description=description,
                            values=values,
                            index=index,
                        ),
                    )

            await asyncio.gather(*_ecomax_parameter_events())

        return True

    @event_listener
    async def on_event_ecomax_service_parameters(
        self, parameters: list[tuple[int, ParameterValues]]
    ) -> None:
        """Update ecoMAX service parameters and dispatch the events.

        Raw parameter values are kept under the original event name.
        """
        _LOGGER.debug("Received device service parameters")
        product_info = await self.get(ATTR_PRODUCT)
        async with self._parameters_lock:
            if not (parameter_types := await get_service_parameter_types(product_info)):
                _LOGGER.debug(
                    "Encountered unknown ecoMAX service parameter table. "
                    "Your device isn't fully compatible with this software "
                    "and may not work properly. Please visit the issue tracker "
                    "and open a feature request to support %s",
                    product_info.model,
                )
                return

            def _ecomax_service_parameter_events() -> Generator[
                Coroutine[Any, Any, None]
            ]:
                """Get dispatch calls for ecoMAX service parameter events."""
                for index, values in parameters:
                    if not (description := parameter_types.get(index, None)):
                        continue

                    handler = (
                        EcomaxServiceSwitch
                        if isinstance(description, EcomaxSwitchDescription)
                        else EcomaxServiceNumber
                    )
                    yield self.dispatch(
                        description.name,
                        handler.create_or_update(
                            device=self,
                            description=description,
                            values=values,
                            index=index,
                        ),
                    )

            await asyncio.gather(*_ecomax_service_parameter_events())

    @event_listener
    async def on_event_fuel_consumption(self, fuel_consumption: float) -> None:
        """Update the amount of burned fuel."""
        fuel_burned = self._fuel_meter.calculate(fuel_consumption)
        if fuel_burned is not None:
            self.dispatch_nowait(ATTR_FUEL_BURNED, fuel_burned)

    @event_listener
    async def on_event_mixer_parameters(
        self, parameters: dict[int, Any] | None
    ) -> bool:
        """Handle mixer parameters and dispatch the events."""
        _LOGGER.debug("Received mixer parameters")
        if parameters:
            await asyncio.gather(
                *(
                    mixer.dispatch(ATTR_MIXER_PARAMETERS, parameters[mixer.index])
                    for mixer in self._mixers(indexes=parameters.keys())
                )
            )
            return True

        return False

    @event_listener
    async def on_event_mixer_sensors(self, sensors: dict[int, Any] | None) -> bool:
        """Update mixer sensors and dispatch the events."""
        _LOGGER.debug("Received mixer sensors")
        if sensors:
            await asyncio.gather(
                *(
                    mixer.dispatch(ATTR_MIXER_SENSORS, sensors[mixer.index])
                    for mixer in self._mixers(indexes=sensors.keys())
                )
            )
            return True

        return False

    @event_listener
    async def on_event_regdata_frame_versions(self, versions: dict[int, int]) -> None:
        """Forward regulator data frame versions not provided by sensor data."""
        if versions := {
            frame_type: version
            for frame_type, version in versions.items()
            if frame_type not in self._sensor_frame_types
        }:
            await self.dispatch(ATTR_FRAME_VERSIONS, versions)

    @event_listener
    async def on_event_schedule_parameters(
        self, parameters: list[tuple[int, ParameterValues]]
    ) -> bool:
        """Update schedule parameters and dispatch the events."""

        def _schedule_parameter_events() -> Generator[Coroutine[Any, Any, None]]:
            """Get dispatch calls for schedule parameter events."""
            for index, values in parameters:
                description = SCHEDULE_PARAMETERS[index]
                handler = (
                    ScheduleSwitch
                    if isinstance(description, ScheduleSwitchDescription)
                    else ScheduleNumber
                )
                yield self.dispatch(
                    description.name,
                    handler.create_or_update(
                        device=self, description=description, values=values, index=index
                    ),
                )

        await asyncio.gather(*_schedule_parameter_events())
        return True

    @event_listener
    async def on_event_sensors(self, sensors: dict[str, Any]) -> bool:
        """Update ecoMAX sensors and dispatch the events."""
        _LOGGER.debug("Received device sensors")
        if frame_versions := sensors.get(ATTR_FRAME_VERSIONS):
            self._sensor_frame_types = frozenset(frame_versions)

        await asyncio.gather(
            *(self.dispatch(name, value) for name, value in sensors.items())
        )
        return True

    @event_listener
    async def on_event_thermostat_parameters(
        self, parameters: dict[int, Any] | None
    ) -> bool:
        """Handle thermostat parameters and dispatch the events."""
        _LOGGER.debug("Received thermostat parameters")
        if parameters:
            await asyncio.gather(
                *(
                    thermostat.dispatch(
                        ATTR_THERMOSTAT_PARAMETERS, parameters[thermostat.index]
                    )
                    for thermostat in self._thermostats(indexes=parameters.keys())
                )
            )
            return True

        return False

    @event_listener
    async def on_event_thermostat_profile(
        self, values: ParameterValues | None
    ) -> EcomaxNumber | None:
        """Update thermostat profile parameter."""
        if values:
            return EcomaxNumber(
                device=self, description=THERMOSTAT_PROFILE_PARAMETER, values=values
            )

        return None

    @event_listener
    async def on_event_thermostat_sensors(self, sensors: dict[int, Any] | None) -> bool:
        """Update thermostat sensors and dispatch the events."""
        _LOGGER.debug("Received thermostat sensors")
        if sensors:
            await asyncio.gather(
                *(
                    thermostat.dispatch(
                        ATTR_THERMOSTAT_SENSORS, sensors[thermostat.index]
                    )
                    for thermostat in self._thermostats(indexes=sensors.keys())
                ),
                return_exceptions=True,
            )
            return True

        return False

    @event_listener
    async def on_event_schedules(
        self, schedules: list[tuple[int, list[list[bool]]]]
    ) -> dict[str, Schedule]:
        """Update schedules."""
        _LOGGER.debug("Received device schedules")
        return {
            SCHEDULES[index]: Schedule(
                name=SCHEDULES[index],
                device=self,
                monday=ScheduleDay.from_iterable(schedule[1]),
                tuesday=ScheduleDay.from_iterable(schedule[2]),
                wednesday=ScheduleDay.from_iterable(schedule[3]),
                thursday=ScheduleDay.from_iterable(schedule[4]),
                friday=ScheduleDay.from_iterable(schedule[5]),
                saturday=ScheduleDay.from_iterable(schedule[6]),
                sunday=ScheduleDay.from_iterable(schedule[0]),
            )
            for index, schedule in schedules
        }

    @event_listener(filter=on_change)
    async def on_event_state(self, state: DeviceState) -> None:
        """Update the ecoMAX control parameter."""
        await self.dispatch(
            ECOMAX_CONTROL_PARAMETER.name,
            EcomaxSwitch.create_or_update(
                description=ECOMAX_CONTROL_PARAMETER,
                device=self,
                values=ParameterValues(
                    value=int(state != DeviceState.OFF), min_value=0, max_value=1
                ),
            ),
        )


__all__ = ("ATTR_MIXERS", "ATTR_THERMOSTATS", "ATTR_FUEL_BURNED", "EcoMAX")
