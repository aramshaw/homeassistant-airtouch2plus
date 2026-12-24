"""Issue #22: options screen for room control (zone sensors, targets, tuning).

All zone names and sensor entity IDs here are made up.

AC1 "Configure opens the zones step listing every zone by name, then tuning; saving stores options"
    -> unit (options flow driven through the HA stand-ins)
AC2 "reopening the options shows the saved values" -> unit (flow defaults read from entry options)
AC3 "config_from_options({}) gives the module defaults" -> unit (pure function)
AC4 "a zone saved without a sensor is not in the controlled set" -> unit (pure function, and through the flow)
AC5 "saving options applies them without restarting HA" -> unit (setup registers an update listener that reloads the entry)
AC6 "the initial setup flow (host entry) is unchanged" -> unit (user step; locks in existing behaviour)
AC7 "no entity unique ID changes" -> no test (no entity code touched)
AC8 "options screen lists every zone on the real system" -> MANUAL
AC9 "gate passes" -> the gate itself

Issue #71 item 4 "the tuning page offers the damper step in 5s only" -> unit (the form's selector)
Issue #71 item 4 "a saved step of 3 reads as 5" -> unit (pure function, and through the form)

Issue #93 AC1 "a spill zone can be chosen in the tuning settings, with help text; none keeps today's
    behaviour" -> unit (the form's selector lists every zone and none; saving, reopening, reading the
    options; help text through test_every_tuning_field_has_help_text)
"""
import asyncio
import json
import os
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import custom_components.airtouch2plus as integration
from custom_components.airtouch2plus import config_flow
from custom_components.airtouch2plus.const import (
    CONF_MANUAL_HOLD,
    CONF_SENSOR,
    CONF_TARGET,
    CONF_ZONES,
    DOMAIN,
)
from custom_components.airtouch2plus.room_control import (
    Config,
    Settings,
    ZoneSettings,
    config_from_options,
)

# The spill zone's key and "no spill zone" value as stored in the entry's options (#93).
CONF_SPILL_ZONE = "spill_zone"
SPILL_NONE = "none"
TUNING_KEYS = {f.name for f in fields(Config)} | {CONF_MANUAL_HOLD, CONF_SPILL_ZONE}


def group(zone_id, name):
    return SimpleNamespace(status=SimpleNamespace(id=zone_id), name=name)


# Zone 2 has not reported a name, so it shows as the zone entities do.
GROUPS = {0: group(0, "Lounge"), 1: group(1, "Study"), 2: group(2, None)}


def options_flow(options=None, loaded=True, groups=GROUPS):
    entry = SimpleNamespace(entry_id="e1", data={"host": "192.0.2.1"}, options=options or {})
    clients = {"e1": SimpleNamespace(groups_by_id=groups)} if loaded else {}
    hass = SimpleNamespace(
        data={DOMAIN: clients},
        config_entries=SimpleNamespace(
            async_get_known_entry=lambda entry_id: entry if entry_id == "e1" else None
        ),
    )
    flow = config_flow.ConfigFlow.async_get_options_flow(entry)
    flow.hass = hass
    flow.handler = "e1"
    return flow


def run(coro):
    return asyncio.run(coro)


def form_fields(result):
    return {str(marker): marker for marker in result["data_schema"].schema}


def shown(marker):
    """The value a form field opens with: its suggested value, else its default."""
    suggested = (marker.description or {}).get("suggested_value")
    if suggested is not None:
        return suggested
    return None if marker.default is config_flow.vol.UNDEFINED else marker.default()


def tuning_input(**changes):
    values = {f.name: getattr(Config(), f.name) for f in fields(Config)}
    values[CONF_MANUAL_HOLD] = 60
    values.update(changes)
    return values


def save(flow, zones_input, tuning):
    run(flow.async_step_init())
    run(flow.async_step_zones(zones_input))
    return run(flow.async_step_tuning(tuning))


# AC1


