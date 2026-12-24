# ha-openwb2: specification

Draft 6, 2026-12-24. Based on openWB core **2.4.0** (source code), read-only
checks of its behaviour, and the Home Assistant developer documentation.
Section 12 lists what was checked and what was not.

## 1. Goal

An unofficial Home Assistant integration for openWB software 2.x that uses
openWB's native MQTT topics. No simpleAPI, no HTTP.

| | |
|---|---|
| Repository | `tmp-hallenser/ha-openwb2` (new, public, not a fork, own history) |
| Domain | `openwb2` |
| Name shown | openWB2. The device of openWB itself is called "openWB" |
| Licence | MIT, copyright tmp-hallenser; adapted Home Assistant guideline files stay Apache 2.0 |
| Languages | English and German from the first release; code and docs in English |
| Home Assistant | 2026.10 or newer |
| Version | `<openWB major>.<openWB minor>.<ours>`, first release 2.4.0, after test versions such as 2.4.0-alpha.1 |

**Not in scope:** openWB 1.x, changing openWB's installation settings (devices,
load management structure, users), OCPP, smart home (legacy), migration from
other integrations.

## 2. Rules for building it

1. The original `openwb2mqtt` repository has no licence. Do not open it or copy
   code, texts, images, names or structure from it.
2. openWB core is GPL-3.0. Use it to look up facts (topics, types, ranges);
   copy no code.
3. Own earlier work may be reused after a check: the charge template manager
   with its tests, the CI setup, the sandbox. Check the sandbox's simulated
   openWB for code taken from openWB core first.
4. "openWB" is someone else's product name. README and store texts say
   "unofficial", because the name openWB2 does not; use an own icon, not openWB's
   logo.

## 3. Decisions

### D1. How Home Assistant connects (decided)

