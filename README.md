# openWB2

An unofficial Home Assistant integration that shows an [openWB](https://openwb.de)
wallbox with software 2.x and controls it, over openWB's own MQTT topics. It runs only in
your network, without a cloud and without openWB's simpleAPI.

> **Unofficial, and at your own risk.** This is a private project, not made, supported or
> endorsed by openWB. It changes settings of a device that switches high currents. Read the
> [disclaimer](#disclaimer) first.

> **This is an alpha version.** Most controls were tested only with a simulated openWB, not with a
> real one. After you change something, check in openWB that it is right, and please
> [report](https://github.com/tmp-hallenser/ha-openwb2/issues) what does not work. See
> [what has been tested](#what-has-been-tested).

## Getting started

1. **Install** the integration through the [Marketplace](#installation), or by hand, and restart
   Home Assistant.
2. If openWB asks for a login (*Benutzerverwaltung*), create
   [a user for Home Assistant](#a-user-for-home-assistant) there and give it the role of your
   chargepoint.
3. In Home Assistant, choose **Settings > Devices & services > Add integration > openWB2**.
4. Enter the address of your openWB, and the login if you are asked for it. Then choose the
   devices you want to see.
5. Open the device of your chargepoint and select **Add to dashboard**. *Ladeleistung* (charging
   power) shows your first value.

If something is missing, look into [Troubleshooting](#troubleshooting).

## Contents

- [What it does](#what-it-does)
- [What you need](#what-you-need)
- [Installation](#installation)
- [A user for Home Assistant](#a-user-for-home-assistant)
- [Setup](#setup)
- [Your own MQTT broker with a bridge](#your-own-mqtt-broker-with-a-bridge)
- [Entities](#entities)
- [Changing settings](#changing-settings)
- [Updates of openWB](#updates-of-openwb)
- [Energy dashboard](#energy-dashboard)
- [Examples](#examples)
- [Known limits](#known-limits)
- [What has been tested](#what-has-been-tested)
- [Troubleshooting](#troubleshooting)
- [Diagnostics and privacy](#diagnostics-and-privacy)
- [Removal](#removal)
- [Disclaimer](#disclaimer)

## What it does

- Shows power, energy, costs, state of charge and status of openWB, its chargepoints,
  counters, batteries, inverters, consumers and vehicles, each as a device. The inputs and outputs
  of I/O devices such as the Dimm- & Control-Kit are shown too.
- Controls the charge mode with its currents, phases and limits, the lock, the
  vehicle, the first target charging plan with its departure, the battery priority
  and the maximum grid power.
- Tells when there is an update of openWB, and installs it while no vehicle charges.
- Finds an openWB in your network by itself, if its host name begins with "openwb".
- Says why a change failed, for example which role the openWB user lacks.
- Shows only the devices you choose, and renames and removes them when that happens in openWB,
  without a restart. New ones are offered to you.

Typical uses: switch to PV charging when you leave the house, set the departure from
a calendar, get a message when charging stops with an error, show everything in the
Energy dashboard, or lower the grid power for a while.

An AI assistant can do most of the setup for you. If yours is connected to Home
Assistant through the community server
[ha-mcp](https://github.com/homeassistant-ai/ha-mcp), give it
[docs/llm-setup.md](docs/llm-setup.md). **Never type a password into the chat**; you
enter it in Home Assistant yourself. Home Assistant's own
[MCP server](https://www.home-assistant.io/integrations/mcp_server/) helps too, for
example to check values. Its *Device control* sees only the entities you expose to
voice assistants.

## What you need

- openWB with software **2.4.0** or newer. Older versions are refused. With a newer
  minor version (2.5 and so on) the integration works and shows a notice that nobody
  has tested it.
- Home Assistant **2026.10** or newer.
- Home Assistant must reach the openWB, or a broker that is
  [filled by a bridge](#your-own-mqtt-broker-with-a-bridge). Home Assistant's own MQTT
  integration is not needed.

It does not matter which wallbox, meter, inverter or car is connected: whatever
openWB itself supports and sends is shown. openWB 1.x is not supported.

## Installation

### Marketplace

The Marketplace is part of Home Assistant since 2026.11. It needs a connection to a
GitHub account to add something from a link.

1. **Settings > Marketplace > Add from link**.
2. Enter `https://github.com/tmp-hallenser/ha-openwb2` and choose the type
   *Integration* if you are asked.
3. Open the entry, select **Install** and restart Home Assistant if it asks for it.

### By hand

Also the way for Home Assistant 2026.10.

1. Download the source code of the
   [latest release](https://github.com/tmp-hallenser/ha-openwb2/releases) and unpack it.
2. Copy the folder `custom_components/openwb2` into the folder `custom_components` of
   your Home Assistant configuration. Create that folder if there is none.
3. Restart Home Assistant.

### Updating the integration

Read the [changelog](CHANGELOG.md) first. The Marketplace shows a new version under **Settings >
Updates**; install it there and restart Home Assistant. If you installed by hand, replace the
whole folder instead. Your settings, devices and entities stay.

The version tells which openWB it is made for: 2.4.x belongs to openWB 2.4.

## A user for Home Assistant

Without user management (*Benutzerverwaltung*) in openWB, no login is needed; skip
this section. With user management, create a separate user for Home Assistant instead
of using your own or `admin`:

1. In openWB's settings, open **System - Sicherheit** and add a user (*Benutzer
   hinzufügen*). Choose a long password that is used nowhere else.
2. Assign the group **Basisgruppe für normale Benutzer** (`user`).
3. Assign the roles (*Zugewiesene Rollen*) for what Home Assistant should show and
   change. `<Name>` and `<ID>` are those of the device in openWB:

| For | Role in openWB's interface | Internal name |
|---|---|---|
| A chargepoint, with all its controls | Daten: Ladepunkt '\<Name>' (\<ID>) lesen und bedienen | `chargepoint-<id>-access` |
| A vehicle, with its manual state of charge | Daten: Fahrzeug '\<Name>' (\<ID>) lesen und bedienen | `vehicle-<id>-access` |
| A counter | Daten: Zähler '\<Name>' (\<ID>) lesen | `counter-<id>-access` |
| An inverter | Daten: Wechselrichter '\<Name>' (\<ID>) lesen | `inverter-<id>-access` |
| A battery | Daten: Speicher '\<Name>' (\<ID>) lesen | `bat-<id>-access` |
| A consumer | Daten: Verbraucher '\<Name>' (\<ID>) lesen | `consumer-<id>-access` |
| An I/O device, for example the Dimm- & Control-Kit | Daten: Ein-/Ausgangs Gerät '\<Name>' (\<ID>) lesen | `io-device-<id>-access` |
| Whether a signal limits consumption | Daten: Ein-/Ausgangs Aktion '\<Name>' (\<ID>) lesen | `io-action-<id>-access` |
| Totals of all chargepoints | Daten: Ladepunkt Summendaten lesen | `chargepoint-sum-access` |
| Totals of all inverters | Daten: Wechselrichter Summendaten lesen | `inverter-sum-access` |
| Totals of all batteries | Daten: Speicher Summendaten lesen | `bat-sum-access` |
| Home consumption | Daten: Hausverbrauch lesen | `home-consumption-access` |
| Current electricity price | Daten: Strompreise lesen | `electricity-price-access` |

Add these only if you need them, because they allow more than this integration does:

| For | Role in openWB's interface | Internal name |
|---|---|---|
| Changing the maximum grid power | Einstellungen: Konfiguration - Lastmanagement | `load-management-configuration-access` |
| Changing battery priority, battery limits and the reserved charging power | Einstellungen: Ladeeinstellungen - Speichersteuerung | `active-bat-control-configuration-access` |
| PV forecast | Einstellungen: Konfiguration - PV-Prognose | `forecast-configuration-access` |
| Searching for updates of openWB | Einstellungen: System - Support | `support-access` |
| Searching for updates and installing them | Einstellungen: System - System | `system-configuration-access` |
| The charge template of a vehicle (*Ladeprofil*) | Einstellungen: Konfiguration - Fahrzeuge | `vehicle-configuration-access` |
| Several chargepoints that share a charge template, if changes are [permanent](#temporary-or-permanent) | Einstellungen: Einstellungen - Allgemein | `general-configuration-access` |
| The button *Ladestand abfragen* (update state of charge) | Voller Zugang lesen und schreiben | `full-access` |

**A missing role** shows in different ways:

- openWB does not tell which values it keeps back. Setup names devices that send nothing;
  other values just stay *unknown*. A device added to openWB later needs its role too.
- A change without the right fails at once, and the error names the role that is missing.
  This needs MQTT 5, which openWB speaks. With an older broker of your own, the change fails after
  10 seconds without a certain reason.
- If the daily search for updates is not allowed, there is one notice under **Settings > System >
  Repairs**. It disappears once the user has the role, or when you turn the search off.
- *System - Support*, *Lastmanagement* and some other roles for settings let the user see
  devices without their own role. These then appear with *unknown* values.

## Setup

1. **Settings > Devices & services > Add integration > openWB2**.
   If your openWB is shown under *Discovered* there, choose it and skip the next step. That
   works if its host name begins with "openwb", and it can take a while.
2. Enter the host name or IP address of the openWB.
3. If openWB asks for a login, enter the user from above.
4. If devices are listed that send nothing, the user lacks a role, or a bridge does
   not forward their topics. Correct that and check again, or go on without them; they are
   offered later, once their data arrives.
5. Choose the devices. Everything openWB has is ticked: untick what you do not want to see in
   Home Assistant. Here you also choose whether openWB looks for
   [updates](#updates-of-openwb) once a day.

The advanced options are rarely needed:

| Option | Meaning |
|---|---|
| Port | Empty for the usual one: 8883 with encryption, 1883 without |
| Encryption | *Find out automatically* tries the encrypted connection first and asks before it uses one without encryption. *Encrypted, trust the certificate of the openWB* accepts exactly the certificate seen during setup. *Encrypted, with the usual certificate checks* is for a broker of your own with a proper certificate. *No encryption* sends everything readable, also the password |
| Username, password | If openWB or your broker needs a login |
| Topic prefix | First part of all topics, `openWB` by default. Change it only if your bridge does |

**Later changes:** *Reconfigure* in the menu of the integration changes address, port,
encryption, login and prefix. If openWB refuses the login, Home Assistant asks for a
new one.

**Choosing devices:** *Configure* (the gear) shows the same list again. What you untick is
removed from Home Assistant with its entities, and stays away until you tick it again. Deleting
a device on its page does the same. If you add it again, Home Assistant restores its names and
settings. Nothing changes in openWB, and this integration still knows what you left out:
for example, openWB is not updated while a vehicle charges at a chargepoint without a device.
The device of openWB itself is always there.

**New devices:** if you add something in openWB later, for example a vehicle, Home Assistant shows
it under **Settings > Devices & services > Discovered**. *Add* creates its device at once, *Ignore*
hides it for good. You can still tick it under *Configure*.

**Option for 32 A:** the next page of *Configure* shows your chargepoints. Select those that
are built and connected for up to 32 A (22 kW with three phases). All others are limited
to 16 A in Home Assistant, because openWB does not say what a wallbox can do. The limits
set in openWB always apply as well.

**New address:** if your openWB gets another IP address, Home Assistant normally finds it again by
itself, provided that the connection is encrypted with the certificate of the openWB. In other
cases use *Reconfigure*. A fixed address in your router avoids this.

**Certificate:** openWB uses a certificate it made itself. Home Assistant remembers the one
it saw during setup and stops the connection if another one appears; no password is
sent then. A repair notice shows both fingerprints. Confirm it only if you expect the
change, for example after openWB was installed again.

## Your own MQTT broker with a bridge

Only if Home Assistant cannot reach the openWB, or if you already have a bridge. During
setup, enter the address of **your broker**, its login, and the prefix under *Advanced
options*.

Use a prefix of its own, for example `home/openWB`. Then the integration knows about the
bridge and names it when a change fails.

### In your broker

This way your broker fetches only what is needed. For Mosquitto:

```
connection openwb
address openwb.example.com:8883
# openWB's certificate is made for its host name only, so the name is not checked.
# Its certificate still has to be the one in this file.
bridge_cafile /path/to/openwb.crt
bridge_insecure true
remote_username homeassistant
remote_password REPLACE_ME

topic system/version in 1 home/openWB/ openWB/
topic system/time in 1 home/openWB/ openWB/
topic system/serial_number in 1 home/openWB/ openWB/
topic system/mac_address in 1 home/openWB/ openWB/
topic system/ip_address in 1 home/openWB/ openWB/
topic system/security/user_management_active in 1 home/openWB/ openWB/
topic system/current_branch in 1 home/openWB/ openWB/
topic system/current_commit in 1 home/openWB/ openWB/
topic system/security/access/+ in 1 home/openWB/ openWB/
topic system/current_branch_commit in 1 home/openWB/ openWB/
topic system/available_branches in 1 home/openWB/ openWB/
topic system/update_in_progress in 1 home/openWB/ openWB/
topic system/boot_done in 1 home/openWB/ openWB/
topic system/device/+/component/+/config in 1 home/openWB/ openWB/
topic general/temporary_charge_templates_active in 1 home/openWB/ openWB/
topic general/chargemode_config/bat/+ in 1 home/openWB/ openWB/
topic optional/ep/configured in 1 home/openWB/ openWB/
topic optional/ep/get/prices in 1 home/openWB/ openWB/
topic optional/forecast/configured in 1 home/openWB/ openWB/
topic optional/forecast/get/+ in 1 home/openWB/ openWB/
topic counter/get/hierarchy in 1 home/openWB/ openWB/
topic counter/set/home_consumption in 1 home/openWB/ openWB/
topic counter/set/daily_yield_home_consumption in 1 home/openWB/ openWB/
topic counter/+/get/+ in 1 home/openWB/ openWB/
topic counter/+/config/max_total_power in 1 home/openWB/ openWB/
topic chargepoint/get/+ in 1 home/openWB/ openWB/
topic chargepoint/+/config in 1 home/openWB/ openWB/
topic chargepoint/+/get/+ in 1 home/openWB/ openWB/
topic chargepoint/+/get/connected_vehicle/+ in 1 home/openWB/ openWB/
topic chargepoint/+/set/+ in 1 home/openWB/ openWB/
topic pv/config/configured in 1 home/openWB/ openWB/
topic pv/get/+ in 1 home/openWB/ openWB/
topic pv/+/get/+ in 1 home/openWB/ openWB/
topic bat/config/configured in 1 home/openWB/ openWB/
topic bat/get/+ in 1 home/openWB/ openWB/
topic bat/+/get/+ in 1 home/openWB/ openWB/
topic consumer/+/module in 1 home/openWB/ openWB/
topic consumer/+/get/+ in 1 home/openWB/ openWB/
topic system/io/+/config in 1 home/openWB/ openWB/
topic io/states/+/get/+ in 1 home/openWB/ openWB/
topic io/action/+/config in 1 home/openWB/ openWB/
topic io/action/+/timestamp in 1 home/openWB/ openWB/
topic vehicle/+/name in 1 home/openWB/ openWB/
topic vehicle/template/charge_template/+ in 1 home/openWB/ openWB/
topic vehicle/+/charge_template in 1 home/openWB/ openWB/
topic vehicle/+/get/+ in 1 home/openWB/ openWB/
topic vehicle/+/soc_module/config in 1 home/openWB/ openWB/
topic vehicle/+/soc_module/calculated_soc_state in 1 home/openWB/ openWB/

# For changes from Home Assistant:
topic set/# out 1 home/openWB/ openWB/
```

- The openWB user in this bridge needs the [rights above](#a-user-for-home-assistant), and
  the user of Home Assistant on your own broker must be allowed to read and write there.
- If the openWB user of the bridge lacks a role, nobody tells Home Assistant: the change just
  fails after 10 seconds.
- Leave out `set/#` if Home Assistant should only show values.
- `vehicle/+/soc_module/config` can contain the login of your car's online service. It is
  only needed for *Manueller Ladestand* (manual state of charge); leave it out otherwise.
- `chargepoint/+/set/+` and `chargepoint/+/get/+` contain RFID tags.
- To get the certificate on Linux:
  `openssl s_client -connect openwb.example.com:8883 </dev/null | openssl x509 > openwb.crt`

### In openWB

openWB can also send to your broker by itself: **System - MQTT-Brücken**.

- *Präfix*: for example `home/`, with a slash at the end. The prefix in Home Assistant is
  then `home/openWB`.
- *Alle Statusdaten*: An. *Fernkonfiguration ermöglichen*: An, if Home Assistant may change
  something; this forwards `openWB/set/#`.
- openWB 2.4.0 does not send consumers (*Verbraucher*) over such a bridge. Setup names
  them; go on without them. I/O devices appear, but their values are missing.
- This sends far more than needed, among other things settings that contain passwords.
  Use it only with an encrypted connection to a broker that nobody else can read.

## Entities

- Home Assistant shows the names in its own language, German or English.
- "On" says whether an entity is on by default. Those with "no" can be enabled in the
  settings of the entity.
- **Entity IDs depend on the language** Home Assistant had during setup, and on the
  names in openWB. *Ladeleistung* can be `sensor.garage_ladeleistung` or
  `sensor.garage_charging_power`. Always look them up in Home Assistant.

### How values are updated

openWB sends its values by itself, usually every few seconds; the integration never asks for
them. A value that openWB does not send is *unknown*, never 0. All entities become *unavailable*
when the connection is lost or openWB has been silent for 60 seconds.

### openWB

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Speicher-Vorrang | Battery priority | select | yes | Who gets surplus first: vehicles, battery, or battery up to the minimum |
| Minimaler Ladestand Speicher | Battery minimum state of charge | number | no | 0 to 100 % |
| Maximaler Ladestand Speicher | Battery maximum state of charge | number | no | 0 to 100 % |
| Reservierte Ladeleistung Speicher | Battery reserved charging power | number | no | 0 to 100000 W. See [below](#reserved-charging-power-of-the-battery) when it has an effect |
| Ladeleistung für Speicher reservieren | Reserve charging power for the battery | switch | no | Turns the reserved charging power on |
| Software | Software | update | yes | [Updates of openWB](#updates-of-openwb) |
| Automatisch nach Updates suchen | Search for updates automatically | switch | yes | Once a day |
| Jetzt nach Updates suchen | Check for updates now | button | yes |  |
| Hausverbrauch | Home consumption | sensor | yes |  |
| Hausverbrauch heute | Home consumption today | sensor | yes |  |
| Ladeleistung gesamt | Total charging power | sensor | yes |  |
| Geladen gesamt | Charged total | sensor | yes |  |
| PV-Leistung | PV power | sensor | yes | Positive while producing. Only if there is PV |
| PV-Ertrag heute | PV yield today | sensor | yes | Only if there is PV |
| PV-Ertrag diesen Monat | PV yield this month | sensor | no | Only if there is PV |
| PV-Ertrag dieses Jahr | PV yield this year | sensor | no | Only if there is PV |
| PV-Ertrag gesamt | PV yield total | sensor | yes | Only if there is PV |
| Speicherleistung | Battery power | sensor | yes | Positive while charging. Only if there is a battery |
| Ladestand Speicher | Battery state of charge | sensor | yes | Only if there is a battery |
| PV-Prognose heute | PV forecast today | sensor | yes | Only if a forecast is set up in openWB. Needs a [role](#a-user-for-home-assistant) of its own |
| PV-Prognose morgen | PV forecast tomorrow | sensor | yes | Only if a forecast is set up in openWB |
| Speicher geladen heute | Battery charged today | sensor | yes | Only if there is a battery |
| Speicher entladen heute | Battery discharged today | sensor | yes | Only if there is a battery |
| Aktueller Strompreis | Current electricity price | sensor | yes | EUR/kWh. Only if a flexible tariff or grid fee is set up in openWB. [More](#current-electricity-price) |
| IP-Adresse | IP address | sensor | yes | Of the openWB, as it reports it itself |

### Chargepoint (Ladepunkt)

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Ladesperre | Charging lock | lock | yes | Locked: the chargepoint does not charge |
| Lademodus | Charge mode | select | yes | Sofort, PV, Eco, Ziel, Stop |
| Sofortladen Phasen | Instant charging phases | select | yes |  |
| PV-Laden Phasen | PV charging phases | select | yes |  |
| PV-Laden Phasen unter Mindest-Ladestand | PV charging phases below minimum state of charge | select | yes |  |
| Eco-Laden Phasen | Eco charging phases | select | yes |  |
| Sofortladen Limit | Instant charging limit | select | yes | None, state of charge or energy |
| PV-Laden Limit | PV charging limit | select | yes | None, state of charge or energy |
| Eco-Laden Limit | Eco charging limit | select | yes | None, state of charge or energy |
| Zielladen Ziel | Target charging goal | select | yes | State of charge or energy |
| Zielladen Phasen | Target charging phases | select | yes |  |
| Zielladen Phasen mit Überschuss | Target charging phases with surplus | select | yes |  |
| Fahrzeug | Vehicle | select | yes | The vehicle openWB assumes at this chargepoint |
| Sofortladen Strom | Instant charging current | number | yes | 6 to 16 A, or to 32 A with the option |
| PV-Laden Mindeststrom | PV charging minimum current | number | yes | 0 (only surplus), or 6 to 16 A |
| PV-Laden Mindest-Ladestand | PV charging minimum state of charge | number | yes | Below this, openWB charges without surplus too |
| PV-Laden Strom unter Mindest-Ladestand | PV charging current below minimum state of charge | number | yes | 6 to 16 A, or to 32 A with the option |
| Eco-Laden Strom | Eco charging current | number | yes | 6 to 16 A, or to 32 A with the option |
| Eco-Laden Preisgrenze | Eco charging price limit | number | yes | €/kWh |
| Sofortladen Limit Ladestand | Instant charging limit for state of charge | number | yes | Used if the limit is a state of charge |
| Sofortladen Limit Energie | Instant charging limit for energy | number | yes | Used if the limit is an energy |
| PV-Laden Limit Ladestand | PV charging limit for state of charge | number | yes | Used if the limit is a state of charge |
| PV-Laden Limit Energie | PV charging limit for energy | number | yes | Used if the limit is an energy |
| Eco-Laden Limit Ladestand | Eco charging limit for state of charge | number | yes | Used if the limit is a state of charge |
| Eco-Laden Limit Energie | Eco charging limit for energy | number | yes | Used if the limit is an energy |
| Zielladen Ziel-Ladestand | Target charging state of charge | number | yes | Charged by the departure |
| Zielladen Ladestand mit Überschuss | Target charging state of charge with surplus | number | yes | Charged beyond the goal if there is surplus |
| Zielladen Energie | Target charging energy | number | yes | Used if the goal is an energy |
| Zielladen Strom | Target charging current | number | yes | 6 to 16 A, or to 32 A with the option |
| Zeitladen | Time charging | switch | yes | Uses the time plans stored in openWB |
| Zielladen-Plan aktiv | Target charging plan active | switch | yes |  |
| Zielladen Abfahrt | Target charging departure | datetime | yes | Setting it turns a daily or weekly plan into a single departure |
| Ladeleistung | Charging power | sensor | yes |  |
| Leistung L1, L2, L3 | Power L1, L2, L3 | sensor | yes |  |
| Strom L1, L2, L3 | Current L1, L2, L3 | sensor | yes |  |
| Spannung L1, L2, L3 | Voltage L1, L2, L3 | sensor | no |  |
| Geladen heute | Charged today | sensor | yes |  |
| Geladen gesamt | Charged total | sensor | yes |  |
| Entladen heute | Discharged today | sensor | no | For bidirectional charging |
| Entladen gesamt | Discharged total | sensor | no | For bidirectional charging |
| Geladen seit Anstecken | Charged since plugged in | sensor | yes |  |
| Geladene Reichweite | Range charged | sensor | yes | Calculated by openWB. Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Ladekosten | Charging costs | sensor | yes | In euro. Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Ladezeit | Charging time | sensor | yes | Without pauses. Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Geladen aus Netz | Charged from grid | sensor | yes | Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Geladen aus PV | Charged from PV | sensor | yes | Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Geladen aus Speicher | Charged from battery | sensor | yes | Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Geladen aus anderen Ladepunkten | Charged from other chargepoints | sensor | yes | From vehicles that discharge there. Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Ladestand bei Ladebeginn | State of charge at start | sensor | no | Unknown for a vehicle without a SoC module. Since plugging in or [the last change of the charge mode](#values-of-one-charge) |
| Frequenz | Frequency | sensor | no |  |
| Genutzte Phasen | Phases in use | sensor | yes | Most chargepoints keep the last number while idle |
| Sollstrom | Target current | sensor | yes | What openWB allows the vehicle to draw |
| Status | Status | sensor | yes | openWB's own text, always German |
| Aktiver Lademodus | Active charge mode | sensor | yes | What openWB is doing now, also time charging |
| Zugeordnetes Fahrzeug | Assigned vehicle | sensor | yes | The name only, for dashboards. Change it with *Fahrzeug* (vehicle) |
| Aktives Ladeprofil | Active charge template | sensor | no | Name of the template in use. Normally the one that is selected as *Ladeprofil* of the vehicle |
| Ladestand Fahrzeug | Vehicle state of charge | sensor | yes | Of the vehicle assigned to this chargepoint |
| RFID-Tag | RFID tag | sensor | no | Personal data |
| Angesteckt | Plugged in | binary sensor | yes |  |
| Lädt | Charging | binary sensor | yes |  |
| Problem | Problem | binary sensor | yes | Attribute "message" has openWB's text, in German |
| Fehlermeldung | Error message | sensor | yes | The same text on its own. [Without a problem](#problems-and-their-messages): "Kein Fehler." or a remark |

### Counter (Zähler)

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Maximale Netzleistung | Maximum grid power | number | yes | Only the grid meter. **Read the warning below** |
| Leistung | Power | sensor | yes | Negative while exporting |
| Leistung L1, L2, L3 | Power L1, L2, L3 | sensor | no |  |
| Strom L1, L2, L3 | Current L1, L2, L3 | sensor | no |  |
| Spannung L1, L2, L3 | Voltage L1, L2, L3 | sensor | no |  |
| Frequenz | Frequency | sensor | no |  |
| Bezug heute | Imported today | sensor | yes |  |
| Einspeisung heute | Exported today | sensor | yes |  |
| Bezug gesamt | Imported total | sensor | yes |  |
| Einspeisung gesamt | Exported total | sensor | yes |  |
| Problem | Problem | binary sensor | yes | Attribute "message" has openWB's text, in German |
| Fehlermeldung | Error message | sensor | yes | The same text on its own. [Without a problem](#problems-and-their-messages): "Kein Fehler." or a remark |

### Battery (Speicher)

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Ladestand | State of charge | sensor | yes |  |
| Leistung | Power | sensor | yes | Positive while charging |
| Geladen heute | Charged today | sensor | yes |  |
| Entladen heute | Discharged today | sensor | yes |  |
| Geladen gesamt | Charged total | sensor | yes |  |
| Entladen gesamt | Discharged total | sensor | yes |  |
| Problem | Problem | binary sensor | yes | Attribute "message" has openWB's text, in German |
| Fehlermeldung | Error message | sensor | yes | The same text on its own. [Without a problem](#problems-and-their-messages): "Kein Fehler." or a remark |

### Inverter (Wechselrichter)

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Leistung | Power | sensor | yes | Positive while producing |
| Ertrag heute | Yield today | sensor | yes |  |
| Ertrag diesen Monat | Yield this month | sensor | no |  |
| Ertrag dieses Jahr | Yield this year | sensor | no |  |
| Ertrag gesamt | Yield total | sensor | yes |  |
| Problem | Problem | binary sensor | yes | Attribute "message" has openWB's text, in German |
| Fehlermeldung | Error message | sensor | yes | The same text on its own. [Without a problem](#problems-and-their-messages): "Kein Fehler." or a remark |

### Consumer (Verbraucher)

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Leistung | Power | sensor | yes |  |
| Verbrauch heute | Consumed today | sensor | yes |  |
| Verbrauch gesamt | Consumed total | sensor | yes |  |
| Einspeisung gesamt | Exported total | sensor | no | Energy that the consumer fed back |
| Leistung L1, L2, L3 | Power L1, L2, L3 | sensor | no |  |
| Strom L1, L2, L3 | Current L1, L2, L3 | sensor | no |  |
| Spannung L1, L2, L3 | Voltage L1, L2, L3 | sensor | no |  |
| Aktiv | Active | binary sensor | yes | On while openWB measures a current |
| Status | Status | sensor | yes | openWB's own text, always German |
| Problem | Problem | binary sensor | yes | Attribute "message" has openWB's text, in German |
| Fehlermeldung | Error message | sensor | yes | The same text on its own. [Without a problem](#problems-and-their-messages): "Kein Fehler." or a remark |

### Vehicle (Fahrzeug)

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Manueller Ladestand | Manual state of charge | number | yes | 1 to 100 %. Only if the vehicle uses openWB's manual SoC module |
| Ladeprofil | Charge template | select | yes | Which charge template the vehicle uses, [for good](#charge-template-of-a-vehicle). Needs a [role](#a-user-for-home-assistant) of its own |
| Ladestand abfragen | Update state of charge | button | yes | Needs full access in openWB, see [rights](#a-user-for-home-assistant) |
| Ladestand | State of charge | sensor | yes |  |
| Reichweite | Range | sensor | yes |  |
| Kilometerstand | Odometer | sensor | no | Many vehicles do not send it; then it is unknown |
| Ladestand aktualisiert | State of charge updated | sensor | no | When openWB last got a value |
| Problem | Problem | binary sensor | yes | Attribute "message" has openWB's text, in German |
| Fehlermeldung | Error message | sensor | yes | The same text on its own. [Without a problem](#problems-and-their-messages): "Kein Fehler." or a remark |

### I/O device (Ein-/Ausgänge)

openWB's Dimm- & Control-Kit and other devices with inputs and outputs. They are shown only; this
integration never switches an output.

| German name | English name | Type | On | Notes |
|---|---|---|---|---|
| Digitaleingang {pin} | Digital input {pin} | binary sensor | yes | One for each input, for example *Digitaleingang DI1* |
| Digitalausgang {pin} | Digital output {pin} | binary sensor | yes | One for each output, for example *Digitalausgang DO1* |
| Analogeingang {pin} | Analog input {pin} | sensor | no | One for each input, as openWB sends it, without a unit |
| Analogausgang {pin} | Analog output {pin} | sensor | no | One for each output, as openWB sends it, without a unit |
| Verbrauch begrenzt | Consumption limited | binary sensor | yes | Only if openWB has an IO action for it, see below |
| Verbrauch begrenzt seit | Consumption limited since | sensor | yes | Only if openWB has an IO action for it |
| Problem | Problem | binary sensor | yes | Attribute "message" has openWB's text, in German |
| Fehlermeldung | Error message | sensor | yes | The same text on its own. [Without a problem](#problems-and-their-messages): "Kein Fehler." or a remark |

*Verbrauch begrenzt* (consumption limited) is on while openWB limits its chargepoints and other
consumers because of a signal at this device. That covers the IO actions (*IO-Aktionen*) *Dimmen per
EMS*, *Dimmen per Direktsteuerung* and *RSE-Kontakt*. openWB also limits as a precaution if the
device has a fault. The state is *unknown* until this happened for the first time. The stepwise
limit of PV systems (*Stufenweise Steuerung von EZA*) is not shown.

### Values of one charge

Costs, time, range and energy by source of a chargepoint belong to the present entry in openWB's
charge log (*Ladelog*). They

- begin at 0 when the vehicle is unplugged, and also **when the charge mode changes during a
  charge**, because openWB begins a new entry then,
- stay when charging ends, so you can read them until the vehicle is unplugged.

openWB calculates costs and energy by source only every five minutes. *Geladen seit Anstecken*
(charged since plugged in) goes on after a change of the charge mode, so it can be higher than the sum
of the sources. The costs depend on the prices that are set in openWB.

### Current electricity price

openWB sends the prices of the next hours. The entity changes by itself when the next time slot
begins, and is *unknown* if openWB has no price for this moment. You can use it in the Energy
dashboard as the current price of the grid consumption, if the currency of Home Assistant is euro.
It is the price that openWB itself calculates with; what it includes depends on your settings there.

### Problems and their messages

*Problem* tells whether something is wrong. *Fehlermeldung* (error message) always has a text:
without a problem openWB sends "Kein Fehler." or a remark. So use *Problem* as a trigger in
automations, and the message only as a text. Long messages are cut after 255 characters.

## Changing settings

A control shows a change only after openWB has confirmed it. If no confirmation comes
within 10 seconds, the action fails with a message, so an automation stops there too.

Two things are not confirmed: whether openWB got an answer from the car after *Ladestand
abfragen* (update state of charge), and whether the wallbox could really do what was set.

### Temporary or permanent

Charge mode, currents, phases, limits, time charging and the target charging plan belong
to the charge template (*Lade-Profil*) of the vehicle. Whether a change lasts is decided
in openWB: **Einstellungen - Allgemein > Temporäre Ladeeinstellungen**.

| Setting | Effect of a change from Home Assistant |
|---|---|
| Ja | It applies to this chargepoint until the vehicle is unplugged. Then openWB loads the stored template again |
| Nein | It is **stored in the template for good**, and also applies to every other vehicle and chargepoint that uses the same template |

The lock, the assigned vehicle, the battery settings and the maximum grid power are not
part of the template and always stay until something changes them again. openWB itself can
lock the chargepoint or select the standard vehicle when a vehicle is unplugged, if that is
set there.

### Charge template of a vehicle

*Ladeprofil* (charge template) of a vehicle chooses one of the charge templates that exist in
openWB (*Lade-Profile*). The choice belongs to the **vehicle, not to the chargepoint**, and it
is **permanent**. openWB then loads that template at every chargepoint with this vehicle, so
temporary changes made there are lost.

openWB takes up to a minute for that. Other changes at these chargepoints wait for the new
template. After 20 seconds they fail, so that they do not end up in the old one.

### Reserved charging power of the battery

These two entities have an effect **only if** *Speicher-Vorrang* (battery priority) is set to
*Speicher zuerst bis zum minimalen Ladestand* (battery first up to the minimum state of charge;
*Nach SoC des Speichers* in openWB) and the battery is below that minimum. Then the battery normally gets all of the surplus. With the reserve turned
on, it gets only the reserved power, and the vehicles get the rest. Do not set more than the
battery can take.

### Maximum grid power

> **Warning.** *Maximale Netzleistung* changes openWB's configuration **permanently**. It
> stays after a restart, and nothing resets it. An automation that lowers it **must also
> set it back**, even if Home Assistant was restarted in between. Note your value before
> you try it.

- It exists only for the grid meter and starts at 1000 W: openWB takes 0 as "no power at
  all", not as "no limit".
- It **never replaces the fuse limits** in openWB (*Maximaler Strom L1, L2, L3*). This integration does
  not touch those. Do not use it as a safety device.
- It limits only what openWB controls. The rest of the house can still draw more.

### Updates of openWB

*Software* shows whether there is a newer version of openWB, and installs it. **Make a backup in
openWB first** (*Datenverwaltung*).

- Only the newest version of the channel that is selected in openWB can be installed. Choose
  another channel or version in openWB itself.
- openWB restarts, usually for some minutes. Until then it controls no charging, and all other
  entities are unavailable. So there is no button to install it while a vehicle charges, and the
  dialog says why. It comes back when charging ends. The update is also refused if a chargepoint
  does not tell whether a vehicle charges.
- openWB can look for updates at any time. One that is found while a vehicle charges is shown when
  nothing charges any more, so you get no notification that you cannot act on. An update that was
  shown before stays visible.
- The action ends when openWB is back with the new version. It fails if openWB does not start the
  update, reports a failure, or is not back after 45 minutes. **Do not switch openWB off
  meanwhile.** After a restart of Home Assistant during the update, a repair notice tells of a
  failure.
- On a development branch, or without the role *System - System*, openWB tells no version number.
  The date of the newest version is shown instead.
- openWB itself looks for updates only when it starts. *Automatisch nach Updates suchen* (search for
  updates automatically) lets it look once a day, at a varying time. If openWB has no internet, it
  finds nothing and does not say so.

openWB does not document these functions for use over MQTT. They follow its source code. The search
was tried once on a real openWB; installing was tested only with a simulated one, **not with a real
one**.

## Energy dashboard

Use the totals (*gesamt*), not the values of today. Under **Settings > Energy**, or in older
versions **Settings > Dashboards > Energy**:

| In the dashboard | Device | Entity |
|---|---|---|
| Grid consumption | Grid meter | Bezug gesamt (Imported total) |
| Return to grid | Grid meter | Einspeisung gesamt (Exported total) |
| Solar production | Each inverter | Ertrag gesamt (Yield total) |
| Energy into the battery | Battery | Geladen gesamt (Charged total) |
| Energy out of the battery | Battery | Entladen gesamt (Discharged total) |
| Individual devices | Each chargepoint | Geladen gesamt (Charged total) |
| Individual devices | Each consumer | Verbrauch gesamt (Consumed total) |

Do not add the totals of the device "openWB" as well, or energy counts twice. New
entities can be selected at once, but the first bars appear after up to two hours.

## Examples

**The entity IDs are placeholders.** Replace everything that starts with `your_` with the
IDs from your Home Assistant. The options, such as `pv_charging`, are the same in every
language.

Charge at full power at night, and with PV during the day:

```yaml
alias: Charge at night
triggers:
  - trigger: time
    at: "23:00:00"
    id: instant_charging
  - trigger: time
    at: "05:00:00"
    id: pv_charging
actions:
  - action: select.select_option
    target:
      entity_id: select.your_chargepoint_charge_mode
    data:
      option: "{{ trigger.id }}"
```

Be ready at 6:30 tomorrow when the car is plugged in in the evening. This uses the first
target charging plan, which must exist in openWB:

```yaml
alias: Ready in the morning
triggers:
  - trigger: state
    entity_id: binary_sensor.your_chargepoint_plugged_in
    from: "off"
    to: "on"
conditions:
  - condition: time
    after: "17:00:00"
actions:
  - action: datetime.set_value
    target:
      entity_id: datetime.your_chargepoint_target_charging_departure
    data:
      datetime: "{{ today_at('06:30') + timedelta(days=1) }}"
  - action: number.set_value
    target:
      entity_id: number.your_chargepoint_target_charging_state_of_charge
    data:
      value: 80
  - action: switch.turn_on
    target:
      entity_id: switch.your_chargepoint_target_charging_plan_active
  - action: select.select_option
    target:
      entity_id: select.your_chargepoint_charge_mode
    data:
      option: scheduled_charging
```

Report a problem that lasts for five minutes:

```yaml
alias: Wallbox problem
triggers:
  - trigger: state
    entity_id: binary_sensor.your_chargepoint_problem
    to: "on"
    for: "00:05:00"
actions:
  - action: persistent_notification.create
    data:
      title: Wallbox
      message: "{{ state_attr('binary_sensor.your_chargepoint_problem', 'message') }}"
```

Lower the maximum grid power while a signal is on, **and set it back afterwards**. The
other two triggers send the right value again after a lost connection and after a restart of
Home Assistant. The 90 seconds make sure that openWB itself is running again, because a
command sent while it still starts is lost. Read the [warning](#maximum-grid-power) first, and
use your own numbers:

```yaml
alias: Limit grid power on request
mode: queued
triggers:
  - trigger: state
    entity_id: binary_sensor.your_limit_signal
  - trigger: state
    entity_id: number.your_grid_meter_maximum_grid_power
    from: unavailable
    for: "00:01:30"
  - trigger: homeassistant
    event: start
conditions:
  - condition: state
    entity_id: binary_sensor.your_limit_signal
    state:
      - "on"
      - "off"
actions:
  - action: number.set_value
    target:
      entity_id: number.your_grid_meter_maximum_grid_power
    data:
      value: "{{ 4200 if is_state('binary_sensor.your_limit_signal', 'on') else 11000 }}"
```

## Known limits

- Only the first target charging plan of a vehicle's template can be controlled; its name
  is an attribute. Without a plan, these entities are unavailable. Plans, vehicles and
  templates are created in openWB.
- Consumers and I/O devices are read-only.
- A daily or weekly departure moves to the next day as soon as it has passed; openWB itself
  keeps it for 20 more minutes. Departures use the local time of openWB, so openWB and
  Home Assistant need the same time zone.
- After three failed attempts to ask a car, openWB reports a state of charge of 0 %. That
  cannot be told from a real 0 %.
- Range and odometer are in kilometres, also if openWB is set to miles: openWB only changes the
  label then, not the number. For miles, choose the unit in the settings of the entity in Home
  Assistant.
- Costs are always in euro, because openWB calculates in euro.
- openWB does not send the reason why it limits a chargepoint. *Status* often says it.
- Monthly and yearly PV yields come from openWB's own logs and need not match the total.
- Some totals are calculated by openWB and can go back a little. Home Assistant can then
  write a warning into its log that the state "is not strictly increasing". The statistics stay
  correct.
- openWB is recognised by its serial number or, without one, by the MAC address of its
  network interface. In the second case, set it up again after switching between cable and
  WLAN.
- If someone changes the vehicle in openWB at the very moment a change is on its way, the
  change can reach the template of the new vehicle.

## What has been tested

The integration is made for **openWB 2.4.0**.

- **On a real openWB 2.4.0:** the values were compared, except those of batteries, consumers and
  I/O devices. Of those that are new in 2.4.0-alpha.3, only type and size were checked. Of
  the controls, three were changed, confirmed by openWB and put back: the charge mode, the current of a charge mode that was not in use, and the departure of a target charging plan
  that was not active. openWB also answered to one search for updates, and the check behind the
  discovery recognised it.
- **Only with a simulated openWB:** all other controls, *Ladeprofil* (charge template) of a
  vehicle, the reserved charging power of the battery, installing updates of openWB, the messages
  about missing roles, the values of batteries, consumers and I/O devices, the electricity price, the PV
  forecast, the odometer and the state of charge at start.

## Troubleshooting

Look first under **Settings > System > Repairs**: notices there say what to do.

### Installation and setup

| Problem | What to do |
|---|---|
| "openWB2" is not in the list under *Add integration* | Restart Home Assistant after the installation, then reload the page in the browser |
| openWB does not appear under *Discovered* | That needs a host name that begins with "openwb", port 8883 or 1883 open, and Home Assistant in the same network, which is often not the case in a container. Enter the address yourself instead |
| "No connection" | Check the address without `http://`. Is port 8883 reachable from Home Assistant? |
| "The user name or the password is wrong" | Try the same login in openWB's own web page |
| "At least version ... is needed" | Update openWB in its own web page first |
| "No data from openWB arrives" | The prefix is wrong, or the bridge forwards nothing |
| "These topics do not arrive", or devices send nothing | [Roles](#a-user-for-home-assistant) of the openWB user, or the topics of the bridge |

### Devices and values

| Problem | What to do |
|---|---|
| A device is missing | Look under *Discovered*, then tick it under *Configure*. If it is not listed there, openWB does not send it: check the roles of the user |
| An ignored device should come back | Tick it under *Configure* |
| A device deleted in openWB is still there | Home Assistant was not connected then. Delete it on its page |
| An entity is missing | It may be off by default, see [Entities](#entities). Enable it on the page of its device |
| Some entities stay *unknown* | openWB does not send this value, or a role is missing |
| Everything is unavailable | If the certificate has changed, there is a repair notice. Otherwise the connection comes back by itself, after at most a minute. If openWB has a new address, see [Setup](#setup) |

### Changes

| Problem | What to do |
|---|---|
| "The broker refused this" | The error names the role that is missing. Behind a bridge, the user on your own broker lacks the right to write to `set/#` |
| "openWB did not confirm the change" | The bridge does not forward `openWB/set/#`, or its user in openWB lacks a role. Look into openWB before you try again |
| A changed setting is back after unplugging, or has changed for another vehicle | See [temporary or permanent](#temporary-or-permanent) |
| A current above 16 A is refused | Set the [option for 32 A](#setup) |
| The settings for target charging are unavailable | The charge template has no target charging plan. Create one in openWB |

### Updates of openWB

| Problem | What to do |
|---|---|
| There is no button to install the update | A vehicle is charging. The button comes back when charging ends |
| openWB shows an update, Home Assistant does not | Press *Check for updates now*. While a vehicle charges, a new update is held back |
| "Not every chargepoint tells whether a vehicle is charging" | The user lacks the role of a chargepoint, or install the update in openWB |
| Notice "openWB may not be asked for updates" | Give the user the role *System - Support*, or turn off the daily search |
| openWB does not start or finish an update | Look into openWB. It may still be running, so do not switch it off |

### Getting help

1. **Settings > Devices & services > openWB2**: switch on debug logging in the menu.
2. Repeat what fails, then switch debug logging off again. The browser downloads the log.
3. Download the [diagnostics](#diagnostics-and-privacy) in the same menu.
4. [Open an issue](https://github.com/tmp-hallenser/ha-openwb2/issues): what you did, what you
   expected and what happened, with your versions of openWB and Home Assistant and the diagnostics.
   **Read the log first and remove what is private**; it can contain addresses and names.

Problems of openWB itself, which its own web page shows too, belong to openWB's support.

## Diagnostics and privacy

The integration talks only to the address you entered, and it sends nothing to the internet. One
exception: if a device in your network is called "openwb...", it is asked without a login whether it
is an openWB. To look for updates, openWB itself asks GitHub.

The diagnostics (menu of the integration > *Download diagnostics*) are made for posting in
public. They **do not contain** address, login, certificate, serial number, MAC address, RFID
tags, IP address of the openWB, texts from openWB, names of devices, vehicles and charge templates,
or your departure time. They
**contain** the version, the kinds and IDs of the devices, how many you added, left out or have
not decided about, the current numbers, such as
power, energy, costs, odometer and state of charge, which areas of openWB's settings the user may use, the last
ten failed changes (what kind, why and when, but not the value), and how the last search for
updates and the last installation went. Home Assistant adds its own version and a list of your
custom integrations. Have a look at the file before you post it.

RFID tags are personal data; their sensor is off by default.

## Removal

1. **Settings > Devices & services > openWB2**, menu with the three dots,
   *Delete*. This removes its devices and entities.
2. Uninstall it in the Marketplace, or delete the folder
   `custom_components/openwb2`. Restart Home Assistant.
3. Delete the openWB user and the bridge, if you created them, and remove the entities
   from automations, dashboards and the Energy dashboard.

Settings that were changed in openWB stay as they are. **Check the maximum grid power.**

## Disclaimer

This is a private, unofficial project. It is not made, supported or endorsed by openWB. It
changes settings of a device that switches high currents and can start software updates on it.
You use it at your own risk. To the extent permitted by law, the authors accept no liability for
any damage or loss arising from its use, for example to the wallbox, vehicle, electrical
installation or battery, or through electricity costs, lost data or a vehicle that was not
charged. It is not a safety device and does not replace the protection built into your electrical
installation.

The name "openWB" belongs to its owner. See also the [licence](LICENSE).

## Thanks

Thanks to the author of the original `openwb2mqtt` integration, which was the inspiration
for this project. This is an independent rewrite and shares no code with it.

## Development

[AGENTS.md](AGENTS.md) has the rules and checks, [SPEC.md](SPEC.md) the decisions,
[dev/README.md](dev/README.md) a simulated openWB, and [CHANGELOG.md](CHANGELOG.md) the
changes. `make` lists all tests. The automatic ones never contact a real openWB; to test with
yours, see [docs/live-tests.md](docs/live-tests.md).

## Licence

[MIT](LICENSE). The files in `.claude/skills/` are adapted from Home Assistant
and stay under the [Apache License 2.0](LICENSES/Apache-2.0.txt).
