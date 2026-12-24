"""Issue #35: unload teardown, one zone-name definition, anti-windup edges.

All zones, names and temperatures here are made up.

AC1 "unloading stops the client and removes it; a failed platform unload keeps both"
    -> unit (async_unload_entry with a fake client and fake platform unload).
    The runner stop on a good unload is already covered in test_room_control_runner.py.
AC2 "zone names come from one definition" -> unit (every consumer agrees with the helper)
    plus a source scan: the fallback is written once in the integration
AC3 "integral stays within [lowest on-step setting, 100] while pinned" -> unit (tick, many ticks)
AC4 "no unique ID or name changes" -> unit (names and IDs asserted, as in test_zone_entities.py)
AC5 "gate passes" -> the gate itself
"""
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import custom_components.airtouch2plus as integration
from custom_components.airtouch2plus import const, number as number_platform, sensor as sensor_platform
from custom_components.airtouch2plus.Airtouch2PlusGroupEntity import AirTouch2PlusGroupEntity
from custom_components.airtouch2plus.room_control import (
    Aircon,
    Config,
    Mode,
    Snapshot,
    Zone,
    ZoneState,
    _lowest,
    tick,
)

PACKAGE = Path(integration.__file__).parent


# AC1: unload


class FakeRunner:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


class FakeClient:
    def __init__(self):
        self.stopped = False

    async def stop(self):
        self.stopped = True


def unload(platforms_unload_ok):
    client, runner = FakeClient(), FakeRunner()

    async def unload_platforms(entry, platforms):
        return platforms_unload_ok

    hass = SimpleNamespace(
        data={"airtouch2plus": {"e1": client}},
        config_entries=SimpleNamespace(async_unload_platforms=unload_platforms),
    )
    entry = SimpleNamespace(entry_id="e1", runtime_data=runner)
    result = asyncio.run(integration.async_unload_entry(hass, entry))
    return result, hass, client, runner


def test_unloading_the_entry_stops_the_client_and_removes_it():
    result, hass, client, _ = unload(True)

    assert result is True
    assert client.stopped
    assert "e1" not in hass.data["airtouch2plus"]


def test_a_failed_platform_unload_keeps_the_client_running():
    result, hass, client, runner = unload(False)

    assert result is False
    assert not client.stopped
    assert hass.data["airtouch2plus"]["e1"] is client
    assert not runner.stopped


# AC2: zone names


def group(zone_id, name):
    client = SimpleNamespace(aircons_by_id={0: object()}, connected=True)
    return SimpleNamespace(
        name=name, status=SimpleNamespace(id=zone_id, damp=50), _client=client
    )


@pytest.mark.parametrize("name", ["Lounge", None])
def test_every_zone_label_comes_from_the_one_definition(name):
    g = group(4, name)
    expected = const.zone_name(g)

    assert AirTouch2PlusGroupEntity(g).name == expected
    assert number_platform.AirTouch2PlusZoneDamper(g).name == f"{expected} Damper"
    assert sensor_platform.zone_name is const.zone_name
    assert const.zone_labels({4: g}) == {4: expected}


def test_the_fallback_name_is_group_and_the_id():
    assert const.zone_name(group(4, None)) == "Group 4"
    assert const.zone_name(group(4, "Lounge")) == "Lounge"


def test_the_group_fallback_is_written_once_in_the_integration():
    # The bundled library has its own copy; it can't import the integration.
    # Count occurrences, not files: a second copy inside const.py must fail too.
    pattern = re.compile(r"""f["']Group \{""")
    copies = {
        path.name: len(pattern.findall(path.read_text(encoding="utf-8")))
        for path in PACKAGE.glob("*.py")
    }
    assert {name: n for name, n in copies.items() if n} == {"const.py": 1}


def test_the_status_sensor_keys_its_zones_by_the_shared_name():
    advice = SimpleNamespace(
        status="ok", reason=SimpleNamespace(value="adjusted"), change=None, suggested=50, current=50
    )
    runner = SimpleNamespace(
        ac_id=0,
        client=SimpleNamespace(groups_by_id={4: group(4, "Lounge"), 5: group(5, None)}),
        reason=None,
        zones={4: advice, 5: advice},
    )
    zones = sensor_platform.RoomControlStatus(runner).extra_state_attributes["zones"]
    assert list(zones) == ["Lounge", "Group 5"]