The integration has its own MQTT client (`aiomqtt`, based on `paho-mqtt`,
which Home Assistant's MQTT integration uses too). The user enters the address of a broker:

| | Broker | For whom |
|---|---|---|
| **A** (default) | The openWB's own broker | Everyone who can reach the openWB from Home Assistant; no bridge needed |
| **B** | The user's broker, filled by a bridge | Separated networks, or an existing bridge |
| **C** (later) | Home Assistant's MQTT integration | Not in 2.4.0, but prepared |

**Prepared for C:** the connection sits behind a small interface in its own
module: connect, disconnect, subscribe (topic, callback), publish (topic,
payload), and connection state changes. Nothing else imports the MQTT library.
Entities and the charge template manager only use this interface, and tests use
a fake of it. Topics are written relative to the prefix.

### D2. Which target charging plan is controlled (decided)

openWB allows several target charging plans per charge template. In 2.4.0 we
control the **first** plan and show its name as an attribute. Without a
plan, these entities are unavailable. Creating plans from Home Assistant can
follow later.

## 4. Connection

- One config entry per openWB, one MQTT client per entry.
- Try port 8883 with TLS first, then 1883. The host is required; port,
  encryption, login and topic prefix can be set under advanced options.
- **No password over an unencrypted connection by accident:** if only 1883
  answers, the flow says so, and a login is sent there only if the user chose
  "no encryption" themselves. A stored entry never falls back to 1883.
- Topic prefix: default `openWB`. A bridge may map the topics to another one;
  this document always writes `openWB/`.
- **Required topics:** `openWB/system/version`, `openWB/system/time`, the
  identity (section 5) and `openWB/counter/get/hierarchy`. Without them setup
  stops and names what is missing. If elements of the hierarchy send nothing,
  the flow names them and the user can continue. Other missing topics only
  leave their entities out.
- **With a bridge (B):** the same applies to the topics it forwards, and
  `openWB/set/#` must be forwarded to the openWB. The outgoing direction cannot be checked without sending
  something: if a change is not confirmed, the error mentions the bridge.
  openWB's own bridge does not forward `openWB/consumer/#`.
- openWB's certificate is self-signed and issued for its host name, not its IP
  address, so the usual check fails. The setup stores the certificate it sees
  first and later accepts only that one, because a password is sent over this
  connection. If it changes, a repair notice asks the user to confirm it. For
  the user's own broker, normal certificate checks can be chosen.
- Rejected credentials start the re-authentication flow.
- Reconnect automatically with increasing delay. Log the loss and the return
  of the connection once each, at info level.
- **Availability:** entities are available while the client is connected and
  `openWB/system/time` is fresh. openWB publishes it every 10 s; after 60 s
  without an update, treat openWB as stopped. After a broker restart, a recent
  stored heartbeat is enough. A command sent before openWB is back fails with an
  error.
- Subscribe only to the topics in section 7, never to `openWB/#`: that would
  include logs, graphs and personal data such as RFID tags.
- Publish commands with QoS 1 and without retain.
- **MQTT 5, otherwise 3.1.1.** Only with MQTT 5 a broker tells that it refuses a
  message. A broker that answers with "unsupported protocol version", or not at all,
  is tried again with 3.1.1. Nothing else depends on the version.

### User management and rights

openWB can require a login, and port 1883 can be switched off. With user
management active, an anonymous client can still connect, and every subscription is
accepted, but only a few topics arrive: among ours `openWB/system/version`,
`openWB/system/time`, the serial number, the MAC address, the IP address,
`openWB/system/security/user_management_active`,
`openWB/counter/get/hierarchy`, and the names and colours of the vehicles. **Missing rights are silent for reading.** For writing,
openWB's broker answers "not authorized", but only with MQTT 5 and QoS 1.

- The setup reads `openWB/system/security/user_management_active` and asks for
  a login only if it is true and no elements except vehicles arrive. Behind a bridge the topic
  describes openWB, not the user's own broker.
- It compares the hierarchy with the topics that arrive, and names elements the
  user may not read.
- **A refused command** fails at once, and the error names the missing role as
  openWB's interface shows it (`commands.py` knows the role of each command). In case B,
  and as long as openWB does not say that user management is active, the refusal comes
  from another broker or another rule than openWB's roles. The error then says that the
  user of the broker lacks the right.
- **Never claim a missing right that is not certain.** Without such an answer (MQTT
  3.1.1, a bridge that does not forward, openWB ignoring a value), the change is
  unconfirmed after 10 s, and the error only names the usual reasons: rights and, for
  case B, the bridge.
- openWB sends `openWB/system/security/access/<area>` = true only to users with the role
  for this area of its settings. We use it for the diagnostics and to remove the notice
  below, never to conclude that a right is missing: a bridge can leave it out.
- If the daily search for updates (7.11) is refused, there is one repair notice instead
  of an error each day. It disappears when a search is accepted, the area
  `SystemConfiguration` or `Support` arrives, or the daily search is turned off.
- README: create a separate openWB user for Home Assistant. Rights needed
  (role names in openWB 2.4.0):

| For | Role |
|---|---|
| Chargepoint, incl. mode, vehicle, lock, charge template | `chargepoint-<id>-access` |
| Counter, inverter, battery, consumer, vehicle values | `counter-<id>-access`, `inverter-<id>-access`, `bat-<id>-access`, `consumer-<id>-access`, `vehicle-<id>-access` |
| Inputs and outputs of an I/O device | `io-device-<id>-access` |
| Whether a signal limits consumption | `io-action-<id>-access` |
| Totals | `chargepoint-sum-access`, `inverter-sum-access`, `bat-sum-access`, `home-consumption-access` |
| Maximum grid power | `load-management-configuration-access` |
| Battery mode, its SoC limits and the reserved charging power | `active-bat-control-configuration-access` |
| Whether template changes are temporary (only matters if chargepoints share a template) | `general-configuration-access` |
| Current electricity price | `electricity-price-access` |
| PV forecast | `forecast-configuration-access`, which also allows changing the provider |
| Charge template of a vehicle | `vehicle-configuration-access`, for reading the names and for writing |
| Searching for updates | `support-access` or `system-configuration-access` |
| Version numbers of updates, and installing one | `system-configuration-access` |
| Requesting a new vehicle SoC | `full-access` only |

## 5. Setup flow

1. **User step:** host, and the advanced options. The flow connects, reads `openWB/system/version`,
   the identity and all elements. Vehicles and I/O devices are not in the hierarchy, so it
   waits until nothing has arrived for 2 s.
2. **Credentials step:** only if needed.
3. **Missing elements step:** only if elements of the hierarchy send nothing (section 4).
4. **Devices step:** all elements found, with name and kind, all ticked (section 6.1), and
   whether openWB should search for updates once a day (7.11), ticked as well. Elements that
   send nothing are not listed; nobody has decided about them. This creates the entry.
5. **Reconfigure:** change host, port, encryption or credentials. It must be
   the same openWB. Asks neither for devices nor for the search.
6. **Re-authentication:** new credentials, nothing else.
7. **Options:** the devices again, then the wallbox limit 16 A or 32 A per chargepoint for the
   current sliders. openWB does not publish a reliable value for this. The second form only
   lists chargepoints that are ticked in the first, and is left out if there is none.

The answer about the search only sets where the switch `search_updates` begins. The entry
holds it until the first successful start, which moves it to the storage of the switch.

Unique ID of the entry: `openWB/system/serial_number` (readable
without a login); if empty, `openWB/system/mac_address`
(can be "unknown"). The serial number is empty on installations that are not
openWB hardware. If neither exists, setup stops with an explanation. Once
stored, it never changes. The MAC address is that of the main network
interface, so without a serial number, switching between cable and WLAN may
require setting up the entry again. The README says so.

Errors: `cannot_connect`, `invalid_auth`, `not_openwb` (connected, but no
openWB topics), `missing_topics` (names them), `unsupported_version`, `no_identity`, `already_configured`,
`invalid_prefix`, `other_openwb` (another openWB answers), `unknown`.

**Versions:** below 2.4, setup stops with a message. On a newer minor version
than the tested one, the integration works and shows a repair notice.

### 5.1 Discovery

openWB announces no service, but its host name normally begins with "openwb". Home Assistant tells
us about such devices, and about the MAC addresses of known ones, when they ask for an address
(DHCP). **Anyone can use this name**, so:

- **Look first, without a login:** certificate and port 8883, otherwise 1883, as an anonymous client
  with the prefix `openWB`. Without a supported version and an identity, nothing is shown. openWB
  tells both to everyone, also with user management.
- **Then ask the user.** The flow goes on with the normal steps only after that. A connection
  without encryption, a login, the devices and the search are asked for as usual.
- **Never shown again:** an openWB that is set up or ignored. It is known by its identity (unique
  ID, section 5). DHCP can show the MAC address of the other interface (cable or Wi-Fi), so that
  one alone decides nothing; it only saves the question if the entry is connected. Without a serial
  number, the same pinned certificate also counts as the same openWB.
- **A new address** is stored only if all of this is true. Otherwise nothing changes, and nothing
  but the anonymous question is sent:
  - The entry is not connected at that moment.
  - It uses a pinned certificate, port 8883 and the prefix `openWB`.
  - The device at the new address completes a TLS handshake with exactly this certificate, and has
    the identity of the entry.
  - The stored host is an IP address. A host name is never replaced, because it follows the address
    by itself.

## 6. Devices

| Device | Found through | Name from |
|---|---|---|
| openWB (hub) | config entry | "openWB" |
| Chargepoint | `openWB/chargepoint/+/config` | `name` |
| Counter, battery, inverter | `openWB/system/device/+/component/+/config` | `name`; kind from `type` |
| Consumer | `openWB/consumer/+/module` | `name` |
| Vehicle | `openWB/vehicle/+/name` | payload |
| I/O device | `openWB/system/io/+/config` | `name` |

- All devices link to the hub (`via_device_id` in the device registry).
- **Removed elements:** openWB clears the topics of a deleted element (empty
  payload). The device is then removed, and what the user decided about it is forgotten.
  If a topic is only missing after a reconnect, the user can delete the device by hand.
- `openWB/counter/get/hierarchy` is a tree of `{id, type, children}`. Its first
  entry is the **grid meter** (EVU counter).
- Device identifier: `(openwb2, <entry unique id>_<kind>_<id>)`.
- Entity unique ID: `<entry unique id>_<kind>_<id>_<key>`, for the hub
  `<entry unique id>_<key>`. Keys are English,
  fixed, and independent of names and language.

### 6.1 Which elements have a device

Every element is in one of three states. The options of the entry store the first two
(`added` and `declined`, lists such as `chargepoint_2`).

| State | Meaning | Device |
|---|---|---|
| added | Ticked in the setup or the options, or confirmed later | yes, with all entities |
| declined | Unticked there, or its device was deleted in Home Assistant | no, also after a restart |
| new | openWB has it, nobody has decided | no |

- The device of openWB itself always exists and cannot be deleted.
- **Only Home Assistant changes.** Nothing is sent to openWB. Identifiers and unique IDs stay
  the same, so Home Assistant restores names and settings when an element is added again.
- **This is about devices and entities only.** Everything else considers all elements: whether a
  vehicle is charging before an update, which chargepoints are expected, the grid meter, the
  vehicles that a chargepoint can be given, and the diagnostics.
- **Deleting a device** by hand means declined. Only if openWB is connected and has neither sent
  the element nor named it in the hierarchy, nothing is stored and it is forgotten.
- **Options:** the list shows all elements that openWB has, and added ones it has not sent, with the
  name of the device. New ones are not ticked. Only what the user changes in the form is
  stored, applied to the state at that moment: a new element that stays unticked stays new, and
  one that openWB deleted meanwhile is not added. Without a connection, the list comes from
  what is stored; a declined element then has no name.
- **Entries from before this existed** (minor version 1) had a device for every element. The
  elements of all devices in the registry become added, also disabled ones. An element that is
  first seen later is new.
- The limit of 32 A of a declined chargepoint is kept.

### 6.2 New elements are offered

A new element is shown under "Discovered" in Home Assistant, with name and kind
(`offers.py`: a flow with the source `integration_discovery` for each element).

- **Confirming** adds the element to the entry of its openWB and creates its device without a
  reload. The flow ends with "device added"; there is no second entry.
- **Ignoring** lasts: Home Assistant creates an entry with the source `ignore` and the unique ID of
  the flow, `<entry unique id>_<kind>_<id>`. It is never set up. While it exists, nothing is
  offered. If the user removes it, the element is offered again. It stays "new" for us, so it
  can be ticked in the options.
- Home Assistant forgets flows when it restarts, so an element that is still new is offered again.
  There is never more than one offer for it. A new name in openWB changes the offer.
- **Withdrawn**, with an ignored entry for it: when the element is deleted in openWB or decided
  about in the options. Removing the entry of an openWB removes its offers and its ignored
  elements, and nothing else.
- **Deleted while there was no connection:** 30 s after connecting, once openWB runs, new elements
  that it has not sent are no longer offered. Declined and ignored ones are forgotten if they are
  not in the hierarchy either. Vehicles and I/O devices are never in it, so for them this
  is kept: perhaps the user just lost the right to read them.

## 7. Entities

"off" means disabled by default. Energy arrives in Wh and power in W. Topics
are relative to the element unless they start with `openWB/`.

### 7.1 Hub

| Key | Platform | Topic | Notes |
|---|---|---|---|
| `home_consumption` | sensor | `openWB/counter/set/home_consumption` | W |
| `home_consumption_today` | sensor | `openWB/counter/set/daily_yield_home_consumption` | Wh |
| `charging_power_total` | sensor | `openWB/chargepoint/get/power` | W |
| `charged_total` | sensor | `openWB/chargepoint/get/imported` | Wh |
| `pv_power_total` | sensor | `openWB/pv/get/power` | see 7.9, if `openWB/pv/config/configured` |
| `pv_today`, `pv_total` | sensor | `openWB/pv/get/daily_exported`, `openWB/pv/get/exported` | Wh, if `openWB/pv/config/configured` |
| `pv_month`, `pv_year` | sensor | `openWB/pv/get/monthly_exported`, `openWB/pv/get/yearly_exported` | Wh, off, if `openWB/pv/config/configured` |
| `pv_forecast_today`, `pv_forecast_tomorrow` | sensor | `openWB/optional/forecast/get/today_kwh`, `openWB/optional/forecast/get/tomorrow_kwh` | kWh, see 7.9, if `openWB/optional/forecast/configured` |
| `battery_power_total`, `battery_soc_total` | sensor | `openWB/bat/get/power`, `openWB/bat/get/soc` | if `openWB/bat/config/configured` |
| `battery_charged_today`, `battery_discharged_today` | sensor | `openWB/bat/get/daily_imported`, `openWB/bat/get/daily_exported` | Wh, if `openWB/bat/config/configured` |
| `electricity_price` | sensor | `openWB/optional/ep/get/prices` | EUR/kWh, see 7.9, if `openWB/optional/ep/configured` |
| `ip_address` | sensor (diagnostic) | `openWB/system/ip_address` | "unknown" means unknown; never in the diagnostics |
| `version` | device info | `openWB/system/version` | |
| `battery_mode` | select | `openWB/general/chargemode_config/bat/mode` | `ev_mode`, `bat_mode`, `min_soc_bat_mode` |
| `battery_min_soc` | number | `openWB/general/chargemode_config/bat/min_soc` | 0 to 100 %, off |
| `battery_max_soc` | number | `openWB/general/chargemode_config/bat/max_soc` | 0 to 100 %, off |
| `battery_power_reserve` | number | `openWB/general/chargemode_config/bat/power_reserve` | 0 to 100000 W, whole numbers, off |
| `battery_power_reserve_active` | switch | `openWB/general/chargemode_config/bat/power_reserve_active` | off |

**Reserved charging power** matters only in the battery mode `min_soc_bat_mode`, and only while
the battery is below its minimum SoC and not discharging. If it is active, openWB keeps just this
power for the battery and gives the rest of the surplus to the vehicles. If not, the battery gets
everything. openWB accepts any number from 0 and has no upper limit; 100000 W is ours. Its web
interface warns against a value above what the battery can take.

### 7.2 Chargepoint: values

Base `openWB/chargepoint/<id>/`.

| Key | Platform | Topic | Notes |
|---|---|---|---|
| `charging_power` | sensor | `get/power` | W |
| `power_l1..3`, `current_l1..3`, `voltage_l1..3` | sensor | `get/powers`, `get/currents`, `get/voltages` | lists; voltage off |
| `charged_today`, `charged_total` | sensor | `get/daily_imported`, `get/imported` | Wh |
| `discharged_today`, `discharged_total` | sensor | `get/daily_exported`, `get/exported` | Wh, off |
| `charged_since_plugged` | sensor | `set/log` → `imported_since_plugged` | Wh |
| `range_charged` | sensor | `set/log` → `range_charged` | km, see "One charge" below |
| `charged_from_grid`, `charged_from_pv`, `charged_from_battery`, `charged_from_chargepoints` | sensor | `set/log` → `charged_energy_by_source` → `grid`, `pv`, `bat`, `cp` | Wh, see below |
| `charging_costs` | sensor | `set/log` → `costs` | EUR, see below |
| `charging_time` | sensor | `set/log` → `time_charged`, `timestamp_start_charging` | seconds, see below |
| `soc_at_start` | sensor | `set/log` → `soc_at_start` | %, off, see below |
| `frequency` | sensor | `get/frequency` | off, diagnostic |
| `phases_in_use` | sensor | `get/phases_in_use` | 0 to 3; most chargepoints keep the last number while idle |
| `target_current` | sensor | `set/current` | A |
| `status` | sensor | `get/state_str` | text by openWB, German |
| `active_mode` | sensor (enum) | `get/connected_vehicle/config` → `chargemode` | mode reported by openWB; besides the selectable modes also `time_charging` and `bidi_charging` |
| `vehicle_name` | sensor | `get/connected_vehicle/info` → `name` | never in the diagnostics |
| `charge_template_name` | sensor | `set/charge_template` → `name` | off, because it is nearly always the `charge_template` of the vehicle; never in the diagnostics |
| `vehicle_soc` | sensor | `get/connected_vehicle/soc` → `soc` | % |
| `rfid` | sensor | `set/rfid` | off, personal data; the tag in use (`get/rfid` only holds a fresh scan) |
| `plugged_in` | binary sensor | `get/plug_state` | |
| `charging` | binary sensor | `get/charge_state` | |
| `problem` | binary sensor | `get/fault_state` | on if not 0; text from `get/fault_str` |
| `error_message` | sensor (diagnostic) | `get/fault_str` | see 7.9 |

**One charge.** `set/log` holds what openWB later writes into its charge log.

- `imported_since_plugged` counts since the vehicle was plugged in.
- Range, costs, time and energy by source count since plugging in **or since the last change of
  the charge mode** during a charge: openWB then closes the entry in its log and starts at 0. They
  stay after charging and start again at 0 when the vehicle is unplugged.
- openWB calculates costs and energy by source only every 5 minutes and at the end of the charge.
- `cp` is energy from vehicles that discharge at other chargepoints.
- Costs are in euro; openWB knows no other currency. They can be negative and have no state class:
  Home Assistant allows only `total` for money, and would subtract the costs at each new start.
- openWB adds to `time_charged` only when charging pauses or ends. While
  `timestamp_start_charging` is set, the time since then is added, as openWB does it for its log.
- `soc_at_start` is `null` until a vehicle with a SoC module has sent a value after plugging in.

### 7.3 Chargepoint: controls

| Key | Platform | Reads | Writes |
|---|---|---|---|
| `lock` | lock | `set/manual_lock` | `openWB/set/chargepoint/<id>/set/manual_lock` |
| `vehicle` | select | `config` → `ev` | `openWB/set/chargepoint/<id>/config/ev` (vehicle ID) |
| all below | | `set/charge_template` | `openWB/set/chargepoint/<id>/set/charge_template`, see section 8 |

Paths below are inside the charge template; `cm` stands for `chargemode`.

| Key | Platform | Path | Range |
|---|---|---|---|
| `charge_mode` | select | `cm.selected` | `instant_charging`, `pv_charging`, `eco_charging`, `scheduled_charging`, `stop` |
| `time_charging` | switch | `time_charging.active` | |
| `instant_current` | number | `cm.instant_charging.current` | 6 to 16/32 A |
| `instant_phases` | select | `cm.instant_charging.phases_to_use` | 1, 3 |
| `pv_min_current` | number | `cm.pv_charging.min_current` | 0, or 6 to 16 A |
| `pv_phases` | select | `cm.pv_charging.phases_to_use` | 0 (automatic), 1, 3 |
| `pv_min_soc` | number | `cm.pv_charging.min_soc` | 0 to 100 % |
| `pv_min_soc_current` | number | `cm.pv_charging.min_soc_current` | 6 to 16/32 A |
| `pv_min_soc_phases` | select | `cm.pv_charging.phases_to_use_min_soc` | 0, 1, 3 |
| `eco_current` | number | `cm.eco_charging.current` | 6 to 16/32 A |
| `eco_phases` | select | `cm.eco_charging.phases_to_use` | 0, 1, 3 |
| `eco_max_price` | number | `cm.eco_charging.max_price` | stored in €/Wh, shown in €/kWh |

For each of `instant`, `pv` and `eco`, the limit at
`cm.<mode>_charging.limit`:

| Key | Platform | Field | Range |
|---|---|---|---|
| `<mode>_limit` | select | `selected` | `none`, `soc`, `amount` |
| `<mode>_limit_soc` | number | `soc` | 5 to 100 % |
| `<mode>_limit_energy` | number | `amount` | 1 to 50 kWh, stored in Wh |

A PV minimum current of 1 to 5 A is not valid: values below 6 are rejected
with a message, except 0. The ranges follow openWB's own web interface; openWB
itself does not check the content of the template, so we must. The price range
of -1 to 1 €/kWh is ours. openWB also accepts vehicle IDs that do not exist and
any battery mode; only known ones are offered.

A change counts as done when openWB confirms it. Without an answer within 10 s
the action fails with a message.

### 7.4 Target charging plan

Path `cm.scheduled_charging.plans[0]` (see D2).

| Key | Platform | Field | Notes |
|---|---|---|---|
| `plan_active` | switch | `active` | |
| `plan_departure` | datetime | `time`, `frequency` | see below |
| `plan_limit` | select | `limit.selected` | `soc`, `amount` |
| `plan_target_soc` | number | `limit.soc_scheduled` | 5 to 100 % |
| `plan_surplus_soc` | number | `limit.soc_limit` | 5 to 100 %, SoC with surplus |
| `plan_energy` | number | `limit.amount` | kWh, stored in Wh |
| `plan_current` | number | `current` | 6 to 16/32 A |
| `plan_phases`, `plan_phases_pv` | select | `phases_to_use`, `phases_to_use_pv` | 0, 1, 3 |

**Departure:** `frequency.selected` is `once`, `daily` or `weekly`.
- Reading: `once` gives the date in `frequency.once` with `time`; `daily` the
  next occurrence; `weekly` the next selected day (`frequency.weekly`, seven
  flags from Monday). The value moves on by itself once it has passed.
- Writing: sets `once` with date and time in one publish. A time in the past is
  rejected. The weekly days stay untouched.
- Times are the openWB's local time; the same time zone is assumed.
- openWB keeps a daily or weekly departure for 20 more minutes after it has
  passed; the entity moves on at once.

### 7.5 Counter

Base `openWB/counter/<id>/`.

| Key | Platform | Topic | Notes |
|---|---|---|---|
| `power` | sensor | `get/power` | W, negative is export (confirmed) |
| `power_l1..3`, `current_l1..3`, `voltage_l1..3` | sensor | `get/powers`, `get/currents`, `get/voltages` | off |
| `frequency` | sensor | `get/frequency` | off |
| `imported_today`, `exported_today` | sensor | `get/daily_imported`, `get/daily_exported` | Wh |
| `imported_total`, `exported_total` | sensor | `get/imported`, `get/exported` | Wh |
| `problem` | binary sensor | `get/fault_state`, `get/fault_str` | |
| `error_message` | sensor (diagnostic) | `get/fault_str` | see 7.9 |
| `max_total_power` | number (config) | `config/max_total_power` | grid meter only |

**Maximum grid power** is the feature requested in issue 106 of the original
project. Write to `openWB/set/counter/<id>/config/max_total_power`, whole watts.
openWB accepts 0, but 0 is a limit of 0 W, not "no limit", so the entity starts
at 1000 W. openWB applies it only to the grid meter. It changes the
configuration permanently, so the README must say that an automation has to set
it back. It never replaces the fuse limits (`config/max_currents`), which this
integration does not touch.

### 7.6 Battery and inverter

| Device | Key | Platform | Topic |
|---|---|---|---|
| Battery | `soc`, `power` | sensor | `openWB/bat/<id>/get/soc`, `openWB/bat/<id>/get/power` |
| Battery | `charged_today`, `discharged_today` | sensor | `openWB/bat/<id>/get/daily_imported`, `openWB/bat/<id>/get/daily_exported` |
| Battery | `charged_total`, `discharged_total` | sensor | `openWB/bat/<id>/get/imported`, `openWB/bat/<id>/get/exported` |
| Battery | `problem` | binary sensor | `openWB/bat/<id>/get/fault_state` |
| Battery | `error_message` | sensor (diagnostic) | `openWB/bat/<id>/get/fault_str` |
| Inverter | `power` | sensor | `openWB/pv/<id>/get/power` |
| Inverter | `produced_today`, `produced_total` | sensor | `openWB/pv/<id>/get/daily_exported`, `openWB/pv/<id>/get/exported` |
| Inverter | `produced_month`, `produced_year` | sensor, off | `openWB/pv/<id>/get/monthly_exported`, `openWB/pv/<id>/get/yearly_exported` |
| Inverter | `problem` | binary sensor | `openWB/pv/<id>/get/fault_state` |
| Inverter | `error_message` | sensor (diagnostic) | `openWB/pv/<id>/get/fault_str` |

### 7.7 Consumer and vehicle

| Device | Key | Platform | Topic |
|---|---|---|---|
| Consumer | `power` | sensor | `openWB/consumer/<id>/get/power` |
| Consumer | `power_l1..3`, `current_l1..3`, `voltage_l1..3` | sensor, off | `openWB/consumer/<id>/get/powers`, `openWB/consumer/<id>/get/currents`, `openWB/consumer/<id>/get/voltages` |
| Consumer | `consumed_today`, `consumed_total` | sensor | `openWB/consumer/<id>/get/daily_imported`, `openWB/consumer/<id>/get/imported` |
| Consumer | `exported_total` | sensor, off | `openWB/consumer/<id>/get/exported` |
| Consumer | `active` | binary sensor | `openWB/consumer/<id>/get/charge_state`; true if a phase draws more than 0.15 A |
| Consumer | `status` | sensor | `openWB/consumer/<id>/get/state_str` |
| Consumer | `problem` | binary sensor | `openWB/consumer/<id>/get/fault_state` |
| Consumer | `error_message` | sensor (diagnostic) | `openWB/consumer/<id>/get/fault_str` |
| Vehicle | `soc`, `range` | sensor | `openWB/vehicle/<id>/get/soc`, `openWB/vehicle/<id>/get/range` |
| Vehicle | `odometer` | sensor, off | `openWB/vehicle/<id>/get/odometer`; `null` for most vehicle modules |
| Vehicle | `soc_updated` | sensor, off | `openWB/vehicle/<id>/get/soc_timestamp` |
| Vehicle | `problem` | binary sensor | `openWB/vehicle/<id>/get/fault_state` |
| Vehicle | `error_message` | sensor (diagnostic) | `openWB/vehicle/<id>/get/fault_str` |
| Vehicle | `update_soc` | button | writes `true` to `openWB/set/vehicle/<id>/get/force_soc_update` |
| Vehicle | `charge_template` | select | reads `openWB/vehicle/<id>/charge_template`, writes `openWB/set/vehicle/<id>/charge_template` |
| Vehicle | `manual_soc` | number | writes `openWB/set/vehicle/<id>/soc_module/calculated_soc_state/manual_soc` |

`manual_soc` exists only if the vehicle uses openWB's manual SoC module (`type`
is `manual` in `openWB/vehicle/<id>/soc_module/config`). openWB answers in
`openWB/vehicle/<id>/soc_module/calculated_soc_state` and resets the value after
using it. The lowest value is 1 %: openWB reacts at once only to values other than
0. `update_soc` needs the `full-access` role and waits for nothing. Consumers are
read-only in 2.4.0.

