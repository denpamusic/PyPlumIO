"""Contains tests for the protocol classes."""

import asyncio
from datetime import datetime
import logging
from unittest.mock import AsyncMock, Mock, patch

import pytest

from pyplumio.const import ATTR_CONNECTED, DeviceType
from pyplumio.devices import Device, PhysicalDevice
from pyplumio.exceptions import ProtocolError
from pyplumio.frames import Frame, Request, Response
from pyplumio.frames.messages import RegulatorDataMessage
from pyplumio.frames.requests import CheckDeviceRequest, ProgramVersionRequest
from pyplumio.frames.responses import DeviceAvailableResponse, ProgramVersionResponse
from pyplumio.protocol import NEVER, AsyncProtocol, DummyProtocol, Statistics
from pyplumio.stream import FrameReader, FrameWriter
from pyplumio.structures.network_info import ATTR_NETWORK_INFO


@pytest.fixture(name="skip_asyncio_create_task", autouse=True)
def fixture_skip_asyncio_create_task():
    """Bypass asyncio create task."""
    with patch("asyncio.create_task"):
        yield


class TestDummyProtocol:
    """Contains tests for DummyProtocol class."""

    @patch("pyplumio.protocol.FrameReader", autospec=True)
    @patch("pyplumio.protocol.FrameWriter", autospec=True)
    def test_connection_established(self, mock_frame_writer, mock_frame_reader) -> None:
        """Test establishing the connection."""
        protocol = DummyProtocol()
        mock_reader = AsyncMock(spec=asyncio.StreamReader, autospec=True)
        mock_writer = AsyncMock(spec=asyncio.StreamWriter, autospec=True)
        assert not protocol.connected.is_set()
        protocol.connection_established(reader=mock_reader, writer=mock_writer)
        assert protocol.connected.is_set()
        mock_frame_reader.assert_called_once_with(mock_reader)
        mock_frame_writer.assert_called_once_with(mock_writer)
        assert protocol.reader is mock_frame_reader.return_value
        assert protocol.writer is mock_frame_writer.return_value

    @patch("asyncio.Event.is_set", return_value=True)
    @patch("asyncio.Event.clear")
    async def test_connection_lost(self, mock_clear, mock_is_set) -> None:
        """Test connection lost."""
        protocol = DummyProtocol()
        mock_connection_lost_callback = AsyncMock()
        protocol.on_connection_lost.add(mock_connection_lost_callback)
        mock_writer = AsyncMock(spec=FrameWriter, autospec=True)
        protocol.writer = mock_writer
        await protocol.connection_lost()
        mock_is_set.assert_called_once()
        mock_clear.assert_called_once()
        mock_connection_lost_callback.assert_awaited_once()
        mock_writer.close.assert_awaited_once()

    @patch("pyplumio.protocol.FrameWriter.close")
    async def test_shutdown(self, mock_close) -> None:
        """Test shutting down."""
        protocol = DummyProtocol()
        protocol.connected.set()
        mock_stream_writer = AsyncMock(spec=asyncio.StreamWriter, autospec=True)
        protocol.writer = FrameWriter(mock_stream_writer)
        await protocol.shutdown()
        mock_close.assert_awaited_once()
        assert not protocol.connected.is_set()
        assert protocol.writer is None


request = Request()
response = Response(sender=DeviceType.ECOMAX)
check_device_request = CheckDeviceRequest(
    recipient=DeviceType.ECONET, sender=DeviceType.ECOMAX
)