def test_configure_opens_the_zones_step_listing_every_zone_by_name():
    result = run(options_flow().async_step_init())

    assert result["type"] == "form"
    assert result["step_id"] == "zones"
    assert set(form_fields(result)) == {
        "Lounge sensor", "Lounge target",
        "Study sensor", "Study target",
        "Group 2 sensor", "Group 2 target",
    }


def test_two_zones_with_the_same_name_keep_separate_settings():
    flow = options_flow(groups={3: group(3, "Bedroom"), 4: group(4, "Bedroom")})
    form = run(flow.async_step_init())
    assert len(form_fields(form)) == 4  # neither zone's fields overwrite the other's

    run(flow.async_step_zones({"Bedroom (3) target": 20.0, "Bedroom (4) target": 24.0}))
    options = run(flow.async_step_tuning(tuning_input()))["data"]

    assert config_from_options(options).zones == {3: ZoneSettings(None, 20.0), 4: ZoneSettings(None, 24.0)}


def test_a_zone_renamed_while_the_form_is_open_still_saves_under_its_id():
    # #36: AC1 "renamed between show and submit still saves" -> unit (flow through the stubs)
    groups = {0: group(0, "Lounge"), 1: group(1, None)}
    flow = options_flow(groups=groups)
    run(flow.async_step_init())
    groups[1].name = "Study"  # the controller reports the name after the form was shown

    run(flow.async_step_zones({"Lounge target": 21.0, "Group 1 target": 23.0}))
    options = run(flow.async_step_tuning(tuning_input()))["data"]

    assert config_from_options(options).zones == {0: ZoneSettings(None, 21.0), 1: ZoneSettings(None, 23.0)}


def test_a_zone_added_while_the_form_is_open_does_not_break_the_save():
    # #36: AC2 "added between show and submit doesn't break the save" -> unit (flow through the stubs)
    groups = {0: group(0, "Lounge")}
    flow = options_flow(groups=groups)
    run(flow.async_step_init())
    groups[1] = group(1, "Study")

    run(flow.async_step_zones({"Lounge target": 21.0}))
    options = run(flow.async_step_tuning(tuning_input()))["data"]

    assert sorted(options[CONF_ZONES]) == ["0"]  # AC3: still keyed by zone id


def test_every_tuning_setting_has_a_label():
    component = Path(config_flow.__file__).parent
    for name in ("strings.json", os.path.join("translations", "en.json")):
        labels = json.loads((component / name).read_text(encoding="utf-8"))
        assert set(labels["options"]["step"]["tuning"]["data"]) == TUNING_KEYS, name


# #84: AC3 "every tuning field shows help text, and the tuning step links to the guide"
#      -> unit (the field keys come from the form's own TUNING_RANGES, so a new setting
#         can't ship without help; checked in strings.json and en.json alike)


def tuning_strings():
    component = Path(config_flow.__file__).parent
    for name in ("strings.json", os.path.join("translations", "en.json")):
        yield name, json.loads((component / name).read_text(encoding="utf-8"))["options"]["step"]["tuning"]


def test_every_tuning_field_has_help_text():
    for name, tuning in tuning_strings():
        help_text = tuning.get("data_description", {})
        assert set(help_text) == set(config_flow.TUNING_RANGES) | {CONF_SPILL_ZONE}, name
        assert all(text.strip() for text in help_text.values()), name


def test_strings_and_translation_give_the_same_help_text():
    (_, strings), (_, english) = tuning_strings()
    assert strings["data_description"] == english["data_description"]
    assert strings["description"] == english["description"]


def test_tuning_step_links_to_the_room_control_guide():
    for name, tuning in tuning_strings():
        assert "docs/room-control.md" in tuning["description"], name


def test_zone_fields_pick_a_temperature_sensor_and_a_target():
    schema = run(options_flow().async_step_init())["data_schema"].schema
    markers = {str(marker): marker for marker in schema}

    sensor = markers["Lounge sensor"]
    assert type(sensor).__name__ == "Optional"  # a zone may have no sensor
    assert schema[sensor].config["domain"] == "sensor"
    assert schema[sensor].config["device_class"] == "temperature"

    target = schema[markers["Lounge target"]].config
    assert (target["min"], target["max"], target["step"]) == (16, 30, 0.5)