**`charge_template`** ("Ladeprofil") says which charge template a vehicle uses, for
good. The default vehicle 0 has it too. The options are the names in
`openWB/vehicle/template/charge_template/<id>` and follow openWB live; templates with
the same name or none get their ID. The value is the whole number of the template.
openWB accepts any number, so only an ID whose template openWB has sent on this
connection is written. Only the names are kept of these topics.

### 7.8 Topics used internally

| Topic | Use |
|---|---|
| `openWB/system/time` | Heartbeat, see section 4 |
| `openWB/system/serial_number`, `openWB/system/mac_address` | Identity, see section 5 |
| `openWB/system/security/user_management_active` | Whether a login is needed |
| `openWB/system/security/access/<area>` | What the openWB user may do, see section 4 |
| `openWB/counter/get/hierarchy` | Grid meter, elements to expect |
| `openWB/general/temporary_charge_templates_active` | See section 8 |
| `openWB/vehicle/<id>/charge_template` | ID of the template that a vehicle uses, see section 8 |
| `openWB/pv/config/configured`, `openWB/bat/config/configured` | Whether the totals exist |
| `openWB/optional/ep/configured`, `openWB/optional/forecast/configured` | Whether the price and the forecasts exist |

### 7.9 Values

- **Sign of PV power:** Home Assistant expects production as positive. openWB
  reports it as negative (confirmed). Change the sign; never use
  the absolute value, or standby consumption looks like production.
