# AirTouch 2+ integration (aramshaw fork)

Home Assistant custom integration for the Polyaire AirTouch 2+ ducted aircon controller. Domain `airtouch2plus`. Runs on Adam's HA and is installed through HA's Marketplace from this repo's GitHub releases.

## How work happens here

Changes go through an issue and `/issue-coordinator` (Adam's Agentic Coding Process). A session that isn't the coordinator or one of its agents files an issue for a code change; it doesn't edit application code. Planning and triage: `/pm-coordinator`.

## Conventions

- **Trunk is `master`.** Short-lived branches off it, merged by PR, then deleted. Releases are cut from `master`.
- **The bundled library is the master copy.** `custom_components/airtouch2plus/airtouch2` is the library (forked from `nathanvdh/airtouch2-python`); its tests live in `tests/library`. The library fork on GitHub is only for PRs to Nathan.
- **Tests run without Home Assistant.** HA isn't installed locally or in CI. Entity tests import HA through the stand-ins in `tests/ha_stubs.py`; a new HA import (platform, enum, helper) needs a stub there first.
- **Entity unique IDs never change.** Adam's automations, template helpers and dashboard use the entity IDs HA derives from them (`at2plus_ac_<n>`, `at2plus_group_<n>`, `at2plus_group_<n>_damper`, `at2plus_ac_<n>_favourite`, `at2plus_console_<n>_temperature`, `at2plus_ac_<n>_tcp_connection[_uptime]`). A change that needs a new one also migrates the registry entry.
- **No blocking I/O in the event loop.** All controller traffic goes through the library's asyncio client.
- **Protocol changes** are tested at the byte level against captured frames; the decoded protocol notes are in the library fork's `docs/airtouch2plus-protocol.md`.
- Python 3.12 and 3.13 (CI matrix). Run tests with `python -m pytest tests`.
- Australian English in user-facing text and docs.

## Releasing (Adam, never an agent)

1. Bump `version` in `custom_components/airtouch2plus/manifest.json`.
2. Move the `## [Unreleased]` block of `CHANGELOG.md` under the new version.
3. GitHub release `vX.Y.Z` from `master`, notes cut from that block.
4. Install through HA's Marketplace, restart HA, check the log and the changed behaviour.

## Coordinator config

```coordinator
repo: aramshaw/homeassistant-airtouch2plus
trunk: master
stack: python
gate: python -m pytest tests
mergeMode: always
testFile: python -m pytest {file} -v
revertPath: custom_components/airtouch2plus/
manual: After Adam releases and installs through the Marketplace and restarts HA, the changed behaviour works on the real controller, all AirTouch entities are available and the HA log has no airtouch2plus errors
humanGatePaths: custom_components/airtouch2plus/zone_migration.py, custom_components/airtouch2plus/config_flow.py, custom_components/airtouch2plus/manifest.json, .github/**
changelog: CHANGELOG.md
artefactPaths: tmp/
deploy: Adam releases from master and installs through HA's Marketplace (see Releasing above); agents never release, never touch Home Assistant
```
