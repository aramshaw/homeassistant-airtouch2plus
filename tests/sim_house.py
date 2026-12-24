"""A small simulated house for closed-loop room control tests (#74).

A simple model with made-up numbers, not a physics engine. Each minute:

- Each room drifts towards the outside temperature at its own `leak` rate
  (its heat gain or loss to outside, per minute, as `outside` changes).
- The inverter aircon cools or heats (#110) by an output that rises with how
  far the return air is on the wrong side of the set-point, from `min_output`
  to `max_output` over `span` °C, and is off on the right side of it. Return
  air is the damper-weighted mix of the open rooms plus `return_offset` (it
  reads warmer than the rooms).
- The aircon works to the set-point of `response_delay` minutes ago (#83,
  #110): the rooms feel a set-point move only that long after it. One that
  has just turned on works to its set-point at once.
- Each open zone gets the output in proportion to its damper over the total
  of the open dampers.
- A room's sensor reports every `report_every` minutes, and keeps its last
  report in between.
- While the connection is `down`, no status arrives. A command sent in the
  minute before it drops is lost with it.

The real runner and logic drive it, through the fake client from
test_room_control_runner.py, on a fake clock. Commands the runner sends are
applied to the model and echoed in the next status, as the controller does.
The aircon only reports whole-degree set-points. No randomness, no real time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Callable

from airtouch2.protocol.at2plus.enums import AcMode, AcPower
from test_room_control_runner import Clock, FakeAircon, FakeClient, FakeGroup, FakeHass, FakeStates

from custom_components.airtouch2plus.room_control import Config, Reason, Settings, ZoneSettings
from custom_components.airtouch2plus.room_control_runner import RoomControlRunner


@dataclass
class Room:
    """A room on one zone. A room with no target has no sensor mapped: room
    control leaves its damper alone, and it counts towards the airflow floor."""

    zone_id: int
    name: str
    target: float | None
    temperature: float
    leak: float = 0.006  # per minute, towards the outside temperature
    damper: int = 100
    report_every: int = 1  # minutes between the sensor's reports
    sensor_dies: int | None = None  # the minute its sensor becomes unavailable

    @property
    def sensor(self) -> str:
        return f"sensor.sim_{self.name.lower().replace(' ', '_')}_temperature"


@dataclass
class Minute:
    """What the runner saw at one tick, and what it sent."""

    minute: int
    temperatures: dict[int, float]  # as the room sensors reported them
    dampers: dict[int, int]  # as the zone statuses reported them
    setpoint: int  # as the aircon status reported it
    dampers_sent: dict[int, int] = field(default_factory=dict)
    setpoint_sent: int | None = None
    setpoint_reason: Reason | None = None  # the supervisor's reason at this tick


class House:
    """Rooms on one aircon. It is off until the first minute, then turns on
    with the Room control switch already on; with `running`, it has been
    running at `setpoint` and the switch turns on (#110)."""

    def __init__(
        self,
        rooms: list[Room],
        setpoint: int = 26,
        outside: Callable[[int], float] = lambda minute: 36.0,
        config: Config | None = None,
        manual_hold: float = 3600.0,
        return_offset: float = 1.0,
        min_output: float = 0.06,  # °C per minute, shared between the open rooms
        max_output: float = 0.76,
        span: float = 0.5,  # °C of return air over the set-point for full output
        spill_zone: int | None = None,  # the zone the airflow floor opens first (#93)
        mode: AcMode = AcMode.COOL,
        response_delay: int = 45,  # minutes before the rooms feel a set-point move
        running: bool = False,
        down: Callable[[int], bool] = lambda minute: False,  # the connection, by the minute
    ) -> None:
        self.rooms = {room.zone_id: room for room in rooms}
        self.setpoint = setpoint
        self.mode = mode
        self.response_delay = response_delay
        self._setpoints = [setpoint]  # the set-point at each minute so far
        self.outside = outside
        self.down = down
        self.return_offset = return_offset
        self.min_output = min_output
        self.max_output = max_output
        self.span = span
        self.minute = 0
        self.history: list[Minute] = []

        self.clock = Clock()
        self.client = FakeClient()
        self.aircon = FakeAircon(self.client, mode=mode, set_point=float(setpoint),
                                 power=AcPower.ON if running else AcPower.OFF)
        self.groups = {
            room.zone_id: FakeGroup(self.client, room.zone_id, room.name, damp=room.damper)
            for room in rooms
        }
        self.states = FakeStates(self.clock)
        self._report_sensors()
        settings = Settings(
            config=config or Config(),
            zones={room.zone_id: ZoneSettings(sensor=room.sensor, target=room.target)
                   for room in rooms if room.target is not None},
            manual_hold=manual_hold,
            **({} if spill_zone is None else {"spill_zone": spill_zone}),
        )
        self.runner = RoomControlRunner(FakeHass(self.states), self.client, settings, clock=self.clock)
        self.client.add_connection_callback(self.runner._on_connection)
        self.runner.set_enabled(True)
        self._seen = {"aircon": 0, **{zone_id: 0 for zone_id in self.groups}}

    # The model

    def return_air(self) -> float:
        total = sum(room.damper for room in self.rooms.values())
        mix = sum(room.temperature * room.damper for room in self.rooms.values()) / total
        return mix + self.return_offset

    def heating(self) -> bool:
        return self.mode in (AcMode.HEAT, AcMode.AUTO_HEAT)

    def felt_setpoint(self) -> float:
        """The set-point the aircon works to now."""
        return self._setpoints[max(0, len(self._setpoints) - 1 - self.response_delay)]

    def turn_on(self) -> None:
        """An aircon that was off has no old set-point the rooms still feel."""
        self.aircon.status = SimpleNamespace(**{**vars(self.aircon.status), "power": AcPower.ON})
        self._setpoints = []

    def output(self) -> float:
        """°C per minute, shared between the open rooms, cooling or heating."""
        error = self.return_air() - self.felt_setpoint()
        if self.heating():
            error = -error
        if error < 0:
            return 0.0
        return self.min_output + (self.max_output - self.min_output) * min(1.0, error / self.span)

    def _physics(self) -> None:
        output = self.output() * (1 if self.heating() else -1)
        outside = self.outside(self.minute)
        total = sum(room.damper for room in self.rooms.values())
        for room in self.rooms.values():
            room.temperature += room.leak * (outside - room.temperature) + output * room.damper / total

    # The controller

    def _report_status(self) -> None:
        """A full status with the model's set-point and dampers: the echo of
        anything sent the minute before."""
        self.aircon.status = SimpleNamespace(**{**vars(self.aircon.status), "set_point": float(self.setpoint), "mode": self.mode})
        for zone_id, group in self.groups.items():
            group.status = SimpleNamespace(**{**vars(group.status), "damp": self.rooms[zone_id].damper})

    def _report_sensors(self) -> None:
        for room in self.rooms.values():
            if room.sensor_dies is not None and self.minute >= room.sensor_dies:
                self.states.set(room.sensor, "unavailable")
            elif self.minute % room.report_every == 0:
                self.states.set(room.sensor, round(room.temperature, 1))

    def _apply_commands(self, record: Minute) -> None:
        lost = self.down(self.minute + 1)
        calls = self.aircon.calls[self._seen["aircon"]:]
        self._seen["aircon"] = len(self.aircon.calls)
        for name, args in calls:
            assert name == "set_setpoint", f"room control sent the aircon {name}"
            record.setpoint_sent = args[0]
            if not lost:
                self.setpoint = int(round(args[0]))  # whole degrees, as the aircon reports
        for zone_id, group in self.groups.items():
            calls = group.calls[self._seen[zone_id]:]
            self._seen[zone_id] = len(group.calls)
            for name, args in calls:
                assert name == "set_damp", f"room control sent zone {zone_id} {name}"
                record.dampers_sent[zone_id] = args[0]
                if not lost:
                    self.rooms[zone_id].damper = args[0]

    # Driving it

    def step(self) -> Minute:
        """One minute: the house warms or cools, the controller reports, room
        control ticks, and what it sent is applied."""
        if self.aircon.is_on():
            self._physics()
        else:
            self.turn_on()
        self.minute += 1
        self._setpoints.append(self.setpoint)
        self.clock.now += 60
        down = self.down(self.minute)
        if self.client.connected is down:
            self.client.set_connected(not down)
        if not down:
            self._report_status()
        self._report_sensors()
        record = Minute(
            minute=self.minute,
            temperatures={z: round(r.temperature, 1) for z, r in self.rooms.items()},
            dampers={z: r.damper for z, r in self.rooms.items()},
            setpoint=self.setpoint,
        )
        self.runner.tick()
        if self.runner.setpoint is not None:
            record.setpoint_reason = self.runner.setpoint.reason
        self._apply_commands(record)
        self._setpoints[-1] = self.setpoint
        self.history.append(record)
        return record

    def run(self, minutes: int, on_minute: Callable[[House], None] | None = None) -> None:
        for _ in range(minutes):
            if on_minute is not None:
                on_minute(self)
            self.step()

    # Changes made by hand

    def set_damper_by_hand(self, zone_id: int, damper: int) -> None:
        self.rooms[zone_id].damper = damper

    def set_setpoint_by_hand(self, setpoint: int) -> None:
        self.setpoint = setpoint

    def change_mode(self, mode: AcMode) -> None:
        """As auto does when it changes between cooling and heating (#110)."""
        self.mode = mode