- **Battery power:** positive is charging, according to openWB's source.
- **`problem`:** on for a warning (1) and an error (2). The text comes from
  `get/fault_str` for every kind of element.
- **`error_message`:** the same text as a state of its own, shortened to 255 characters, for
  every kind of element. Without a problem it shows what openWB sends: "Kein Fehler.", or a remark
  that is no problem. So only `problem` tells whether there is one.
- **Vehicle SoC:** without a SoC module openWB sends 0 % without a time for the
  chargepoint's vehicle; that is "unknown". After three failed queries openWB
  itself reports 0 %, which cannot be told from a real value.
- **Range, charged range and odometer:** always km. openWB's setting `general/range_unit` can be `km` or
  `mi`, but openWB converts nothing: its vehicle modules deliver km, and the consumption is entered
  per 100 km. The setting is only a label, so using it here would make the values wrong. It is not
  read.
- **Electricity price:** a JSON object from the beginning of each time slot (seconds since 1970) to
  the price in €/Wh, `{}` if there is none. The length of a slot is not sent and depends on the
  provider, usually 15 minutes or an hour. A slot lasts until the next one begins; the last one is
  as long as the shortest one, or 15 minutes if no other is known. The entity changes by itself
  when a slot begins, and is unknown if no slot covers this moment. openWB itself takes the first
  entry, even if it begins later: when it has asked its provider in the middle of an hour, the
  current one can be missing. We keep that slot from the message before.
