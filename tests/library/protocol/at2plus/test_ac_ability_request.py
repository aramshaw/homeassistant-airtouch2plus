"""Issue #15: the aircon ability (capabilities) request must not hang.

AC1 "setup forwards platforms only once the ability is set" -> unit, tests/test_setup_migration.py
AC2 "setup completes if the ability never arrives" -> unit, tests/test_setup_migration.py
AC3 "no reply: re-sent after its timeout; late ability applied, entities updated" -> library (fake transport)
AC4 "a reply that fails to parse leads to a re-send" -> library (fake transport)
AC5 "after stop() no task the client created is pending" -> library (recording task creator)
AC6 "unique IDs unchanged" -> existing tests/test_climate_entity.py::test_unique_id_is_unchanged
AC7 "real system after several restarts" -> MANUAL
"""
import asyncio
import importlib
import logging
import unittest
from unittest.mock import patch

from airtouch2.at2plus.At2PlusAircon import At2PlusAircon
from airtouch2.at2plus.At2PlusClient import At2PlusClient
from airtouch2.common.Buffer import Buffer
from airtouch2.protocol.at2plus.control_status_common import (
    ControlStatusSubHeader,
    ControlStatusSubType,
    SubDataLength,
)
from airtouch2.protocol.at2plus.enums import AcFanSpeed, AcMode, AcPower, AcSetMode
from airtouch2.protocol.at2plus.extended_common import ExtendedMessageSubType, ExtendedSubHeader
from airtouch2.protocol.at2plus.message_common import AddressMsgType, Header, Message, MessageType
from airtouch2.protocol.at2plus.messages.AcAbilityMessage import (
    AcAbility,
    RequestAcAbilityMessage,
    SetpointLimits,
)
from airtouch2.protocol.at2plus.messages.AcStatus import AC_STATUS_LENGTH, AcStatus

LOGGER_NAME = "airtouch2.at2plus.At2PlusClient"
# The module, not the class the package re-exports under the same name.
client_module = importlib.import_module("airtouch2.at2plus.At2PlusClient")


def _ability(ac_id: int = 0, name: str = "TestModel") -> AcAbility:
    return AcAbility(
        ac_id, name, 0, 4,
        [AcSetMode.HEAT, AcSetMode.COOL], [AcFanSpeed.LOW, AcFanSpeed.HIGH],
        SetpointLimits(16, 30),
    )


def _status_frame(*ac_ids: int) -> Message:
    statuses = b"".join(
        AcStatus(i, AcPower.ON, AcMode.COOL, AcFanSpeed.LOW, 22, 23.5,
                 False, False, False, False, 0).to_bytes()
        for i in ac_ids
    )
    subheader = ControlStatusSubHeader(
        ControlStatusSubType.AC_STATUS, SubDataLength(0, len(ac_ids), AC_STATUS_LENGTH))
    data = subheader.to_bytes() + statuses
    return Message(
        Header(AddressMsgType.NORMAL, MessageType.CONTROL_STATUS, len(data), _received=True),
        Buffer.from_bytes(data),
    )


def _ability_frame(ability_bytes: bytes) -> Message:
    data = ExtendedSubHeader(ExtendedMessageSubType.ABILITY).to_bytes() + ability_bytes
    return Message(
        Header(AddressMsgType.EXTENDED, MessageType.EXTENDED, len(data), _received=True),
        Buffer.from_bytes(data),
    )


