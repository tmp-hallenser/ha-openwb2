# Write test on a real openWB

`scripts/live_write_test.py` checks whether a real openWB accepts and confirms the
commands of this integration. **It changes settings of a real charger.** Run it
only if the owner of the openWB knows what it does and has agreed, and only while
someone can look at openWB's own web page.

On a real openWB 2.x, the charge mode, the current and the departure have been tested
so far; everything else only with the simulated openWB of this repository.

## Before

1. Unplug all vehicles, and stop automations that change openWB.
2. Create a backup in openWB's own web page.
3. Store the login of an openWB user as described in [live-tests.md](live-tests.md). It needs the rights named in `SPEC.md`,
   section 4.
4. Run `make live-topics` first. It only reads.

## Run

```sh
make live-write AGREE=yes
```

For the options below, use the script itself:

```sh
.venv/bin/python scripts/live_write_test.py --i-have-the-owners-agreement --help
```

It takes about a minute. For each setting it saves the old value, changes it,
waits up to 10 seconds for the confirmation, and puts the old value back. At the
end it compares all settings with the backup.

| Setting | Change | Only if |
|---|---|---|
| Battery priority | another mode | a battery exists, no vehicle is plugged in |
| Battery minimum and maximum SoC | 1 % | the same |
| Reserved charging power of the battery | 1 W, and on or off for a moment | the same |
| Lock | locked for a moment | it is unlocked, no vehicle is plugged in |
| Charge mode | `stop` for a moment | no vehicle is plugged in |
| Current of a charge mode that is not in use | 1 A | always |
| Departure of the first plan | once, far in the future | the plan is inactive and target charging is not selected |
| Maximum grid power | 100 W less | `--include-grid-power` |

**Not tested**, because it cannot be undone exactly or has effects elsewhere:
another vehicle at the chargepoint (temporary changes of the template would be
lost), the manual state of charge, and asking a vehicle for its state of charge.
Try these by hand in Home Assistant.

## When it refuses

| Reason | Option, if the owner agrees to that too |
|---|---|
| A vehicle is charging | `--allow-charging` |
| Changes of charge templates are permanent, and others may use the template | `--allow-shared-template` |
| An earlier test did not put everything back | `--restore` |

openWB does not say which vehicles share a template. The script therefore
refuses as soon as there is more than one vehicle or chargepoint; the default
vehicle counts too.

## If something goes wrong

- After an error, Ctrl+C or a lost connection, the script puts everything back by
  itself. Wait for it; pressing Ctrl+C again changes nothing.
- It prints `NOT PUT BACK` if openWB cannot be reached any more, and says nothing if
  the computer is switched off. Then run it again with the agreement option and
  `--restore`.
- `NOT PUT BACK` also appears if another vehicle was selected during the test and
  changes of charge templates are permanent: the change is then stored in the
  template of the earlier vehicle. Select that vehicle again in openWB and use
  `--restore`.
- The old values are in `~/.local/state/ha-openwb2/backup-<time>.json`. The file
  contains private data: never attach it to an issue. Delete it when it is no
  longer needed.
- What someone else changes during the test is kept and reported as a difference.

## Result

`NOT ALLOWED` means that the openWB user lacks a right. `NOT CONFIRMED` means that openWB did
not answer; if the broker does not speak MQTT 5, that can be a missing right too. The output
contains no values, names, IDs or addresses, so it can be passed on.

| Exit code | Meaning |
|---|---|
| 0 | Everything was confirmed and is as before |
| 1 | Something was not confirmed, or a setting differs. With `--restore`: everything was put back, but another setting differs from the backup |
| 2 | Refused, nothing was changed |
| 3 | Something was not put back, use `--restore` |