- **PV forecast:** in kWh, and 0 if openWB has no data yet. It is no meter, so it has no state
  class.
- Monthly and yearly PV yields are calculated by openWB from its own logs and
  need not match the meter's total.
- Empty or missing values make the entity "unknown", never 0.
- Energy totals use `total_increasing` and work in the Energy dashboard.

### 7.10 I/O device

openWB's Dimm- & Control-Kit and all other devices in openWB with inputs and outputs. **Display
only:** nothing about them is ever written. Base `openWB/io/states/<id>/`.

| Key | Platform | Topic | Notes |
|---|---|---|---|
| `digital_input` | binary sensor | `get/digital_input` | one for each input |
| `digital_output` | binary sensor | `get/digital_output` | one for each output |
| `analog_input` | sensor | `get/analog_input` | one for each input, off |
| `analog_output` | sensor | `get/analog_output` | one for each output, off |
| `problem` | binary sensor | `openWB/io/states/<id>/get/fault_state` | |
| `error_message` | sensor (diagnostic) | `openWB/io/states/<id>/get/fault_str` | |
| `consumption_limited` | binary sensor | IO actions, see below | |
| `consumption_limited_since` | sensor | IO actions, see below | |

- The names of the inputs and outputs, such as `DI1`, are the keys of
  `input`/`output` → `digital`/`analog` in `openWB/system/io/<id>/config` and part of
  the entity key: `digital_input_DI1`. Of this topic only `name`, `type`, `input` and
  `output` are kept; it also has the address of the device.
