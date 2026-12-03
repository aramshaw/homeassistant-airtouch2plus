"""Issue #31: a lost zone-names request must be asked for again.

AC1 "first names send fails (ConnectionError): nothing escapes, names asked again later" -> library (fake transport)
AC2 "no names reply: asked again on a later group status, at most once per interval" -> library (fake transport, fake clock)
AC3 "once a names reply is applied, no further names requests" -> library (fake transport)
AC4 "gate passes" -> gate
"""
import asyncio
import importlib
import unittest
from unittest.mock import patch

from airtouch2.at2plus.At2PlusClient import At2PlusClient
from airtouch2.common.Buffer import Buffer
from airtouch2.protocol.at2plus.control_status_common import (
    ControlStatusSubHeader,
    ControlStatusSubType,
    SubDataLength,
)
from airtouch2.protocol.at2plus.enums import GroupPower
from airtouch2.protocol.at2plus.extended_common import ExtendedMessageSubType, ExtendedSubHeader
from airtouch2.protocol.at2plus.message_common import AddressMsgType, Header, Message, MessageType
from airtouch2.protocol.at2plus.messages.GroupNames import RequestGroupNamesMessage
from airtouch2.protocol.at2plus.messages.GroupStatus import GROUP_STATUS_LENGTH, GroupStatus

# The module, not the class the package re-exports under the same name.
client_module = importlib.import_module("airtouch2.at2plus.At2PlusClient")


def _group_status_frame(*group_ids: int) -> Message:
    statuses = b"".join(
        GroupStatus(i, GroupPower.ON, 50, False, False).to_bytes() for i in group_ids)
    subheader = ControlStatusSubHeader(
        ControlStatusSubType.GROUP_STATUS, SubDataLength(0, len(group_ids), GROUP_STATUS_LENGTH))
    data = subheader.to_bytes() + statuses
    return Message(
        Header(AddressMsgType.NORMAL, MessageType.CONTROL_STATUS, len(data), _received=True),
        Buffer.from_bytes(data),
    )


def _names_frame(names: dict[int, str]) -> Message:
    body = b"".join(bytes([i]) + n.encode("ascii").ljust(8, b"\x00") for i, n in names.items())
    data = ExtendedSubHeader(ExtendedMessageSubType.GROUP_NAME).to_bytes() + body
    return Message(
        Header(AddressMsgType.EXTENDED, MessageType.EXTENDED, len(data), _received=True),
        Buffer.from_bytes(data),
    )


class GroupNamesTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.created_tasks: list[asyncio.Task] = []

        def task_creator(coro, **kwargs):
            task = asyncio.get_running_loop().create_task(coro, **kwargs)
            self.created_tasks.append(task)
            return task

        self.client = At2PlusClient("localhost", task_creator=task_creator)
        self.sent: list = []
        self.fail_sends = 0
        self.now = 1000.0

        async def fake_send(msg):
            if self.fail_sends and isinstance(msg, RequestGroupNamesMessage):
                self.fail_sends -= 1
                raise ConnectionError("disconnected")
            self.sent.append(msg)

        self.client._client.send = fake_send
        clock = patch.object(client_module, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    async def asyncTearDown(self):
        await self.client.stop()

    def name_requests(self) -> list:
        return [m for m in self.sent if isinstance(m, RequestGroupNamesMessage)]

    async def receive(self, message: Message) -> None:
        async def fake_read():
            return message

        self.client._read_message = fake_read
        await self.client.handle_one_message()
        # Let the handler task the message started run to its end.
        await asyncio.gather(*self.created_tasks, return_exceptions=True)

    def task_errors(self) -> list:
        return [t.exception() for t in self.created_tasks if t.done() and not t.cancelled() and t.exception()]


class TestGroupNamesRetry(GroupNamesTestCase):
    async def test_failed_names_send_is_contained_and_asked_again_later(self):
        self.fail_sends = 1
        await self.receive(_group_status_frame(0, 1))

        self.assertEqual(self.task_errors(), [])
        self.assertEqual(len(self.name_requests()), 0)

        # The send never went out, so the next group status asks straight away.
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 1)

        await self.receive(_names_frame({0: "Lounge", 1: "Study"}))
        self.assertEqual(self.client.groups_by_id[1].name, "Study")

    async def test_unanswered_request_is_repeated_but_not_more_than_every_interval(self):
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 1)

        self.now += client_module.GROUP_NAMES_RETRY_SECONDS - 1
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 1)

        self.now += 2
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 2)

        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 2)

    async def test_names_applied_after_a_repeat_stop_further_requests(self):
        await self.receive(_group_status_frame(0, 1))
        self.now += client_module.GROUP_NAMES_RETRY_SECONDS + 1
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 2)

        await self.receive(_names_frame({0: "Lounge", 1: "Study"}))
        self.assertEqual(self.client.groups_by_id[0].name, "Lounge")

        self.now += 10 * client_module.GROUP_NAMES_RETRY_SECONDS
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 2)

    async def test_names_arriving_promptly_mean_no_repeat(self):
        await self.receive(_group_status_frame(0))
        await self.receive(_names_frame({0: "Lounge"}))

        self.now += 10 * client_module.GROUP_NAMES_RETRY_SECONDS
        await self.receive(_group_status_frame(0))
        self.assertEqual(len(self.name_requests()), 1)
