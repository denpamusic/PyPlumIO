"""Contains custom parameters for ecoMAX 810P-L TOUCH."""

from __future__ import annotations

from pyplumio.parameters.custom import custom_parameters, number

PARAMETERS = custom_parameters(
    model="ecoMAX 810P-L TOUCH",
    id=2,
    service_parameters={
        # 0 - pellet burner, 1 - reserve boiler. Optimistic, because this controller
        # does not announce versions of the service parameter table, so no refresh would
        # confirm the write.
        179: number("heat_source", optimistic=True),
    },
)