- Each topic with values is one JSON object, from the name of the input to true/false or a
  number. openWB leaves out a topic without any value.
- Analogue values have no unit: it depends on how the device is configured. Some devices use
  them for other numbers, for example a time. What is not a number is unknown.
- **Consumption limited:** openWB calls the reaction to an input an "IO action"
  (`openWB/io/action/<id>/config`; only `type` and `configuration` → `io_device` are kept).
  While it is active, `openWB/io/action/<id>/timestamp` has the time when it began, and
  `null` afterwards. The entities exist only if an action of the type `dimming`,
  `dimming_direct_control` or `ripple_control_receiver` belongs to the device. All three
  limit controllable consumers, also as a precaution when the device has a fault. That is why
  the name is "Consumption limited" and not "dimming". With several actions, one active
  one is enough, and the earliest time counts.
- Before an action was active for the first time, openWB sends no time. A missing right looks
  the same, so the state is unknown then.
- Left out: `stepwise_control`, because it limits generation and does not clear its time in
  every case, and `load_manager`, which has no time.

### 7.11 Updates of openWB

On the device of openWB.

| Key | Platform | Notes |
|---|---|---|
| `software` | update (config) | installs the newest version of the current channel |
| `search_updates` | switch (config) | search once a day; the setup asks for the first state, on by default. Stored in Home Assistant |
| `search_updates` | button (config) | search now |