def test_zones_step_leads_to_the_tuning_step_with_every_setting():
    flow = options_flow()
    run(flow.async_step_init())
    result = run(flow.async_step_zones({"Lounge target": 22.0, "Study target": 22.0, "Group 2 target": 22.0}))

    assert result["type"] == "form"
    assert result["step_id"] == "tuning"
    assert set(form_fields(result)) == TUNING_KEYS


def test_saving_stores_the_values_in_the_entry_options_keyed_by_zone_id():
    result = save(
        options_flow(),
        {
            "Lounge sensor": "sensor.made_up_lounge_temperature",
            "Lounge target": 21.5,
            "Study target": 23.0,
            "Group 2 sensor": "sensor.made_up_zone_two_temperature",
            "Group 2 target": 20.0,
        },
        tuning_input(kp_cool=12.0, step=10, manual_hold=30),
    )

    assert result["type"] == "create_entry"
    options = result["data"]
    assert sorted(options[CONF_ZONES]) == ["0", "1", "2"]
    settings = config_from_options(options)
    assert settings.zones == {
        0: ZoneSettings("sensor.made_up_lounge_temperature", 21.5),
        1: ZoneSettings(None, 23.0),
        2: ZoneSettings("sensor.made_up_zone_two_temperature", 20.0),
    }
    assert settings.config == replace(Config(), kp_cool=12.0, step=10)
    assert settings.manual_hold == 30 * 60


def test_options_screen_stops_when_the_integration_is_not_loaded():
    result = run(options_flow(loaded=False).async_step_init())

    assert result["type"] == "abort"


# AC2


SAVED = {
    CONF_ZONES: {
        "0": {CONF_SENSOR: "sensor.made_up_lounge_temperature", CONF_TARGET: 21.5},
        "1": {CONF_TARGET: 23.0},
    },
    "kp_cool": 12.0,
    "zone_min": 40,
    CONF_MANUAL_HOLD: 30,
}


def test_reopening_shows_the_saved_zone_values():
    schema = form_fields(run(options_flow(SAVED).async_step_init()))

    assert shown(schema["Lounge sensor"]) == "sensor.made_up_lounge_temperature"
    assert shown(schema["Lounge target"]) == 21.5
    assert shown(schema["Study sensor"]) is None
    assert shown(schema["Study target"]) == 23.0
    assert shown(schema["Group 2 target"]) == ZoneSettings().target  # never saved


def test_a_saved_sensor_is_suggested_not_defaulted_so_it_can_be_cleared():
    # A default would be filled back in when the field is left empty on save.
    schema = form_fields(run(options_flow(SAVED).async_step_init()))

    for label in ("Lounge sensor", "Study sensor", "Group 2 sensor"):
        assert schema[label].default is config_flow.vol.UNDEFINED, label
    assert schema["Lounge sensor"].description["suggested_value"] == "sensor.made_up_lounge_temperature"


def test_reopening_shows_the_saved_tuning_values():
    flow = options_flow(SAVED)
    run(flow.async_step_init())
    schema = form_fields(run(flow.async_step_zones({"Lounge target": 21.5, "Study target": 23.0, "Group 2 target": 22.0})))

    assert shown(schema["kp_cool"]) == 12.0
    assert shown(schema["zone_min"]) == 40
    assert shown(schema[CONF_MANUAL_HOLD]) == 30
    assert shown(schema["ki_heat"]) == Config().ki_heat  # never saved


# AC3


def test_empty_options_give_the_module_defaults():
    settings = config_from_options({})

    assert settings == Settings()


def test_partial_options_fill_the_rest_from_the_defaults():
    settings = config_from_options({"kp_cool": 12.5, "step": 10.0, CONF_MANUAL_HOLD: 15})

    assert settings.config == replace(Config(), kp_cool=12.5, step=10)
    assert type(settings.config.step) is int  # the form returns floats
    assert settings.manual_hold == 15 * 60