def test_zone_entity_unique_ids_are_unchanged():
    g = group(4, "Lounge")
    assert AirTouch2PlusGroupEntity(g).unique_id == "at2plus_group_4"
    assert number_platform.AirTouch2PlusZoneDamper(g).unique_id == "at2plus_group_4_damper"


# AC3: anti-windup

COOL_ON = Aircon(on=True, connected=True, mode=Mode.COOL)


def run_ticks(config, *, damper, temperature, ticks, dt, target=22.0, state=None):
    """Hold one zone's room at `temperature` for `ticks` ticks, `dt` seconds apart.
    The damper stays where the zone is (nothing applies the advice)."""
    state = {} if state is None else state
    for n in range(ticks):
        now = 1000.0 + n * dt
        zone = Zone(1, True, damper, temperature, now, target)
        snapshot = Snapshot(now=now, aircon=COOL_ON, zones=(zone,), other_dampers=(100,))
        recs, state = tick(snapshot, state, config)
    return recs[1], state


def test_the_integral_cannot_pass_100_in_the_tick_that_saturates():
    # 80 + 10 * 1 = 90 is not saturated, so the old check let it integrate:
    # 80 + 0.02 * 1 * 2000 = 120.
    _, state = run_ticks(Config(), damper=80, temperature=23.0, ticks=2, dt=2000.0)
    assert state[1].integral <= 100


@pytest.mark.parametrize("zone_min", [30, 32])
def test_the_integral_cannot_pass_the_lowest_setting_in_the_tick_that_saturates(zone_min):
    config = Config(zone_min=zone_min)
    # 45 - 10 * 1 = 35 clears the old check; 45 - 0.02 * 1 * 2000 = 5.
    _, state = run_ticks(config, damper=45, temperature=21.0, ticks=2, dt=2000.0)
    assert state[1].integral >= _lowest(config)


def test_a_zone_minimum_off_the_grid_does_not_wind_the_integral_down_while_pinned():
    config = Config(zone_min=32, kp_cool=10.0, ki_cool=0.02)  # outputs clamp to 35
    # Cold room, 5 degrees under target: the output is pinned at 35. The
    # integral should stop falling once integral - 50 reaches 35. Checking
    # against 32 let it fall to 82.
    rec, state = run_ticks(config, damper=100, temperature=17.0, ticks=60, dt=10.0)
    assert state[1].integral == pytest.approx(_lowest(config) + 50.0)


def test_a_step_that_is_not_saturated_still_stops_at_the_lowest_setting():
    config = Config(zone_min=32, kp_cool=1.0, ki_cool=0.02)  # outputs clamp to 35
    # Half a degree cold: 36 - 1 * 0.5 = 35.5 is not saturated, so the second
    # tick integrates 36 - 0.02 * 0.5 * 300 = 33. That is under the lowest
    # setting (35) but over the raw minimum (32), so only a clamp to 35 holds.
    _, state = run_ticks(config, damper=36, temperature=21.5, ticks=2, dt=300.0)
    assert state[1].integral >= _lowest(config)


def test_the_output_leaves_the_limit_as_soon_as_the_room_turns_round():
    config = Config(zone_min=32, kp_cool=10.0, ki_cool=0.02)
    _, state = run_ticks(config, damper=100, temperature=17.0, ticks=60, dt=10.0)
    # Now 1.5 degrees over target: more air is wanted, from a wound-down integral.
    zone = Zone(1, True, 35, 23.5, 5000.0, 22.0)
    snapshot = Snapshot(now=5000.0, aircon=COOL_ON, zones=(zone,), other_dampers=(100,))
    recs, _ = tick(snapshot, {1: ZoneState(integral=state[1].integral, last_tick=5000.0)}, config)
    assert recs[1].damper == 100  # 85 + 15 = 100, not 82 + 15 = 97 -> 95