| Topic | Content |
|---|---|
| `openWB/system/current_branch` | The channel: `Release`, `Beta` or a branch such as `master` |
| `openWB/system/current_commit` | What is installed, e.g. `2026-12-02 15:36:29 +0100 [abc123def]` |
| `openWB/system/current_branch_commit` | The newest one of the channel |
| `openWB/system/available_branches` | Per channel: `commit` and `tags`, whose keys are the versions. Only for users with `system-configuration-access` |
| `openWB/system/update_in_progress`, `openWB/system/boot_done` | What openWB is doing |

**Is there an update?** If the two commits differ. openWB shortens their numbers, so
one may be the beginning of the other. The version numbers are only names: installed
is `openWB/system/version`; the newest is the highest one in `tags` of the current
channel, ordered as openWB does it (beta, release candidate, version, patch). The
date of the newest commit is shown instead if there is no such number: on a branch,
without the right to read the list, or if the list belongs to another commit. A
version older than the installed one is not offered; without a number, the dates of the
two commits decide that. If a commit is unknown, so is
the state.

**Commands.** openWB executes an order that arrives below
`openWB/set/command/<sender>/todo/<name>` as `{"command": "<name>", "data": {}}`.
With user management the last level of the topic decides who may send it and must be
the same as in the payload; without, it does not matter. So this one form always
works. Our sender is `openwb2`. **Only `systemFetchVersions` and `systemUpdate` with
empty `data` are possible.** openWB has many more, among them restarting, switching
off, sending debug data and installing another branch; `commands.py` refuses them.
openWB leaves two short messages for the sender on its broker after each command and
removes them when it boots.

**Searching.** openWB looks for new versions only while booting and on command. It
then sends `current_branch_commit` again, changed or not; a value that is not a
stored one is therefore the answer. If openWB has no internet, it answers all the
same. The daily search is 20 to 28 hours after the last one, the first within a
day. The time is stored, so a restart of Home Assistant changes nothing. If openWB is
away, the search waits for it. A failed one is no error in the log; for a refused one
see section 4.

The search is possible at any time, also while a vehicle is plugged in or charges.

**Announcing.** An update that is found while any chargepoint charges is held back, and the
entity shows it once nothing charges. One that was shown before stays while charging begins and
ends, so notifications are not sent again; if something even newer is found meanwhile, the
entity keeps showing the earlier one until charging ends. What was announced is stored: the
commit, the version shown, and the commit installed at that time, because it is void once
another one is installed. After a start or a reconnect, a new update waits until all chargepoints
have said whether they charge, for 5 minutes at most. One that never says so counts as not
charging then, but only for this.

**Installing.** Impossible while any chargepoint charges: the entity then has no install
feature, so its button disappears, and the release notes and the attribute `release_summary` say
why. A call that comes anyway is refused. It is also refused while a chargepoint does not say
whether it charges (including those in the hierarchy that the user may not read), while an
update runs, and without an update. Charging is checked once more right before the command is
sent. If it begins after that, nothing can be done from outside. openWB then:

1. sends `update_in_progress` = true. Without that within 60 s, the action fails.
2. may make a backup in the cloud, and installs the new version.
3. After a failure it sends `update_in_progress` = false, and nothing else happens.
   Before the restart it sends `boot_done` = false first.
4. boots, sends the new commit and then `boot_done` = true.

Success needs openWB to be back with another commit that is the expected or the now
newest one. With the old commit it is a failure. After 45 minutes the action fails
too. Meanwhile the entity stays available, and a refused login does not ask for a new
password. The installation is stored: after a restart of Home Assistant it is still
watched, and a repair notice tells of a failure.

The dialog advises a backup in openWB and tells whether this integration was tested
with the new version. It has no link to openWB's web page: the address is that of the
broker, and nobody can tell for sure that it is openWB's own.

openWB documents none of this for use over MQTT. It follows its source. The search
was tried on a real openWB 2.4.0, which answered within seconds; an installation was not.

## 8. Writing the charge template

openWB takes the charge template only as one complete JSON document. Two quick
changes could therefore overwrite each other, so one manager per chargepoint
handles all writes:

1. It keeps the last template received from openWB. Entities show only this
   confirmed state.
2. A change is applied to a copy that includes all changes not yet confirmed,
   and the complete document is published.
3. When openWB publishes the template, confirmed changes are dropped and the
   rest are applied on top again. Nothing is republished at that point.
4. A change not confirmed within 10 s is dropped, with a warning in the log.
5. Several fields can be changed in one publish (needed for the departure).
6. Fields we do not know are passed through unchanged, so newer openWB versions
   lose nothing.
7. If a path does not exist, nothing is sent and the user gets an error.

A change of the vehicle or of the template ID drops all unconfirmed changes, so
they never end up in another vehicle's template. After a change of the vehicle,
new changes wait until its template arrives, for 10 s at most, and fail if the
vehicle changes again meanwhile. Sometimes openWB sends the template before the
vehicle. That counts only if this template is the one assigned to the new
vehicle. Changes are not refused in general when the IDs differ, because the
vehicle being charged can differ from the configured one.

**Another template for the same vehicle** (`charge_template` in 7.7, or in openWB):
openWB sends the new ID at once, but replaces the template of the chargepoints only in
its next control loop, 10 s later by default and up to 60 s. In between, the old
template is still there, and a permanent change would be stored in it. So with the new ID all
unconfirmed changes of the chargepoints with this vehicle are dropped, and new ones
wait for the template with the new ID. After 20 s they fail, and so do all further ones
until it has arrived. While Home Assistant itself changes the ID, it sends no
template.