async def _until(condition, timeout: float = 1.0) -> bool:
    """Poll a condition on the event loop; short sleeps, no fixed waits."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        if loop.time() > deadline:
            return False
        await asyncio.sleep(0.002)
    return True


def _timings(reply: float = 0.01, delays: tuple = (0.001, 0.001), slow: float = 0.005):
    """Short protocol timings (create=True: without the fix, tests fail on their asserts)."""
    return [
        patch.object(client_module, "ABILITY_REPLY_TIMEOUT_SECONDS", reply, create=True),
        patch.object(client_module, "ABILITY_RETRY_DELAYS_SECONDS", delays, create=True),
        patch.object(client_module, "ABILITY_SLOW_RETRY_SECONDS", slow, create=True),
    ]


class AbilityRequestTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.created_tasks: list[asyncio.Task] = []

        def task_creator(coro, **kwargs):
            task = asyncio.get_running_loop().create_task(coro, **kwargs)
            self.created_tasks.append(task)
            return task

        self.client = At2PlusClient("localhost", task_creator=task_creator)
        self.sent: list = []

        async def fake_send(msg):
            self.sent.append(msg)

        self.client._client.send = fake_send

    async def asyncTearDown(self):
        await self.client.stop()
        for task in self.created_tasks:
            if not task.done():
                task.cancel()

    def use_timings(self, **kwargs):
        for p in _timings(**kwargs):
            p.start()
            self.addCleanup(p.stop)

    def ability_requests(self) -> list:
        return [m for m in self.sent if isinstance(m, RequestAcAbilityMessage)]

    async def receive(self, message: Message) -> None:
        async def fake_read():
            return message

        self.client._read_message = fake_read
        await self.client.handle_one_message()


class TestAbilityRequestRetries(AbilityRequestTestCase):
    async def test_request_with_no_reply_is_sent_again_after_its_timeout(self):
        self.use_timings()
        await self.receive(_status_frame(0))

        self.assertTrue(await _until(lambda: len(self.ability_requests()) >= 2))
        self.assertTrue(all(m.ac_id == 0 for m in self.ability_requests()))

    async def test_reply_that_fails_to_parse_leads_to_a_resend(self):
        # A long reply timeout: only the bad reply can trigger the re-send in time.
        self.use_timings(reply=30)
        await self.receive(_status_frame(0))
        self.assertTrue(await _until(lambda: len(self.ability_requests()) == 1))

        # Valid frame, but the ability inside is cut short.
        await self.receive(_ability_frame(_ability().to_bytes()[:20]))

        self.assertTrue(await _until(lambda: len(self.ability_requests()) >= 2))
        self.assertIsNone(self.client.aircons_by_id[0].ability)

        # The re-sent request waits for its own reply: the bad reply's wake-up is spent.
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.ability_requests()), 2)

    async def test_late_ability_is_applied_and_entities_are_told_straight_away(self):
        self.use_timings()
        await self.receive(_status_frame(0))
        self.assertTrue(await _until(lambda: len(self.ability_requests()) >= 2))
        aircon = self.client.aircons_by_id[0]
        updates: list[None] = []
        aircon.add_callback(lambda: updates.append(None))

        await self.receive(_ability_frame(_ability(name="TestModel").to_bytes()))

        self.assertEqual(aircon.ability.name, "TestModel")
        self.assertEqual(len(updates), 1)  # told straight away, no new status needed
        await asyncio.wait_for(aircon.wait_until_ready(), 1)

        # Once it has the ability, the client stops asking.
        sent_after = len(self.ability_requests())
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.ability_requests()), sent_after)

    async def test_one_warning_after_the_fast_attempts_then_slow_retries_continue(self):
        self.use_timings()
        with self.assertLogs(LOGGER_NAME, level="WARNING") as logs:
            await self.receive(_status_frame(0))
            self.assertTrue(await _until(lambda: len(self.ability_requests()) >= 8))
        warnings = [r for r in logs.records if r.levelno == logging.WARNING]
        self.assertEqual(len(warnings), 1)

    async def test_no_warning_when_the_last_fast_attempt_succeeds(self):
        self.use_timings()  # two pauses: three fast attempts

        async def answer_third_request(msg):
            self.sent.append(msg)
            if isinstance(msg, RequestAcAbilityMessage) and len(self.ability_requests()) == 3:
                asyncio.get_running_loop().create_task(
                    self.receive(_ability_frame(_ability().to_bytes())))

        self.client._client.send = answer_third_request
        with self.assertNoLogs(LOGGER_NAME, level="WARNING"):
            await self.receive(_status_frame(0))
            self.assertTrue(await _until(lambda: len(self.ability_requests()) == 3))
            self.assertTrue(await _until(lambda: self.client.aircons_by_id[0].ability is not None))
            await asyncio.sleep(0.02)
        self.assertEqual(len(self.ability_requests()), 3)

    async def test_a_failed_send_does_not_end_the_retries(self):
        self.use_timings()
        failures = []

        async def flaky_send(msg):
            if isinstance(msg, RequestAcAbilityMessage) and not failures:
                failures.append(msg)
                raise ConnectionError("disconnected")
            self.sent.append(msg)

        self.client._client.send = flaky_send
        await self.receive(_status_frame(0))

        self.assertTrue(await _until(lambda: len(self.ability_requests()) >= 1))
        self.assertEqual(len(failures), 1)

    async def test_ability_for_an_unknown_aircon_is_ignored(self):
        self.use_timings(reply=30)
        await self.receive(_status_frame(0))
        self.assertTrue(await _until(lambda: len(self.ability_requests()) == 1))

        await self.receive(_ability_frame(_ability(ac_id=5).to_bytes()))

        self.assertNotIn(5, self.client.aircons_by_id)
        self.assertIsNone(self.client.aircons_by_id[0].ability)


class TestStop(AbilityRequestTestCase):
    async def test_stop_leaves_no_pending_task_while_a_request_is_waiting(self):
        self.use_timings(reply=30)
        await self.receive(_status_frame(0))
        self.assertTrue(await _until(lambda: len(self.ability_requests()) == 1))
        self.assertTrue(self.created_tasks)

        await self.client.stop()

        pending = [t for t in self.created_tasks if not t.done()]
        self.assertEqual(pending, [])


class TestAirconAbilityCallbacks(unittest.TestCase):
    def test_setting_the_ability_notifies_subscribers(self):
        status = AcStatus(0, AcPower.ON, AcMode.COOL, AcFanSpeed.LOW, 22, 23.5,
                          False, False, False, False, 0)
        aircon = At2PlusAircon(status, client=None)
        updates: list[None] = []
        aircon.add_callback(lambda: updates.append(None))

        aircon._set_ability(_ability())

        self.assertEqual(len(updates), 1)
