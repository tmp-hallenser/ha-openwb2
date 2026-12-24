# Changelog

Versions are `<openWB major>.<openWB minor>.<ours>`: 2.4.x is made for openWB
software 2.4.

## 2.4.0-alpha.3 (2026-12-24)

The new controls, and the values of batteries and consumers, the electricity price and the PV forecast were
tested only with a simulated openWB.

- New for chargepoints: costs, charging time, energy from grid, PV, battery and other chargepoints,
  and the name of the assigned vehicle. Off by default: state of charge at start, frequency,
  discharged today and the name of the charge template in use. openWB starts costs, time and
  energy by source again when the charge mode changes during a charge.
- New for openWB itself: current electricity price, PV forecast for today and tomorrow, energy into
  and out of the batteries today, and the IP address. Off by default: PV yield this month and
  this year. Price and forecast need a role of their own in openWB, see the
  [README](README.md#a-user-for-home-assistant).
- New controls, off by default: the charging power that is reserved for the battery, and a switch to
  turn that on.
- *Fehlermeldung* (error message) of every device, as a sensor of its own.
- New for consumers: whether they are active. Off by default: values of each phase and energy fed back.
- New for vehicles, off by default: odometer.
- *Geladene Reichweite* (range charged) is now on by default. If you already use openWB2, it stays
  off until you enable it in the settings of the entity.
- If you use a bridge, add the new topics from the
  [README](README.md#your-own-mqtt-broker-with-a-bridge).

## 2.4.0-alpha.2 (2026-12-24)

- Setup asks for the login whenever openWB requires one. openWB shows the names of vehicles
  even without a login, so it was skipped as soon as there was a vehicle. If you set up
  openWB2 without a login, Home Assistant asks for it after the update.

## 2.4.0-alpha.1 (2026-12-24)

The first version, for trying it out. Most controls were tested only with a simulated openWB;
see *What has been tested* in the [README](README.md#what-has-been-tested).

- The integration is called "openWB2". It is unofficial.
- Connection to openWB's own MQTT broker, encrypted and tied to the certificate
  seen during setup, or to the user's own broker with another topic prefix.
- An openWB whose host name begins with "openwb" is found by itself. If it gets another IP address,
  the entry follows, but only to a device with the stored certificate.
- Setup in the user interface, with changing the connection and the login later.
- Devices for openWB, chargepoints, counters, batteries, inverters, consumers and
  vehicles. They change their name and disappear without a restart.
- You choose which of them appear in Home Assistant, during setup and later under *Configure*.
  A device can also be deleted on its page. It does not come back by itself, and nothing changes
  in openWB.
- A new element in openWB is offered under "Discovered" instead of being added at once.
- Setup asks whether openWB should look for updates once a day.
- Sensors and binary sensors for all of them: power, energy, state of charge,
  charging status, problems and more. Energies work in the Energy dashboard.
  Values for experts and RFID tags are disabled by default.
- Controls: lock, vehicle, charge mode, currents, phases, limits and time charging
  of a chargepoint, the first target charging plan with its departure, battery
  priority, maximum grid power, and the state of charge of vehicles. A change is
  shown once openWB has confirmed it; otherwise the action fails with a reason.
- I/O devices such as openWB's Dimm- & Control-Kit: inputs, outputs, and whether a signal
  limits consumption. They are only shown.
- Updates of openWB: an entity that shows and installs the newest version, a daily search that
  can be turned off, and a button to search now. While a vehicle charges, a new update is not
  announced yet, and none can be installed.
- A change without the right to make it fails at once and names the missing role of openWB
  (needs a broker with MQTT 5, such as openWB's). A refused daily search for updates gives one
  notice.
- *Ladeprofil* (charge template) of a vehicle can be chosen. The choice is permanent.
- Option for wallboxes with 32 A. All others are limited to 16 A.
- Diagnostics to download, without names, addresses, serial numbers or RFID tags. They also tell
  which areas of openWB are allowed and which changes failed lately.
- Repair notices for a changed certificate and for an openWB version that has not
  been tested.
- For developers: a sandbox with a simulated openWB in `dev/` and two read-only
  checks of a real openWB: `scripts/live_check.py` for its topics and
  `scripts/live_entities.py` for the values of the entities. A test of the
  controls that restores every setting, `scripts/live_write_test.py`, is only for
  use with the owner's agreement; see `docs/live-write-test.md`.
- A weekly check that openWB still forwards all topics that the integration uses.
- `make` lists all tests, also those that users can run with their own openWB.
- A README for users with a short start, troubleshooting, a disclaimer and what has been tested,
  checked against the code, and a setup guide for an AI assistant in
  `docs/llm-setup.md`.
