"""Issue #43: a names reply naming an unknown zone id must not raise.

AC1 "names reply with an unknown id applies the known names, raises nothing, stops further requests" -> library (fake transport, reuses issue #31 helpers)
AC2 "gate passes" -> gate
"""
from .test_group_names_request import (
    GroupNamesTestCase,
    _group_status_frame,
    _names_frame,
    client_module,
)


class TestGroupNamesUnknownId(GroupNamesTestCase):
    async def test_unknown_zone_id_is_skipped_and_known_names_applied(self):
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 1)

        # Id 5 is not a zone the controller reports; ids after it must still be named.
        await self.receive(_names_frame({0: "Lounge", 5: "Spare", 1: "Study"}))

        self.assertEqual(self.task_errors(), [])
        self.assertEqual(self.client.groups_by_id[0].name, "Lounge")
        self.assertEqual(self.client.groups_by_id[1].name, "Study")
        self.assertNotIn(5, self.client.groups_by_id)

        # The reply counts as answered: no repeat, even well past the retry interval.
        self.now += 10 * client_module.GROUP_NAMES_RETRY_SECONDS
        await self.receive(_group_status_frame(0, 1))
        self.assertEqual(len(self.name_requests()), 1)
