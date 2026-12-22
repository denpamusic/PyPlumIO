"""Contains test for ecoMAX 810P-L TOUCH custom parameters."""

from __future__ import annotations

import pytest

from pyplumio.const import ProductType, State, UnitOfMeasurement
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
