"""Contains a regulator data structure decoder."""

from __future__ import annotations

from typing import Any, Final

from pyplumio.data_types import BitArray, DataType
from pyplumio.structures import StructureDecoder
from pyplumio.structures.frame_versions import (
    ATTR_FRAME_VERSIONS,
    FrameVersionsStructure,
)
from pyplumio.structures.regulator_data_schema import ATTR_REGDATA_SCHEMA

ATTR_REGDATA: Final = "regdata"
ATTR_REGDATA_FRAME_VERSIONS: Final = "regdata_frame_versions"

REGDATA_VERSION: Final = "1.0"


class RegulatorDataStructure(StructureDecoder):
    """Represents a regulator data structure."""

    __slots__ = ("_bitarray_index",)

    _bitarray_index: int

    def _unpack_regulator_data(self, message: bytes, data_type: DataType) -> Any:
        """Unpack a regulator data sensor."""
        if not isinstance(data_type, BitArray) and self._bitarray_index > 0:
            # Current data type is not bitarray, but previous was, thus
            # we skip a single byte that was left from the bitarray
            # and reset bitarray index.
            self._offset += 1
            self._bitarray_index = 0

        data_type.unpack(message[self._offset :])
        if isinstance(data_type, BitArray):
            self._bitarray_index = data_type.next(self._bitarray_index)

        self._offset += data_type.size
        return data_type.value

    def decode(self, message: bytes, data: dict[str, Any], offset: int = 0) -> None:
        """Decode bytes and return message data and offset."""
        offset += 2
        regdata_version = f"{message[offset + 1]}.{message[offset]}"
        self._offset = offset
        if regdata_version == REGDATA_VERSION:
            frame_versions: dict[str, Any] = {}
            frame_version_structure = FrameVersionsStructure(self.frame)
            frame_version_structure.decode(message, frame_versions, self._offset + 2)
            self._offset = frame_version_structure.offset
            data[ATTR_REGDATA_FRAME_VERSIONS] = frame_versions[ATTR_FRAME_VERSIONS]
            device = self.frame.handler
            schema: list[tuple[int, DataType]]
            if device and (schema := device.get_nowait(ATTR_REGDATA_SCHEMA, [])):
                self._bitarray_index = 0
                data[ATTR_REGDATA] = {
                    param_id: self._unpack_regulator_data(message, data_type)
                    for param_id, data_type in schema
                }


__all__ = (
    "ATTR_REGDATA",
    "ATTR_REGDATA_FRAME_VERSIONS",
    "REGDATA_VERSION",
    "RegulatorDataStructure",
)
