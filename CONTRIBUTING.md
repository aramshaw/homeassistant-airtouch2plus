# Contributing

Contributions are welcome. This page says how to report a problem and what a good pull request looks like.

## Reports

Open an issue with:
- the integration version
- the Home Assistant version
- the controller model
- the steps that cause the problem

Do not include IP addresses, hostnames, serial numbers or household data (when people are home, schedules, history exports). Everything on GitHub here is public. Use made-up values in logs and examples.

## Small fixes and larger changes

- Small fix: open a pull request straight away.
- Larger change or new feature: open an issue first, so we agree on the approach before you write it.

## What makes a pull request fit

- One change per pull request.
- A test that fails without the change. Tests run without Home Assistant, using the stand-ins in `tests/ha_stubs.py`. A new Home Assistant import needs a stub there first.
- A `CHANGELOG.md` entry under `## [Unreleased]`, if the change is visible to someone running the integration.
- The gate passes: `python scripts/check.py`.
- A line in the description saying what you did not run (for example, "not tried on a real controller").
- Entity unique IDs never change without a registry migration. Users' automations and dashboards depend on them.

## AI-assisted contributions

These are welcome. Say so in the pull request description.

## How a pull request lands

- It is squashed into one commit on `master`, with you credited as co-author.
- The maintainer reruns the gate and tests the change on a real controller before release.

## Licence

This fork's changes are under the [MIT licence](LICENSE). [NOTICE](NOTICE) says what it doesn't cover. By contributing, you agree your contribution is licensed under the same terms.