openWB stores a permanent change under the ID inside the document. If someone
changes the vehicle in openWB at the very moment a change is on its way, it can
still reach the new vehicle; this cannot be prevented from outside.

**Permanent or temporary:** `openWB/general/temporary_charge_templates_active`
decides this. If it is off, openWB also stores each change in the shared
charge template and applies it to other chargepoints using it. The README must
explain this.

## 9. Quality

Self-assessed in `quality_scale.yaml`, since custom integrations are not graded
officially and hassfest does not check the file for them. **2.4.0:** Silver, plus the Gold rules that are cheap from the
start: devices, dynamic and stale devices, translations (entities, icons,
errors), diagnostics, reconfigure, repair notices, categories. **Later:** the
remaining Gold documentation rules, then Platinum (strict typing is on from the
first commit). `discovery` and `discovery-update-info` are met with DHCP (section 5.1),
because openWB announces no service. An address is updated only under the conditions named there.

Diagnostics remove host, credentials, serial number, MAC and IP address, RFID tags and
the names of vehicles and charge templates.

They tell how many elements of each kind are added, declined and new, and which of the areas that matter to us are allowed (section 4), the MQTT
version, the last ten failed commands (our own name of the command, reason and time)
and how the search for updates and the last installation went, also whether an update is held
back. They never contain
values, topics, names or IDs of the commands.

**Tests**
- Over 95 % coverage per module; the setup flow at 100 %.
- Every text exists in English and German.
- Unique IDs are compared with a stored list; a change fails the test.
- Charge template: quick changes, late confirmation, timeout, unknown fields.
- A weekly job (`scripts/check_topics.py`) compares our topics with the list that
  openWB core forwards to the outside and back (section 12), as it is on its
  `master` branch, and fails if one is no longer on it.
- A live check, run by hand, reads all topics from a real openWB and compares
  them with this specification. It never writes.
- The simulated openWB covers setup, new and removed devices, reconnect, and a
  bridged broker with another prefix and with missing topics.

**Merge gate on `main`:** ruff, mypy (strict), pytest with coverage, hassfest,
Marketplace validation. Direct pushes are blocked. GitHub Actions are pinned.

## 10. Repository

```
custom_components/openwb2/   integration, with brand/ for the icon
tests/
dev/                         sandbox with a simulated openWB
docs/llm-setup.md            setup guide written for an LLM
docs/live-tests.md           tests with a real openWB, started by hand
docs/live-write-test.md      the one of them that changes settings
docs/maintainer.md           GitHub settings and releases
scripts/                     checks used in CI and by hand
.claude/skills/              adapted Home Assistant guidelines (Apache 2.0)
.claude/UPSTREAM.md          where they come from and how to update them
hacs.json  Makefile  AGENTS.md  CLAUDE.md  README.md  CHANGELOG.md  LICENSE  LICENSES/Apache-2.0.txt
```

**Distribution:** Home Assistant's Marketplace (from 2026.11) as a custom
repository; by hand with 2026.10. The Marketplace reads `hacs.json`, so the file
keeps this name.

**README:** unofficial notice with a link to the disclaimer; five steps to the first value on
a dashboard; what has been tested; what it does; setup, with the hint to let an LLM
with the community `ha-mcp` server help; Home Assistant's built-in MCP server as
a help for checking values of exposed entities; manual steps; entity list with
the German openWB terms; examples; limits; troubleshooting; removal; thanks to
the author of the original `openwb2mqtt` as inspiration.

**Disclaimer:** the README has the complete text, which the owner has decided. It says that the
project is private and unofficial, that it changes settings of a device that switches high
currents and can start updates on it, that it is no safety device, and excludes liability as far
as the law permits.

**`docs/llm-setup.md`:** look up entities instead of guessing IDs, because they
depend on the system language; never ask for passwords in the chat; ask before
changing anything on the openWB; how to confirm that setup worked.

## 11. Milestones

| | Content | Done when |
|---|---|---|
| M1 | Repository, licence, guidelines, CI, merge gate | An empty integration passes all checks |
| M2 | Connection, setup flow, devices | Simulated openWB shows all devices, reconnect works |
| M3 | All sensors, translations, diagnostics | Values match a real openWB 2.4, read-only |
| M4 | Controls, charge template, plan, maximum grid power | Each control confirmed on a real openWB, with backup and restore |
| M5 | README, LLM guide, icon | Someone new can set it up with the guide alone |
| M6 | Alpha and beta, then 2.4.0 | Two weeks of daily use without errors |

Live tests write to the wallbox only after the owner agrees for that test.

**Access for live tests:** directly on the openWB (case A) with a separate
openWB user. Case B is tested with the simulated openWB. Only the
maintainer enters passwords.

**Local first:** the repository stays local until the maintainer creates it on
GitHub. The merge gate becomes active with the first push.

## 12. Behaviour of openWB 2.4.0

This section describes openWB in general. It must never contain details of a
particular installation, and neither may any other file, test or commit
message.

| Point | Result | Checked |
|---|---|---|
| Sign of the power values | Grid: negative is export. PV: negative is production | in operation |
| Sign of battery power | Positive is charging | source |
| Serial number and MAC address | Readable without a login | in operation |
| Certificate | Self-signed, issued for the host name only. Fetching it first and trusting only that one works; no client certificate needed | in operation |
| Anonymous client with user management | Connects, but gets only a few topics (section 4) | in operation |
| Separate openWB user | Gets the topics of this specification with the rights in section 4 | in operation, except battery and consumer |
| Deleted element | An empty payload is published for each topic | source |
| `max_total_power` without a restart | Taken over immediately when the topic arrives | source; test in M4 |

**Only some topics leave the openWB.** openWB has an internal broker and
forwards a fixed list to the outside
(`data/config/mosquitto/local/openwb_local.conf`). `control_parameter/...` is
not on it, although it is in the source, so it cannot be used. That includes the
reason for a power limit (`control_parameter/limit`). New topics must
be checked against that list.

Batteries and consumers are tested with the simulated openWB only.
