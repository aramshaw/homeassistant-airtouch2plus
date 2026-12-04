"""Issue #11: setup runs the zone-device migration after the platforms load.

Issue #15: setup waits (with a timeout) for each aircon's ability.
AC1 "platforms load only once the ability is set; device is AC <model>" -> unit (FakeClient, real climate entity)
AC2 "setup completes when the ability never arrives" -> unit (FakeClient, short timeout)
"""
import asyncio
import logging
from types import SimpleNamespace

import custom_components.airtouch2plus as integration
from custom_components.airtouch2plus.Airtouch2PlusClimateEntity import (
    Airtouch2PlusClimateEntity,
)


class FakeAircon:
    """An aircon whose ability arrives when `arrive` is called."""

    def __init__(self, ac_id=0, ready=True):
        self.status = SimpleNamespace(id=ac_id)
        self.ability = None
        self._ready = asyncio.Event()
        if ready:
            self.arrive()

    def arrive(self, name="Model"):
        self.ability = SimpleNamespace(name=name)
        self._ready.set()

    async def wait_until_ready(self):
        await self._ready.wait()


class FakeClient:
    def __init__(self, host):
        self.aircons_by_id = {0: FakeAircon()}
        self.groups_by_id = {0: object(), 1: object(), 2: object()}

    def add_connection_callback(self, callback):
        return lambda: None

    async def connect(self):
        return True

    def run(self):
        pass

    async def wait_for_ac(self):
        pass

    async def stop(self):
        pass


def _entry():
    """A config entry that accepts the options update listener (#22)."""
    return SimpleNamespace(
        entry_id="e1", data={"host": "192.0.2.1"}, options={},
        add_update_listener=lambda listener: None, async_on_unload=lambda func: None,
    )


def test_setup_migrates_zone_devices_after_platforms_load(monkeypatch):
    calls = []

    async def forward(entry, platforms):
        calls.append("platforms")

    def migrate(dev_reg, ent_reg, entries_for_device, group_ids):
        calls.append(("migrate", sorted(group_ids)))

    monkeypatch.setattr(integration, "At2PlusClient", FakeClient)
    monkeypatch.setattr(integration, "migrate_zone_devices", migrate)
    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_forward_entry_setups=forward))
    entry = _entry()

    assert asyncio.run(integration.async_setup_entry(hass, entry)) is True
    assert calls == ["platforms", ("migrate", [0, 1, 2])]


def test_the_damper_slider_platform_is_loaded():
    assert "number" in integration.PLATFORMS


def test_a_failed_migration_does_not_stop_the_integration(monkeypatch):
    async def forward(entry, platforms):
        pass

    def migrate(*args):
        raise RuntimeError("registry trouble")

    monkeypatch.setattr(integration, "At2PlusClient", FakeClient)
    monkeypatch.setattr(integration, "migrate_zone_devices", migrate)
    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_forward_entry_setups=forward))
    entry = _entry()

    assert asyncio.run(integration.async_setup_entry(hass, entry)) is True
    assert "e1" in hass.data["airtouch2plus"]


def _setup_recording_device_names(monkeypatch, client_class):
    """Run setup; the platform forward records each aircon device's name."""
    device_names = []

    async def forward(entry, platforms):
        client = hass.data["airtouch2plus"][entry.entry_id]
        for aircon in client.aircons_by_id.values():
            device_names.append(Airtouch2PlusClimateEntity(aircon).device_info["name"])

    monkeypatch.setattr(integration, "At2PlusClient", client_class)
    monkeypatch.setattr(integration, "migrate_zone_devices", lambda *args: None)
    hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(async_forward_entry_setups=forward))
    entry = _entry()

    async def run():
        # Guard against a hang: setup must finish on its own.
        return await asyncio.wait_for(integration.async_setup_entry(hass, entry), 5)

    return asyncio.run(run()), device_names


def test_setup_waits_for_a_late_ability_before_loading_platforms(monkeypatch):
    class LateAbilityClient(FakeClient):
        def __init__(self, host):
            super().__init__(host)
            self.aircons_by_id = {0: FakeAircon(ready=False)}

        async def wait_for_ac(self):
            # The AC's first status is in; its ability follows shortly after.
            asyncio.get_running_loop().call_later(0.02, self.aircons_by_id[0].arrive, "Model")

    result, device_names = _setup_recording_device_names(monkeypatch, LateAbilityClient)

    assert result is True
    assert device_names == ["AC Model"]


def test_setup_completes_when_the_ability_never_arrives(monkeypatch, caplog):
    class NoAbilityClient(FakeClient):
        def __init__(self, host):
            super().__init__(host)
            self.aircons_by_id = {0: FakeAircon(ready=False)}

    monkeypatch.setattr(integration, "ABILITY_WAIT_SECONDS", 0.05, raising=False)

    with caplog.at_level(logging.WARNING, logger="custom_components.airtouch2plus"):
        result, device_names = _setup_recording_device_names(monkeypatch, NoAbilityClient)

    assert result is True
    assert device_names == ["at2plus_ac_0"]  # loads with the fallback name
    assert [r for r in caplog.records
            if r.name == "custom_components.airtouch2plus" and r.levelno == logging.WARNING]