# Issue #68: AC4 "a stored stale_after of 900 is the new default, other values kept" -> unit
#            AC5 "the options screen accepts up to 86400 s" -> unit (TUNING_RANGES)


def test_a_stored_old_default_stale_after_becomes_the_new_default():
    settings = config_from_options({"stale_after": 900.0})

    assert settings.config.stale_after == Config().stale_after


def test_a_stored_int_old_default_stale_after_becomes_the_new_default():
    settings = config_from_options({"stale_after": 900})

    assert settings.config.stale_after == Config().stale_after


def test_any_other_stored_stale_after_is_kept():
    assert config_from_options({"stale_after": 1800.0}).config.stale_after == 1800.0
    assert config_from_options({"stale_after": 21600.0}).config.stale_after == 21600.0


def test_the_options_screen_accepts_stale_after_up_to_a_day():
    assert config_flow.TUNING_RANGES["stale_after"][1] == 86400


# Issue #71 item 4: the damper step is a multiple of 5, as the controller's is


def tuning_form(options=None):
    flow = options_flow(options)
    run(flow.async_step_init())
    return run(flow.async_step_zones({"Lounge target": 22.0, "Study target": 22.0, "Group 2 target": 22.0}))


def test_the_tuning_page_offers_the_damper_step_in_5s_from_5_to_25():
    form = tuning_form()
    step = form["data_schema"].schema[form_fields(form)["step"]].config

    assert (step["min"], step["max"], step["step"]) == (5, 25, 5)


@pytest.mark.parametrize("saved, step", [
    (3, 5), (3.0, 5), (1, 5), (7, 5), (8, 10), (12, 10), (13, 15), (22, 20), (23, 25), (25, 25), (10.0, 10),
])
def test_a_saved_damper_step_reads_as_the_nearest_multiple_of_5(saved, step):
    config = config_from_options({"step": saved}).config

    assert config.step == step
    assert type(config.step) is int


def test_reopening_with_a_saved_step_of_3_shows_5():
    """The form opens on a value it accepts, so saving it unchanged works."""
    assert shown(form_fields(tuning_form({"step": 3}))["step"]) == 5


# Issue #93: the spill zone


def spill_field(options=None):
    form = tuning_form(options)
    marker = form_fields(form)[CONF_SPILL_ZONE]
    return marker, form["data_schema"].schema[marker]


def test_the_tuning_page_offers_every_zone_or_none_as_the_spill_zone():
    marker, selector = spill_field()
    options = selector.config["options"]

    assert [option["value"] for option in options] == [SPILL_NONE, "0", "1", "2"]
    assert [option["label"] for option in options[1:]] == ["Lounge", "Study", "Group 2"]
    assert shown(marker) == SPILL_NONE  # never saved: no spill zone


def test_no_spill_zone_is_labelled_from_the_translation_strings():
    """Zone names come from the controller; the one fixed option's label is
    in strings.json and en.json, under the selector's translation key."""
    _, selector = spill_field()
    key = selector.config["translation_key"]
    component = Path(config_flow.__file__).parent
    for name in ("strings.json", os.path.join("translations", "en.json")):
        strings = json.loads((component / name).read_text(encoding="utf-8"))
        assert strings["selector"][key]["options"] == {SPILL_NONE: "No spill zone"}, name


def test_reopening_shows_the_saved_spill_zone():
    marker, _ = spill_field({CONF_SPILL_ZONE: "1"})

    assert shown(marker) == "1"


def test_a_saved_spill_zone_the_controller_no_longer_reports_shows_none():
    marker, _ = spill_field({CONF_SPILL_ZONE: "7"})

    assert shown(marker) == SPILL_NONE


@pytest.mark.parametrize("chosen, spill_zone", [("1", 1), (SPILL_NONE, None)])
def test_saving_stores_the_spill_zone(chosen, spill_zone):
    result = save(options_flow(), {"Lounge target": 22.0, "Study target": 22.0, "Group 2 target": 22.0},
                  tuning_input(**{CONF_SPILL_ZONE: chosen}))

    assert config_from_options(result["data"]).spill_zone == spill_zone


