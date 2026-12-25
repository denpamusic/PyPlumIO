"""Contains test for ecoMAX 810P-L TOUCH custom parameters."""

from __future__ import annotations

import pytest

from pyplumio.const import PERCENTAGE, ProductType, State, UnitOfMeasurement
from pyplumio.devices.ecomax import EcoMAX
from pyplumio.frames.responses import EcomaxServiceParametersResponse
from pyplumio.parameters import Numeric
from pyplumio.parameters.ecomax import EcomaxServiceNumber, EcomaxServiceSwitch
from pyplumio.structures.ecomax_service_parameters import ATTR_ECOMAX_SERVICE_PARAMETERS
from pyplumio.structures.product_info import ATTR_PRODUCT, ProductInfo
from tests.conftest import class_from_json, equal_parameter_value


@pytest.mark.parametrize(
    ("name", "value", "min_value", "max_value", "unit_of_measurement"),
    [
        ("heating_target_temp", 75, 65, 88, UnitOfMeasurement.CELSIUS),
        ("min_heating_target_temp", 65, 65, 87, UnitOfMeasurement.CELSIUS),
        ("max_heating_target_temp", 88, 66, 88, UnitOfMeasurement.CELSIUS),
        ("water_heater_target_temp", 56, 35, 70, UnitOfMeasurement.CELSIUS),
        ("min_water_heater_target_temp", 35, 20, 55, UnitOfMeasurement.CELSIUS),
        ("max_water_heater_target_temp", 70, 25, 80, UnitOfMeasurement.CELSIUS),
        ("water_heater_work_mode", 2, 0, 2, None),
        ("summer_mode", 0, 0, 1, None),
        ("buffer_load_start", 43, 40, 85, UnitOfMeasurement.CELSIUS),
        ("buffer_load_stop", 60, 40, 85, UnitOfMeasurement.CELSIUS),
        ("low_fuel_level", 15, 5, 99, PERCENTAGE),
        ("heat_source", 1, 0, 1, None),
    ],
)
@class_from_json(
    EcomaxServiceParametersResponse,
    "parameters/ecomax_810p_l_touch.json",
    arguments=("message",),
)
async def test_custom_parameters(
    ecomax_810p_l_touch: EcomaxServiceParametersResponse,
    ecomax: EcoMAX,
    name: str,
    value: Numeric | State,
    min_value: Numeric | State,
    max_value: Numeric | State,
    unit_of_measurement: UnitOfMeasurement | str | None,
) -> None:
    """Test custom parameters for ecoMAX 810P-L TOUCH."""
    await ecomax.dispatch(
        ATTR_PRODUCT,
        ProductInfo(
            type=ProductType.ECOMAX_P,
            id=2,
            uid="*TEST*",
            logo=0,
            image=0,
            model="ecoMAX 810P-L TOUCH",
        ),
    )
    ecomax.handle_frame(ecomax_810p_l_touch)
    await ecomax.wait_until_done()
    assert len(ecomax.data[ATTR_ECOMAX_SERVICE_PARAMETERS]) == 178

    parameter = ecomax.get_nowait(name)
    assert isinstance(
        parameter,
        EcomaxServiceSwitch if isinstance(value, str) else EcomaxServiceNumber,
    )
    assert equal_parameter_value(parameter.value, value)
    assert equal_parameter_value(parameter.min_value, min_value)
    assert equal_parameter_value(parameter.max_value, max_value)
    assert getattr(parameter, "unit_of_measurement", None) == unit_of_measurement
