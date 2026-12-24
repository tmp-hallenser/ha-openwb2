# ha-openwb2

Unofficial Home Assistant custom integration for openWB 2.x wallboxes over
native MQTT. Domain `openwb2`, MIT licence. `SPEC.md` holds all decisions and
wins over this file; if it is wrong or unclear, say so and propose a change
instead of silently deviating. Milestones are in SPEC section 11: do one at a
time.

This file is for every AI assistant and every contributor. `CLAUDE.md` only refers to
it: change the rules here, never there.

Code, comments and docs are in English. Texts for users are in English and
German.

## Read this first

Read what fits the task **before** you change anything:

| Task | Read |
|---|---|
| Any | This file, and the sections of `SPEC.md` about what you change |
| Work on the integration | `.claude/skills/ha-integration-knowledge/SKILL.md` |
| Review | `.claude/skills/ha-review/SKILL.md` |
| Mark a rule in `quality_scale.yaml` as done | `.claude/skills/ha-quality-scale-verify/SKILL.md` |
| Tests with a real openWB | `docs/live-tests.md`, and `docs/live-write-test.md` before writing |
| The simulated openWB | `dev/README.md` |
| A new version of openWB | [When openWB releases a new version](#when-openwb-releases-a-new-version) |
| Releases and GitHub settings | `docs/maintainer.md` |

If they disagree, `SPEC.md` wins, then this file, then the others. The skills are plain
text that any assistant can read, adapted from Home Assistant (see `.claude/UPSTREAM.md`).

## Before every commit

**Update `README.md` in the same commit if the change affects anything it describes**: what the
integration does, setup, entities, rights, limits, what has been tested, error messages or
troubleshooting. Look for sentences that are no longer true, not only for something to add. If
nothing needs to change, say so. Do the same for `docs/llm-setup.md` and `CHANGELOG.md`.
`tests/test_readme.py` checks only parts of the README, such as the entity tables.

## Before you say it is finished

1. New behaviour has a test that fails without the change.
2. `SPEC.md`, `README.md`, `docs/`, `CHANGELOG.md` and both translations fit the change.
3. **`make check` passes on the final state.** After changes to the connection, the setup
   flow or the controls, `make test-broker` passes too.
4. No private data is in the change or in the commit message.
5. Say what you did not test or could not run. Never call something tested that was not.

## Never

- **Never open the original `openwb2mqtt` integration** (GitHub, a local copy
  or a fork of it) and copy nothing from it: no code, texts, images, names or
  structure. It has no licence.
- **Copy no code from openWB core.** It is GPL-3.0. Use it only to look up facts:
  topics, types, ranges.
- **Never open, print, copy or ask for the login** in
  `~/.config/ha-openwb2/openwb.env`. Live test scripts load it themselves and
  must not log or print it. Never ask for a password in the chat.
- **Never disclose anything about the maintainer's system.** This repository is
  public. That covers addresses, host names, serial numbers, MAC addresses, RFID
  tags, device and vehicle names, e-mail addresses, keys, certificates and
  fingerprints, credentials and captured data, and also descriptions of the
  installation: which devices, ports or settings it has. It applies to code,
  comments, docs, test data, the simulated openWB and commit messages.
- **Test data is made up.** Use documentation addresses (`192.0.2.0/24`,
  `example.com`). Test certificates are generated at run time; commit no keys or
  certificates.
- Live checks print only topic patterns with IDs replaced, kinds of elements and
  entity keys, and whether values are present and plausible: no values, names,
  host, serial number or certificate details. They write no files.
  `live_entities.py --show-values` adds numbers; it is for the maintainer's own
  terminal, so never run it or ask for its output.
- **The maintainer's openWB, MQTT broker and Home Assistant are production
  systems.** `make live-read` only reads. Sending anything to the wallbox needs the
  owner's agreement for that one test; before changing settings, also a backup, and a
  restore afterwards.
- Do not push, publish or post anything unless asked to.
- **Never push to `main`**, not even a small fix or a release. Every change goes on a branch of its
  own and into `main` through a pull request, after all checks on GitHub have passed. The
  maintainer merges it. Tags are set only on commits that are on `main`.
- The integration is called "openWB2"; the device of openWB itself "openWB".
  "openWB" is someone else's product name: write "unofficial" in public texts
  and do not use openWB's logo.

## Rules for the code

- Only `aiomqtt_connection.py` imports the MQTT library. Everything else uses the
  small interface in `connection.py`: connect, disconnect, subscribe, publish,
  connection state (SPEC D1). Topics are written relative to the prefix.
- Subscribe only to topics named in the specification, never to `openWB/#`.
  Check a new topic against the list of topics openWB forwards to the outside
  (SPEC section 12).
- Publish with QoS 1 and without retain.
- `commands.py` lists every topic that may be written, with the values that make
  sense. The base connection refuses everything else. For a new command, check
  topic, type, range and the role it needs in openWB's source, and extend the list in
  `tests/test_commands.py`.
- Of openWB's system commands, only searching for updates and installing the newest
  version are possible. Never add restarting, switching off, or another branch or
  version. The outputs of I/O devices are never written.
- Name a missing right only if the broker has refused the command for certain.
  Otherwise say what the usual reasons are.
- A control waits for openWB's answer and raises a translated error if none comes.
  Check ranges in the entity as well: openWB checks almost nothing. Never send
  while openWB is unavailable.
- Entities show only what openWB has confirmed. A missing or empty value is
  "unknown", never 0.
- Add a sensor by adding a description, its texts in both languages, an example in
  `tests/test_sensor.py`, its unique ID in `tests/unique_ids.txt` and a row in
  `README.md`, which `tests/test_readme.py` compares with the code. Existing
  lines of `unique_ids.txt` never change.
- Add a control by adding a description, its texts and icon, an example in
  `tests/test_controls.py`, its unique ID and a row in `README.md`.
- The charge template is written only by its manager, as one complete document
  (SPEC section 8). Unknown fields are passed through. Changes that are not
  confirmed yet belong to one vehicle and one template and never move to another.
- Change the sign of PV power; never use the absolute value.
- Unique IDs and entity keys are English and never change.
- Diagnostics remove host, credentials, serial number, MAC address, RFID tags
  and vehicle names. They let in only what is known to be safe instead of
  searching for what is private.

### Where things are

| Module | Content |
|---|---|
| `connection.py`, `aiomqtt_connection.py`, `certificate.py` | Interface, its implementation, certificates |
| `probe.py` | What an openWB sends; used by the setup flow and at every start |
| `elements.py` | Reads chargepoints, counters and so on from topics |
| `config_flow.py`, `options_flow.py` | The dialogs |
| `discovery.py` | Looks at an address that DHCP has shown, and decides whether an entry may move there. Sends no login |
| `selection.py` | Which elements the user has added or declined. Use it only for devices and entities; everything else considers all elements |
| `offers.py` | Shows new elements under "Discovered". Ignored ones are entries of our domain too, with the source `ignore` |
| `hub.py` | One openWB: availability, devices, new and removed elements |
| `entity.py` | Base of all entities. A platform passes its descriptions to `async_add_described_entities` and is added to `PLATFORMS` in `const.py` |
| `sensor.py`, `binary_sensor.py` | Descriptions of the read-only entities |
| `commands.py` | Everything that may be written |
| `charge_template.py` | Knows and changes the charge templates; combines quick changes |
| `control.py` | Base of all controls: sends, waits for the answer, reports failures |
| `lock.py`, `select.py`, `number.py`, `switch.py`, `button.py`, `datetime.py` | Descriptions of the controls and their checks |
| `updates.py`, `update.py`, `versions.py` | Searches for updates of openWB and installs them; the update entity; comparing versions |
| `io_actions.py`, `limit.py` | Whether a signal at an I/O device limits consumption, and the base of its entities |
| `errors.py` | Why a change failed |
| `values.py` | Turns payloads into values; anything unusable is unknown |
| `diagnostics.py` | What a user can download and post in public |
| `issues.py`, `repairs.py` | Repair notices and their dialog |

`scripts/draw_icon.py` draws the icon in `custom_components/openwb2/brand/`.

## When openWB releases a new version

Find out what has changed in its MQTT interface **before** you change code or raise
`TESTED_VERSION` in `const.py`. Compare with the version named at the top of SPEC section 12.

1. **Changelog:** the [release on GitHub](https://github.com/openWB/core/releases) links to it
   in openWB's wiki. Read the entries of every version in between, not only of the newest one.
2. **Documentation:** the page *API* of that version in the wiki, for example
   [2.4.x](https://wiki.openwb.de/doku.php?id=openwb:vc:2.4.x:api). It does not list all
   topics, so it is not enough on its own.
3. **Source:** compare the tags, `https://github.com/openWB/core/compare/<old>...<new>`. The
   changelog often does not mention changed topics. Always look at the changes of these files:

   | File in openWB core | Tells |
   |---|---|
   | `data/config/mosquitto/local/openwb_local.conf` | Which topics are forwarded to the outside, and which can be set from there |
   | `data/config/mosquitto/public/role-templates.json`, `default-dynamic-security.json` | Roles and what they may read and write |
   | `packages/helpermodules/update_config.py` | All valid topics, and how old settings are converted: renamed topics, changed units and structures |
   | `packages/helpermodules/setdata.py` | Which values openWB accepts |
   | `packages/helpermodules/command.py` | Commands |
   | `packages/control/` | Meaning, unit and sign of the values, and the content of the charge template |

4. **Commits:** if a difference is unclear, or the comparison is too long for GitHub to show in
   full, read the commits that changed the file, and their pull requests.

Look for topics that are new, renamed, removed or no longer forwarded, and for changed types,
units, ranges, signs, choices, roles and fields of the charge template. Then:

- Report every difference that concerns the integration, with its source, and what you could not
  find out. Propose new entities; do not add them unasked.
- Run `make topics`. It finds only topics that are no longer forwarded, not new topics or changed
  values, and it reads openWB's `master` branch, which can be ahead of the release.
- Adapt the integration, SPEC (sections 4, 7, 8 and 12), the simulated openWB and its roles in
  `dev/`, the tests and the README.
- Raise `TESTED_VERSION` only after `make live-read` has passed on a real openWB with the new
  version, which the maintainer has to ask for. Until then, users see that it is untested.

Only look up facts there: copy no code or texts (see [Never](#never)).

## Quality

The target for 2.4.0 is Silver plus the Gold rules in SPEC section 9. Keep
`custom_components/openwb2/quality_scale.yaml` honest: `done` only after
checking the rule. hassfest does **not** check this file for custom
integrations.

- More than 95 % coverage in every module, 100 % for `config_flow.py` and `options_flow.py`.
- Every text exists in `translations/en.json` and `translations/de.json`.
- mypy strict, for the tests too.
- Never weaken a check, lower a limit or skip a hook to get something through.
  A `# noqa` or `# type: ignore` needs a rule code and a reason.

### Deliberate exceptions from Home Assistant's core rules

| Core rule | Here |
|---|---|
| Protocol logic lives in a separate PyPI library | It lives in the integration, behind the connection interface. There is one user of it, and it changes together with the entities |
| `strings.json` is the source of the texts | `translations/en.json` and `de.json` are edited directly; custom integrations have no translation build |
| Documentation on home-assistant.io | `README.md` and `docs/` |
| Icons in `home-assistant/brands` | `custom_components/openwb2/brand/` |
| Quality scale graded by the core team | Self-assessed |

## Running the checks

`make` lists all checks. Python 3.14 in `.venv` is created by `make setup`, and
`make check` runs the same style, type and test checks as GitHub Actions. The tests run
in 4 processes at the same time (`make test JOBS=2` for less memory), so they must not
depend on each other, and their names must not contain anything that changes, such as the time.
If a test only repeats the same check for many values, use one test with `subtests` and a
text as the name, instead of `parametrize`: it starts Home Assistant only once.

`.venv/bin/pre-commit install` runs ruff, mypy and the translation test before
every commit; `.venv/bin/pre-commit run --all-files` runs them by hand.

Tests use the fake broker in `tests/fake.py` together with the simulated openWB
in `dev/openwb.py`. After changes to the connection, the setup flow or the
controls, also run the tests with a real Mosquitto. They need Docker and the
image named in `dev/broker.py`, start their own container and remove it:

```sh
make test-broker
```

`make topics` compares our topics with openWB's public list of
forwarded topics. It needs the internet but no openWB, and runs every week in
GitHub Actions. Copy nothing from that list into this repository.

Everything that contacts a real openWB begins with `live-` and is described in
`docs/live-tests.md`. No other target, test or workflow may depend on it.

- `make live-read` only reads. Run it only when the maintainer asks for it.
- `make live-search` sends one command and `make live-write` **changes settings of a
  real openWB**. Never run them, unless the maintainer asks for that one run and the
  owner has agreed. Never add `AGREE=yes` on your own.

The tests of these scripts use only the simulated openWB. The sandbox is described in
`dev/README.md`.

hassfest needs Docker on a computer with x86-64, and is also run in GitHub Actions:

```sh
make hassfest
```

The Marketplace validation needs the public repository on GitHub and runs only there.
The merge rule on `main` is described in `docs/maintainer.md`.