class TestAsyncProtocol:
    """Contains tests for AsyncProtocol class."""

    @patch("pyplumio.protocol.FrameReader", autospec=True)
    @patch("pyplumio.protocol.FrameWriter", autospec=True)
    @patch("pyplumio.protocol.AsyncProtocol.frame_handler", new_callable=Mock)
    @patch("pyplumio.protocol.Statistics.reset_transfer_statistics")
    @patch("asyncio.create_task")
    @pytest.mark.usefixtures("frozen_time")
    async def test_connection_established(
        self,
        mock_create_task,
        mock_reset_transfer_statistics,
        mock_frame_handler,
        mock_frame_writer,
        mock_frame_reader,
    ) -> None:
        """Test establishing the connection."""
        protocol = AsyncProtocol()
        mock_reader = AsyncMock(spec=asyncio.StreamReader, autospec=True)
        mock_writer = AsyncMock(spec=asyncio.StreamWriter, autospec=True)
        mock_physical_device = Mock(spec=PhysicalDevice)
        await protocol.dispatch("physical_device", mock_physical_device)
        assert not protocol.connected.is_set()
        assert protocol.statistics.connected_since == NEVER
        protocol.connection_established(reader=mock_reader, writer=mock_writer)
        assert protocol.connected.is_set()
        assert protocol.network_info.server_status is True

        # Test frame handler task was created.
        mock_frame_handler.assert_called_once_with(
            reader=mock_frame_reader.return_value, writer=mock_frame_writer.return_value
        )
        mock_create_task.assert_called_once_with(
            mock_frame_handler.return_value, name="frame_handler_task"
        )

        # Test devices are not marked connected and nothing is queued upfront.
        mock_physical_device.dispatch_nowait.assert_not_called()
        assert protocol._write_queue.empty()

        # Test statistics was updated.
        mock_reset_transfer_statistics.assert_called_once()
        assert protocol.statistics.connected_since == datetime.now()

    @pytest.mark.usefixtures("frozen_time")
    async def test_mark_connected(self) -> None:
        """Test marking connection as connected without notifying devices."""
        protocol = AsyncProtocol()
        mock_physical_device = Mock(spec=PhysicalDevice)
        await protocol.dispatch("physical_device", mock_physical_device)
        protocol._mark_connected()
        assert protocol.connected.is_set()
        assert protocol.network_info.server_status is True
        assert protocol.statistics.connected_since == datetime.now()
        mock_physical_device.dispatch_nowait.assert_not_called()

    async def test_mark_disconnected(self) -> None:
        """Test marking connection as disconnected."""
        protocol = AsyncProtocol()
        protocol.connected.set()
        protocol.network_info.server_status = True
        connected_device = Mock(spec=PhysicalDevice)
        connected_device.get_nowait.return_value = True
        disconnected_device = Mock(spec=PhysicalDevice)
        disconnected_device.get_nowait.return_value = False
        await protocol.dispatch("connected_device", connected_device)
        await protocol.dispatch("disconnected_device", disconnected_device)
        protocol._mark_disconnected()
        assert not protocol.connected.is_set()
        assert protocol.network_info.server_status is False
        connected_device.get_nowait.assert_called_once_with(ATTR_CONNECTED)
        connected_device.dispatch_nowait.assert_called_once_with(ATTR_CONNECTED, False)
        disconnected_device.get_nowait.assert_called_once_with(ATTR_CONNECTED)
        disconnected_device.dispatch_nowait.assert_not_called()

    @patch("asyncio.Event.is_set", return_value=True)
    @patch("asyncio.Event.clear")
    async def test_connection_lost(self, mock_clear, mock_is_set) -> None:
        """Test connection lost."""
        protocol = AsyncProtocol()
        mock_connection_lost_callback = AsyncMock()
        protocol.on_connection_lost.add(mock_connection_lost_callback)
        mock_physical_device = Mock(spec=PhysicalDevice)
        mock_physical_device.get_nowait.return_value = True
        await protocol.dispatch("physical_device", mock_physical_device)
        mock_writer = AsyncMock(spec=FrameWriter, autospec=True)
        protocol.writer = mock_writer
        protocol._write_queue.put_nowait(request)
        mock_clear.reset_mock()
        with patch.object(
            protocol, "_clear_write_queue", wraps=protocol._clear_write_queue
        ) as mock_clear_write_queue:
            await protocol.connection_lost()

        mock_is_set.assert_called_once()
        mock_clear_write_queue.assert_called_once()
        assert protocol._write_queue.empty()
        mock_clear.assert_called_once()
        mock_writer.close.assert_awaited_once()
        mock_connection_lost_callback.assert_awaited_once()
        mock_physical_device.dispatch_nowait.assert_called_once_with(
            ATTR_CONNECTED, False
        )

    @patch("asyncio.Queue.empty", side_effect=(False, True))
    @patch("asyncio.Queue.get_nowait")
    @patch("asyncio.Queue.task_done")
    @patch("pyplumio.protocol.AsyncProtocol.cancel_tasks")
    async def test_shutdown(
        self, mock_cancel_tasks, mock_task_done, mock_get_nowait, mock_empty
    ) -> None:
        """Test connection shutdown."""
        protocol = AsyncProtocol()
        mock_physical_device = Mock(spec=PhysicalDevice)
        mock_physical_device.get_nowait.return_value = True
        await protocol.dispatch("physical_device", mock_physical_device)
        protocol.connected.set()
        mock_writer = AsyncMock(spec=FrameWriter, autospec=True)
        protocol.writer = mock_writer
        await protocol.shutdown()
        mock_writer.close.assert_awaited_once()
        mock_physical_device.dispatch_nowait.assert_called_once_with(
            ATTR_CONNECTED, False
        )
        mock_physical_device.shutdown.assert_awaited_once()
        mock_cancel_tasks.assert_called_once()
        assert mock_empty.call_count == 2
        mock_get_nowait.assert_called_once()
        mock_task_done.assert_called_once()

    @pytest.fixture(name="statistics")
    @patch("asyncio.Queue.task_done")
    @patch("asyncio.create_task")
    @patch("pyplumio.protocol.AsyncProtocol.connection_lost", new_callable=Mock)
    @patch("pyplumio.protocol.FrameWriter.write")
    @patch(
        "pyplumio.protocol.FrameReader.read",
        side_effect=(check_device_request, response, ProtocolError, Exception, OSError),
    )
    @patch("pyplumio.devices.ecomax.EcoMAX.on_event_connected")
    @patch(
        "pyplumio.devices.Device.dispatch",
        autospec=True,
        side_effect=Device.dispatch,
    )
    async def test_frame_handler(
        self,
        mock_dispatch,
        mock_on_event_connected,
        mock_read,
        mock_write,
        mock_connection_lost,
        mock_create_task,
        mock_task_done,
        caplog,
    ) -> Statistics:
        """Test frame handler and return statistics."""
        protocol = AsyncProtocol()
        protocol._write_queue.put_nowait(request)
        mock_reader = AsyncMock(spec=asyncio.StreamReader, autospec=True)
        mock_writer = AsyncMock(spec=asyncio.StreamWriter, autospec=True)
        protocol.connected.set()

        # Test initial statistics.
        statistics = protocol.statistics
        assert statistics.sent_bytes == 0
        assert statistics.sent_frames == 0
        assert statistics.received_bytes == 0
        assert statistics.received_frames == 0

        with caplog.at_level(logging.DEBUG):
            await protocol.frame_handler(
                reader=FrameReader(mock_reader), writer=FrameWriter(mock_writer)
            )

        # Test write (sent once on CheckDeviceRequest, not on Response).
        mock_task_done.assert_called_once()
        mock_write.assert_awaited_once_with(request)
        assert protocol._write_queue.empty()

        # Test read and device creation.
        assert mock_read.await_count == 5
        ecomax = protocol.get_nowait("ecomax")
        assert ecomax is not None
        assert ecomax.get_nowait(ATTR_CONNECTED) is True
        mock_dispatch.assert_awaited_once_with(ecomax, ATTR_CONNECTED, True)

        # Test log messages.
        assert "Can't process received frame" in caplog.text
        assert "Unexpected exception" in caplog.text

        # Test connection lost.
        mock_connection_lost.assert_called_once()
        mock_create_task.assert_called_once_with(
            mock_connection_lost.return_value, name=None
        )

        return statistics

    @patch("asyncio.create_task")
    @patch("pyplumio.protocol.AsyncProtocol.connection_lost", new_callable=Mock)
    async def test_frame_handler_with_stream_ended_mid_frame(
        self, mock_connection_lost, mock_create_task
    ) -> None:
        """Test frame handler on a stream that ended in the middle of a frame.

        The rest of the frame can never arrive, so the handler must
        report a lost connection instead of reading again.
        """
        stream_reader = asyncio.StreamReader()
        stream_reader.feed_data(ProgramVersionRequest().raw_bytes[:-1])
        stream_reader.feed_eof()
        mock_writer = AsyncMock(spec=asyncio.StreamWriter, autospec=True)
        protocol = AsyncProtocol()
        protocol.connected.set()

        # A handler that reads again gets the same error at once, without
        # ever returning to the event loop, so limit it to a few reads.
        with patch.object(
            protocol.connected, "is_set", side_effect=(True, True, True, False)
        ) as mock_is_set:
            await protocol.frame_handler(
                reader=FrameReader(stream_reader), writer=FrameWriter(mock_writer)
            )

        mock_connection_lost.assert_called_once()
        mock_create_task.assert_called_once_with(
            mock_connection_lost.return_value, name=None
        )
        mock_is_set.assert_called_once()
        assert protocol.statistics.connection_losses == 1
        assert protocol.statistics.failed_frames == 0

    @patch("asyncio.create_task")
    @patch("pyplumio.protocol.AsyncProtocol.connection_lost", new_callable=Mock)
    @patch("pyplumio.protocol.FrameReader.read", side_effect=(response, OSError))
    @patch("pyplumio.devices.ecomax.EcoMAX.handle_frame", side_effect=ProtocolError)
    async def test_frame_handler_error_does_not_mark_connected(
        self, mock_handle_frame, mock_read, mock_connection_lost, mock_create_task
    ) -> None:
        """Test that a frame handling error does not mark the device connected."""
        protocol = AsyncProtocol()
        protocol.connected.set()
        await protocol.frame_handler(
            reader=FrameReader(AsyncMock(spec=asyncio.StreamReader)),
            writer=FrameWriter(AsyncMock(spec=asyncio.StreamWriter)),
        )
        ecomax = protocol.get_nowait("ecomax")
        assert ecomax is not None
        assert not ecomax.get_nowait(ATTR_CONNECTED)
        assert protocol.statistics.failed_frames == 1

    @patch("asyncio.create_task")
    @patch("pyplumio.protocol.AsyncProtocol.connection_lost", new_callable=Mock)
    @patch(
        "pyplumio.protocol.FrameReader.read",
        side_effect=(
            None,
            RegulatorDataMessage(recipient=DeviceType.ALL, sender=DeviceType.ECOMAX),
            Response(recipient=DeviceType.ECONET, sender=DeviceType.ECOMAX),
            check_device_request,
            check_device_request,
            check_device_request,
            OSError,
        ),
    )
    @patch("pyplumio.devices.ecomax.EcoMAX.on_event_connected", new_callable=AsyncMock)
    async def test_frame_handler_poll_token_turn_taking(
        self,
        mock_on_event_connected,
        mock_read,
        mock_connection_lost,
        mock_create_task,
    ) -> None:
        """Test that queued frames drain one per CheckDeviceRequest poll."""
        protocol = AsyncProtocol()
        protocol.connected.set()
        first_request = Request()
        second_request = Request()
        protocol._write_queue.put_nowait(first_request)
        protocol._write_queue.put_nowait(second_request)
        written: list[tuple[Frame, int]] = []

        async def write(frame: Frame) -> None:
            """Note the frame and the number of frames read before it."""
            written.append((frame, mock_read.await_count))

        with patch("pyplumio.protocol.FrameWriter.write", side_effect=write):
            await protocol.frame_handler(
                reader=FrameReader(AsyncMock(spec=asyncio.StreamReader)),
                writer=FrameWriter(AsyncMock(spec=asyncio.StreamWriter)),
            )

        assert [reads for _, reads in written] == [4, 5, 6]
        assert written[0][0] is first_request
        assert written[1][0] is second_request
        assert isinstance(written[2][0], DeviceAvailableResponse)
        assert written[2][0].recipient == DeviceType.ECOMAX
        assert written[2][0].data[ATTR_NETWORK_INFO] is protocol.network_info

    @patch("asyncio.create_task")
    @patch("pyplumio.protocol.AsyncProtocol.connection_lost", new_callable=Mock)
    @patch(
        "pyplumio.protocol.FrameReader.read",
        side_effect=(
            ProgramVersionRequest(
                recipient=DeviceType.ECONET, sender=DeviceType.ECOMAX
            ),
            check_device_request,
            OSError,
        ),
    )
    @patch("pyplumio.devices.ecomax.EcoMAX.on_event_connected", new_callable=AsyncMock)
    async def test_frame_handler_immediate_reply_for_non_poll_request(
        self,
        mock_on_event_connected,
        mock_read,
        mock_connection_lost,
        mock_create_task,
    ) -> None:
        """Test that non-poll unicast requests are replied to immediately."""
        protocol = AsyncProtocol()
        protocol.connected.set()
        queued_request = Request()
        protocol._write_queue.put_nowait(queued_request)
        written: list[tuple[Frame, int]] = []

        async def write(frame: Frame) -> None:
            """Note the frame and the number of frames read before it."""
            written.append((frame, mock_read.await_count))

        with patch("pyplumio.protocol.FrameWriter.write", side_effect=write):
            await protocol.frame_handler(
                reader=FrameReader(AsyncMock(spec=asyncio.StreamReader)),
                writer=FrameWriter(AsyncMock(spec=asyncio.StreamWriter)),
            )

        assert [reads for _, reads in written] == [1, 2]
        assert isinstance(written[0][0], ProgramVersionResponse)
        assert written[0][0].recipient == DeviceType.ECOMAX
        assert written[1][0] is queued_request

    @patch("asyncio.create_task")
    @patch("pyplumio.protocol.AsyncProtocol.connection_lost", new_callable=Mock)
    @patch(
        "pyplumio.protocol.FrameReader.read",
        side_effect=(
            CheckDeviceRequest(recipient=DeviceType.ALL, sender=DeviceType.ECOMAX),
            Request(recipient=DeviceType.ECONET, sender=DeviceType.ECOMAX),
            OSError,
        ),
    )
    @patch("pyplumio.devices.ecomax.EcoMAX.on_event_connected", new_callable=AsyncMock)
    async def test_frame_handler_ignores_broadcast_and_responseless_requests(
        self,
        mock_on_event_connected,
        mock_read,
        mock_connection_lost,
        mock_create_task,
    ) -> None:
        """Test that broadcast and response-less requests emit no reply."""
        protocol = AsyncProtocol()
        protocol.connected.set()
        queued_request = Request()
        protocol._write_queue.put_nowait(queued_request)
        written: list[Frame] = []

        async def write(frame: Frame) -> None:
            """Record any written frame."""
            written.append(frame)

        with patch("pyplumio.protocol.FrameWriter.write", side_effect=write):
            await protocol.frame_handler(
                reader=FrameReader(AsyncMock(spec=asyncio.StreamReader)),
                writer=FrameWriter(AsyncMock(spec=asyncio.StreamWriter)),
            )

        assert written == []
        assert protocol._write_queue.qsize() == 1
        assert protocol._write_queue.get_nowait() is queued_request

    @pytest.mark.usefixtures("frozen_time")
    async def test_statistics(self, statistics: Statistics) -> None:
        """Test protocol statistics."""
        assert statistics.sent_bytes == 10
        assert statistics.sent_frames == 1
        assert statistics.received_bytes == 20
        assert statistics.received_frames == 2
        assert statistics.failed_frames == 1
        statistics.reset_transfer_statistics()
        assert statistics.sent_bytes == 0
        assert statistics.sent_frames == 0
        assert statistics.received_bytes == 0
        assert statistics.sent_bytes == 0
        assert statistics.failed_frames == 0

        # Test device statistics.
        device_statistics = statistics.devices.pop()
        assert device_statistics.address == DeviceType.ECOMAX
        await device_statistics.update_last_seen()
        assert device_statistics.last_seen == datetime.now()