def test_no_saved_spill_zone_means_none():
    assert config_from_options({}).spill_zone is None


# Issue #25: more responsive supervisor defaults; a saved value is kept as it is


def test_the_supervisor_defaults():
    config = Config()

    assert (config.short_threshold, config.setpoint_step, config.max_offset) == (0.5, 1, 3)


def test_saved_supervisor_values_are_kept_even_at_the_old_defaults():
    """Locks in existing behaviour: unlike stale_after (#68), no stored value
    is read as the new default."""
    assert config_from_options({"short_threshold": 1.0}).config.short_threshold == 1.0


# Issue #110: the wait before a set-point move is fixed, and so are the rules
# that had their own wait


def test_the_tuning_page_no_longer_has_the_old_waits():
    assert not {"short_time", "satisfied_time"} & set(config_flow.TUNING_RANGES)


def test_the_options_screen_accepts_the_new_supervisor_defaults():
    for key, value in (("short_threshold", 0.5), ("kp_cool", 15.0), ("ki_cool", 0.05)):
        low, high, _ = config_flow.TUNING_RANGES[key]
        assert low <= value <= high


def test_a_zone_saved_without_a_target_gets_the_default_target():
    settings = config_from_options({CONF_ZONES: {"5": {CONF_SENSOR: "sensor.made_up"}}})

    assert settings.zones == {5: ZoneSettings("sensor.made_up", ZoneSettings().target)}


# AC4


def test_a_zone_saved_without_a_sensor_is_not_controlled():
    settings = config_from_options({
        CONF_ZONES: {
            "3": {CONF_TARGET: 21.0},
            "4": {CONF_SENSOR: "sensor.made_up_bedroom_temperature", CONF_TARGET: 22.5},
        }
    })

    assert settings.zones[3] == ZoneSettings(None, 21.0)
    assert settings.controlled_zones == {4: ZoneSettings("sensor.made_up_bedroom_temperature", 22.5)}


# AC5


class FakeClient:
    def __init__(self, host):
        self.aircons_by_id = {0: SimpleNamespace(wait_until_ready=self._ready, status=None)}
        self.groups_by_id = GROUPS

    async def _ready(self):
        pass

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


def test_saving_options_reloads_the_entry(monkeypatch):
    listeners, unloads, reloads = [], [], []

    def unsubscribe():
        pass

    def add_update_listener(listener):
        listeners.append(listener)
        return unsubscribe

    async def forward(entry, platforms):
        pass

    async def reload(entry_id):
        reloads.append(entry_id)

    monkeypatch.setattr(integration, "At2PlusClient", FakeClient)
    monkeypatch.setattr(integration, "migrate_zone_devices", lambda *args: None)
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_forward_entry_setups=forward, async_reload=reload),
    )
    entry = SimpleNamespace(
        entry_id="e1", data={"host": "192.0.2.1"}, options={},
        add_update_listener=add_update_listener, async_on_unload=unloads.append,
    )

    assert run(integration.async_setup_entry(hass, entry)) is True
    assert len(listeners) == 1
    assert unloads == [unsubscribe]  # the listener goes when the entry unloads

    run(listeners[0](hass, entry))
    assert reloads == ["e1"]


# AC6 (locks in existing behaviour)


def test_initial_setup_still_asks_for_the_host_and_creates_the_entry(monkeypatch):
    async def validate(hass, data):
        return {"title": "Airtouch 2+ Control System"}

    monkeypatch.setattr(config_flow, "validate_input", validate)
    flow = config_flow.ConfigFlow()

    form = run(flow.async_step_user())
    assert form["type"] == "form"
    assert form["step_id"] == "user"
    assert set(form_fields(form)) == {"host"}

    created = run(flow.async_step_user({"host": "192.0.2.1"}))
    assert created["type"] == "create_entry"
    assert created["data"] == {"host": "192.0.2.1"}
