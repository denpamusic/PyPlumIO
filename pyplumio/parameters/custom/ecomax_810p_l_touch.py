"""Contains custom parameters for ecoMAX 810P-L TOUCH."""

from __future__ import annotations

from pyplumio.parameters.custom import custom_parameters, number

PARAMETERS = custom_parameters(
    model="ecoMAX 810P-L TOUCH",
    id=2,
    service_parameters={
        48: number("heating_target_temp", unit="°C"),
        49: number("min_heating_target_temp", unit="°C"),
        50: number("max_heating_target_temp", unit="°C"),
        51: number("water_heater_target_temp", unit="°C"),
        52: number("min_water_heater_target_temp", unit="°C"),
        53: number("max_water_heater_target_temp", unit="°C"),
        # 0 - off, 1 - priority, 2 - non-priority.
        54: number("water_heater_work_mode"),
        # 0 - winter, 1 - summer.
        58: number("summer_mode"),
        140: number("buffer_load_start", unit="°C"),
        141: number("buffer_load_stop", unit="°C"),
        142: number("low_fuel_level", unit="%"),
        # 0 - pellet burner, 1 - reserve boiler.
        179: number("heat_source"),
    },
)
