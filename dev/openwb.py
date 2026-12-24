"""A simulated openWB 2.4: which topics it has and how it reacts to writes.

All names, numbers and identifiers are made up. This module knows nothing about
MQTT; it only calls a function for each topic it publishes. The topics are those
in SPEC.md, section 7, written from that description.
"""

from collections.abc import Callable, Collection
import copy
import json
import time
from typing import Any, TypeIs

from custom_components.openwb2.connection import topic_matches

SERIAL_NUMBER = "sim00001"
MAC_ADDRESS = "00:00:5e:00:53:01"  # reserved for documentation

IP_ADDRESS = "192.0.2.10"  # reserved for documentation

# What openWB sends to a client without a login while user management is active
ANONYMOUS_TOPICS = (
    "system/version",
    "system/time",
    "system/serial_number",
    "system/mac_address",
    "system/ip_address",
    "system/security/user_management_active",
    "system/current_branch",
    "system/current_commit",
    "system/current_branch_commit",
    "system/update_in_progress",
    "system/boot_done",
    "counter/get/hierarchy",
    "vehicle/+/name",
    "vehicle/+/color",
)

# The areas of the settings that matter here. openWB says so to everyone who has the
# right to use them, and to all without user management.
AREAS = (
    "ActiveBatControlConfiguration",
    "IoConfiguration",
    "LoadManagementConfiguration",
    "Support",
    "SystemConfiguration",
    "VehicleConfiguration",
)

# Kind in the hierarchy -> branch of the topics
BRANCHES = {
    "cp": "chargepoint",
    "counter": "counter",
    "bat": "bat",
    "inverter": "pv",
    "consumer": "consumer",
}
# Component types can be longer than the kind.
COMPONENT_TYPES = {
    "counter": "counter_simulated",
    "bat": "bat",
    "inverter": "inverter_simulated",
}
CHARGE_MODES = (
    "instant_charging",
    "pv_charging",
    "eco_charging",
    "scheduled_charging",
    "stop",
)
# The inputs and outputs of the kinds of I/O devices
IO_DEVICES: dict[str, dict[str, dict[str, dict[str, Any]]]] = {
    "dimm_kit": {
        "input": {
            "analog": {f"AI{number}": None for number in range(1, 9)},
            "digital": {f"DI{number}": False for number in range(1, 9)},
        },
        "output": {
            "analog": {},
            "digital": {f"DO{number}": False for number in range(1, 9)},
        },
    },
    "add_on": {
        "input": {"analog": {}, "digital": {"RSE1": False, "RSE2": False}},
        "output": {"analog": {}, "digital": {"LED1": False}},
    },
    # Receives its values over MQTT; it has no digital ones.
    "load_manager": {
        "input": {"analog": {"MAX_POWER": None, "MAX_CURRENT": None}},
        "output": {"analog": {}},
    },
}
TEMPLATES = "vehicle/template/charge_template"
BATTERY_MODES = ("ev_mode", "bat_mode", "min_soc_bat_mode")


def charge_template(template_id: int, name: str) -> dict[str, Any]:
    """Return a charge template with one target charging plan."""
    limit = {"selected": "none", "amount": 10000, "soc": 80}
    return {
        "id": template_id,
        "name": name,
        "load_default": False,
        "time_charging": {"active": False, "plans": []},
        "chargemode": {
            "selected": "pv_charging",
            "instant_charging": {
                "current": 16,
                "dc_current": 145,
                "limit": dict(limit),
                "phases_to_use": 3,
            },
            "pv_charging": {
                "dc_min_current": 145,
                "dc_min_soc_current": 145,
                "limit": dict(limit),
                "min_current": 0,
                "min_soc_current": 10,
                "min_soc": 0,
                "phases_to_use": 0,
                "phases_to_use_min_soc": 3,
            },
            "eco_charging": {
                "current": 10,
                "dc_current": 145,
                "limit": dict(limit),
                "max_price": 0.0002,
                "phases_to_use": 3,
            },
            "scheduled_charging": {
                "plans": [
                    {
                        "active": False,
                        "bidi_charging_enabled": False,
                        "bidi_power": 10000,
                        "current": 14,
                        "dc_current": 145,
                        "et_active": False,
                        "frequency": {
                            "selected": "weekly",
                            "once": "2027-01-01",
                            "weekly": [True] * 5 + [False] * 2,
                        },
                        "id": 0,
                        "name": "Example plan",
                        "limit": {
                            "selected": "soc",
                            "amount": 10000,
                            "soc_limit": 90,
                            "soc_scheduled": 80,
                        },
                        "phases_to_use": 0,
                        "phases_to_use_pv": 0,
                        "time": "07:00",
                    }
                ]
            },
        },
    }


def example_prices() -> dict[str, float]:
    """Return the price in €/Wh of each hour from now on, by the time it begins."""
    hour = int(time.time()) // 3600 * 3600
    return {str(hour + index * 3600): 0.000285 for index in range(24)}


class SimulatedOpenWB:
    """Holds the state of an openWB and publishes every change."""

    def __init__(
        self,
        publish: Callable[[str, str], None],
        *,
        prefix: str = "openWB",
        missing: Collection[str] = (),
        user_management: bool = False,
        version: str = "2.4.0",
        serial_number: str | None = SERIAL_NUMBER,
        mac_address: str = MAC_ADDRESS,
        slow: bool = False,
    ) -> None:
        """Create an openWB with one element of each kind.

        ``publish`` gets the complete topic and the payload; everything is meant
        to be retained. ``missing`` lists topics (relative, wildcards allowed)
        that are not published, like behind a bridge that leaves them out. A ``slow``
        one does only with the next tick what a real one does in its control loop.
        """
        self._publish = publish
        self._prefix = prefix
        self._missing = tuple(missing)
        self.slow = slow
        self.values: dict[str, Any] = {}
        # Topics written to us, including those that were ignored
        self.writes: list[tuple[str, str]] = []
        self._next_id = 0
        self._next_vehicle = 0
        self._next_template = 0
        self._next_io_device = 0
        self._next_io_action = 0
        # The newest commit in the internet, unknown to openWB until it looks
        self._remote: dict[str, Any] = {}
        # Whether an update is going to fail, as without a connection to the internet
        self.update_fails = False
        # How many more ticks a slow openWB needs for each step of an update
        self._update_ticks = 0

        values: dict[str, Any] = {
            "system/version": version,
            "system/serial_number": serial_number,
            "system/mac_address": mac_address,
            "system/ip_address": IP_ADDRESS,
            "system/security/user_management_active": user_management,
            **{f"system/security/access/{area}": True for area in AREAS},
            "system/current_branch": "Release",
            "system/update_in_progress": False,
            "system/boot_done": True,
            "general/temporary_charge_templates_active": True,
            "general/chargemode_config/bat/mode": "ev_mode",
            "general/chargemode_config/bat/min_soc": 20,
            "general/chargemode_config/bat/max_soc": 80,
            "general/chargemode_config/bat/power_reserve": 2000,
            "general/chargemode_config/bat/power_reserve_active": False,
            "counter/get/hierarchy": [],
            "counter/set/home_consumption": 420,
            "counter/set/daily_yield_home_consumption": 5100,
            "chargepoint/get/power": 6900,
            "chargepoint/get/imported": 1500000,
            "pv/config/configured": True,
            "pv/get/power": -3200,
            "pv/get/daily_exported": 9800,
            "pv/get/monthly_exported": 210000,
            "pv/get/yearly_exported": 5100000,
            "pv/get/exported": 7400000,
            "bat/config/configured": True,
            "bat/get/power": 800,
            "bat/get/soc": 63,
            "bat/get/daily_imported": 3000,
            "bat/get/daily_exported": 1200,
            "optional/ep/configured": True,
            "optional/ep/get/prices": example_prices(),
            "optional/forecast/configured": True,
            "optional/forecast/get/today_kwh": 18.4,
            "optional/forecast/get/tomorrow_kwh": 23.75,
        }
        for topic, value in values.items():
            self._set(topic, value)
        self.release(version)
        self._set("system/current_commit", self._remote["commit"])
        self.fetch_versions()
        self.tick()

        self.add_vehicle("Example car")
        self.add_vehicle("Second car")
        grid = self.add("counter", "Example grid meter")
        for kind, name in (
            ("cp", "Example chargepoint"),
            ("counter", "Example house meter"),
            ("inverter", "Example roof"),
            ("bat", "Example battery"),
            ("consumer", "Example heat pump"),
        ):
            self.add(kind, name, parent=grid)
        action = self.add_io_action(self.add_io_device("Example I/O device"))
        self.set_io_action(action, active=False)

    # Publishing

    def _set(self, topic: str, value: object) -> None:
        self.values[topic] = value
        self._send(topic, json.dumps(value))

    def _clear(self, topic: str) -> None:
        del self.values[topic]
        self._send(topic, "")

    def _send(self, topic: str, payload: str) -> None:
        if not any(topic_matches(missing, topic) for missing in self._missing):
            self._publish(f"{self._prefix}/{topic}", payload)

    def publish_all(self) -> None:
        """Publish everything again, as after a restart."""
        self.tick()
        for topic, value in self.values.items():
            self._send(topic, json.dumps(value))

    def tick(self) -> None:
        """Publish the time. A real openWB does so every 10 seconds."""
        if self._update_ticks:
            self._update_ticks -= 1
            if self._update_ticks == 3:
                self.begin_restart()
            elif not self._update_ticks:
                self.finish_restart()
        if self.values["system/boot_done"]:
            self._set("system/time", time.time())
            self._control()

    # Updates

    def release(self, version: str, *, branch: str = "Release") -> None:
        """Publish a new version in the internet. openWB does not know it yet."""
        number = len(self._remote.get("tags", ())) + 1
        self._remote = {
            "branch": branch,
            "version": version,
            "commit": f"2026-11-{number:02} 12:00:00 +0100 [{number:03}abcdef]",
            "tags": [*self._remote.get("tags", ()), version],
        }

    def fetch_versions(self) -> None:
        """Look for versions, as openWB does after booting and when asked to."""
        remote = self._remote
        # The real one does not sort them, and has other branches too.
        tags = {tag: f"{tag}: Example" for tag in reversed(remote["tags"])}
        self._set(
            "system/available_branches",
            {
                "master": {
                    "commit": remote["commit"],
                    "tags": {**tags, "*HEAD*": "Aktuellster Stand"},
                },
                "Release": {"commit": remote["commit"], "tags": tags},
                "Beta": {"commit": remote["commit"], "tags": tags},
            },
        )
        self._set("system/current_branch", remote["branch"])
        self._set("system/current_branch_commit", remote["commit"])

    def begin_restart(self) -> None:
        """End the first half of an update: the new version is there, openWB boots."""
        if self.update_fails:
            self._update_ticks = 0
            self._set("system/update_in_progress", False)
            return
        self._set("system/boot_done", False)
        self._set("system/update_in_progress", False)

    def finish_restart(self) -> None:
        """Come back after a restart, with the version that was installed."""
        self._set("system/current_commit", self._remote["commit"])
        self.fetch_versions()
        self._set("system/version", self._remote["version"])
        self._set("system/boot_done", True)

    def _command(self, name: str, content: object) -> None:
        """Execute one of the orders of openWB's web interface."""
        if content != {"command": name, "data": {}}:
            return
        if name == "systemFetchVersions":
            self.fetch_versions()
        elif name == "systemUpdate":
            self._set("system/update_in_progress", True)
            if self.slow:
                self._update_ticks = 6

    def _control(self) -> None:
        """Give each chargepoint the template that its vehicle uses."""
        for topic, config in list(self.values.items()):
            if topic_matches("chargepoint/+/config", topic):
                chargepoint = int(topic.split("/")[1])
                template = self.values.get(f"vehicle/{config['ev']}/charge_template")
                current = self.values.get(
                    f"chargepoint/{chargepoint}/set/charge_template"
                )
                content = self.values.get(f"{TEMPLATES}/{template}")
                if current and content and current["id"] != template:
                    self._set_template(chargepoint, copy.deepcopy(content))

    # Elements

    def add(self, kind: str, name: str, *, parent: int | None = None) -> int:
        """Add an element (see BRANCHES) and return its ID."""
        self._next_id += 1
        element = self._next_id
        self._set_all(f"{BRANCHES[kind]}/{element}", _element_values(kind))
        if kind == "cp":
            self._add_chargepoint(element, name)
        elif kind == "consumer":
            self._set(
                f"consumer/{element}/module",
                {"id": element, "name": name, "type": "simulated", "vendor": "example"},
            )
        else:
            self._set(
                f"system/device/{element}/component/{element}/config",
                {
                    "id": element,
                    "name": name,
                    "type": COMPONENT_TYPES[kind],
                    "configuration": {},
                },
            )
        node = {"id": element, "type": kind, "children": []}
        hierarchy = copy.deepcopy(self.values["counter/get/hierarchy"])
        siblings = next(
            (other["children"] for other in hierarchy if other["id"] == parent),
            hierarchy,
        )
        siblings.append(node)
        self._set("counter/get/hierarchy", hierarchy)
        return element

    def remove(self, element: int) -> None:
        """Delete an element: openWB clears all its topics."""

        def without(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                {**node, "children": without(node["children"])}
                for node in nodes
                if node["id"] != element
            ]

        branches = {branch for kind, branch in BRANCHES.items()}
        for topic in list(self.values):
            parts = topic.split("/")
            if (parts[0] in branches and parts[1] == str(element)) or topic_matches(
                f"system/device/+/component/{element}/config", topic
            ):
                self._clear(topic)
        self._set(
            "counter/get/hierarchy", without(self.values["counter/get/hierarchy"])
        )

    def rename(self, element: int, name: str) -> None:
        """Change the name of an element."""
        for topic in (
            f"chargepoint/{element}/config",
            f"consumer/{element}/module",
            f"system/device/{element}/component/{element}/config",
        ):
            if topic in self.values:
                self._set(topic, {**self.values[topic], "name": name})

    def add_vehicle(self, name: str) -> int:
        """Add a vehicle with its own charge template and return its ID."""
        vehicle = self._next_vehicle
        self._next_vehicle += 1
        template = self.add_template(f"Example profile {self._next_template}")
        manual = vehicle == 0
        self._set_all(
            f"vehicle/{vehicle}",
            {
                "charge_template": template,
                "soc_module/config": {
                    "name": "Example SoC module",
                    "type": "manual" if manual else "simulated",
                    "configuration": {},
                },
                "soc_module/calculated_soc_state": {
                    "last_imported": 0,
                    "manual_soc": None,
                },
                "get/soc": 50,
                "get/range": 210,
                # Many vehicle modules do not know it.
                "get/odometer": 45210 if manual else None,
                "get/soc_timestamp": time.time(),
                "get/force_soc_update": False,
                "get/fault_state": 0,
                "get/fault_str": "Kein Fehler.",
            },
        )
        self._set(f"vehicle/{vehicle}/name", name)
        return vehicle

    def remove_vehicle(self, vehicle: int) -> None:
        """Delete a vehicle."""
        for topic in list(self.values):
            if topic.startswith(f"vehicle/{vehicle}/"):
                self._clear(topic)

    def add_template(self, name: str) -> int:
        """Add a charge template and return its ID."""
        template = self._next_template
        self._next_template += 1
        self._set(f"{TEMPLATES}/{template}", charge_template(template, name))
        return template

    def rename_template(self, template: int, name: str) -> None:
        """Change the name of a charge template."""
        topic = f"{TEMPLATES}/{template}"
        self._set(topic, {**self.values[topic], "name": name})

    def remove_template(self, template: int) -> None:
        """Delete a charge template. Vehicles that used it get the first one."""
        self._clear(f"{TEMPLATES}/{template}")
        for topic, assigned in list(self.values.items()):
            if topic_matches("vehicle/+/charge_template", topic) and (
                assigned == template
            ):
                self.assign_template(int(topic.split("/")[1]), 0)

    def assign_template(self, vehicle: int, template: int) -> None:
        """Give a vehicle another charge template, also where it is plugged in."""
        self._set(f"vehicle/{vehicle}/charge_template", template)
        if not self.slow:
            self._control()

    def add_io_device(self, name: str, kind: str = "dimm_kit") -> int:
        """Add a device with inputs and outputs (see IO_DEVICES) and return its ID."""
        device = self._next_io_device
        self._next_io_device += 1
        pins = copy.deepcopy(IO_DEVICES[kind])
        self._set(
            f"system/io/{device}/config",
            {
                "id": device,
                "name": name,
                "type": kind,
                "configuration": {
                    "host": "192.0.2.50",
                    "port": 8899,
                    "modbus_id": 1,
                },
                **pins,
            },
        )
        self._set_all(
            f"io/states/{device}/get",
            {"fault_state": 0, "fault_str": "Kein Fehler."},
        )
        # openWB sends each kind only if there is something in it.
        for direction, kinds in pins.items():
            for name_, values in kinds.items():
                if values:
                    self._set(
                        f"io/states/{device}/get/{name_}_{direction}",
                        {
                            pin: 2500 if name_ == "analog" else value
                            for pin, value in values.items()
                        },
                    )
        return device

    def rename_io_device(self, device: int, name: str) -> None:
        """Change the name of an I/O device."""
        topic = f"system/io/{device}/config"
        self._set(topic, {**self.values[topic], "name": name})

    def remove_io_device(self, device: int) -> None:
        """Delete an I/O device. Its actions stay."""
        for topic in list(self.values):
            if topic.startswith((f"system/io/{device}/", f"io/states/{device}/")):
                self._clear(topic)

    def set_pin(self, device: int, kind: str, pin: str, value: object) -> None:
        """Change an input or output, e.g. kind ``digital_input`` and pin ``DI1``."""
        topic = f"io/states/{device}/get/{kind}"
        self._set(topic, {**self.values[topic], pin: value})

    def add_io_action(self, device: int | None, kind: str = "dimming") -> int:
        """Add a reaction to the inputs of an I/O device and return its ID.

        The real one has no time for it until it was active for the first time.
        """
        action = self._next_io_action
        self._next_io_action += 1
        self._set(
            f"io/action/{action}/config",
            {
                "id": action,
                "name": "Example action",
                "type": kind,
                "group": "generator_systems"
                if kind == "stepwise_control"
                else "controllable_consumers",
                "configuration": {
                    "io_device": device,
                    "input_pattern": [{"value": True, "matrix": {"DI1": True}}],
                    "devices": [{"type": "cp", "id": 2}],
                },
            },
        )
        return action

    def set_io_action(self, action: int, *, active: bool) -> None:
        """Let an action begin or end."""
        self._set(f"io/action/{action}/timestamp", time.time() if active else None)

    def remove_io_action(self, action: int) -> None:
        """Delete an action."""
        for topic in list(self.values):
            if topic.startswith(f"io/action/{action}/"):
                self._clear(topic)

    def charge(self, chargepoint: int, *, charging: bool) -> None:
        """Let a chargepoint begin or stop charging."""
        self._set(f"chargepoint/{chargepoint}/get/charge_state", charging)

    def _set_all(self, base: str, values: dict[str, Any]) -> None:
        for topic, value in values.items():
            self._set(f"{base}/{topic}", value)

    def _add_chargepoint(self, chargepoint: int, name: str) -> None:
        self._set(
            f"chargepoint/{chargepoint}/config",
            {"id": chargepoint, "name": name, "type": "simulated", "ev": 0},
        )
        self._assign_vehicle(chargepoint, 0)

    def _assign_vehicle(self, chargepoint: int, vehicle: int) -> None:
        """Select a vehicle, which brings its charge template with it."""
        base = f"chargepoint/{chargepoint}"
        template = self.values[f"vehicle/{vehicle}/charge_template"]
        content = copy.deepcopy(self.values[f"{TEMPLATES}/{template}"])
        self._set(f"{base}/config", {**self.values[f"{base}/config"], "ev": vehicle})
        self._set(
            f"{base}/get/connected_vehicle/info",
            {"id": vehicle, "name": self.values.get(f"vehicle/{vehicle}/name")},
        )
        self._set(
            f"{base}/get/connected_vehicle/soc",
            {
                "fault_state": 0,
                "fault_str": "Kein Fehler.",
                "range": self.values[f"vehicle/{vehicle}/get/range"],
                "range_charged": 0,
                "range_unit": "km",
                "soc": self.values[f"vehicle/{vehicle}/get/soc"],
                "timestamp": self.values[f"vehicle/{vehicle}/get/soc_timestamp"],
            },
        )
        self._set_template(chargepoint, content)

    def _set_template(self, chargepoint: int, template: dict[str, Any]) -> None:
        base = f"chargepoint/{chargepoint}"
        self._set(f"{base}/set/charge_template", template)
        self._set(
            f"{base}/get/connected_vehicle/config",
            {
                "charge_template": template["id"],
                "chargemode": template["chargemode"]["selected"],
                "current_plan": None,
                "time_charging_in_use": False,
            },
        )

    # Writes

    def write(self, topic: str, payload: str) -> None:
        """React to a message below ``<prefix>/set/``.

        Like the real one, it ignores what it does not accept without an answer.
        """
        relative = topic.removeprefix(f"{self._prefix}/set/")
        self.writes.append((relative, payload))
        try:
            value = json.loads(payload)
        except ValueError:
            return
        match relative.split("/"):
            case ["chargepoint", chargepoint, *rest] if self._exists(
                f"chargepoint/{chargepoint}/config"
            ):
                self._write_chargepoint(int(chargepoint), "/".join(rest), value)
            case ["counter", counter, "config", "max_total_power"] if self._exists(
                f"counter/{counter}/config/max_total_power"
            ):
                if _is_int(value) and value >= 0:
                    self._set(relative, value)
            case ["general", "chargemode_config", "bat", "mode"]:
                if value in BATTERY_MODES:
                    self._set(relative, value)
            case ["general", "chargemode_config", "bat", "min_soc" | "max_soc"]:
                if _is_int(value) and 0 <= value <= 100:
                    self._set(relative, value)
            case ["general", "chargemode_config", "bat", "power_reserve"]:
                if (_is_int(value) or isinstance(value, float)) and value >= 0:
                    self._set(relative, value)
            case ["general", "chargemode_config", "bat", "power_reserve_active"]:
                if isinstance(value, bool):
                    self._set(relative, value)
            case ["command", _, "todo", command]:
                self._command(command, value)
            case ["vehicle", vehicle, *rest] if self._exists(f"vehicle/{vehicle}/name"):
                self._write_vehicle(f"vehicle/{vehicle}", "/".join(rest), value)

    def _exists(self, topic: str) -> bool:
        return topic in self.values

    def _write_chargepoint(self, chargepoint: int, topic: str, value: object) -> None:
        if topic == "set/manual_lock" and isinstance(value, bool):
            self._set(f"chargepoint/{chargepoint}/{topic}", value)
        elif (
            topic == "config/ev"
            and _is_int(value)
            and self._exists(f"vehicle/{value}/name")
        ):
            self._assign_vehicle(chargepoint, value)
        elif topic == "set/charge_template" and isinstance(value, dict):
            chargepoints = {chargepoint}
            if not self.values["general/temporary_charge_templates_active"]:
                # The change is permanent and applies to all who use the template.
                template = value["id"]
                self._set(f"{TEMPLATES}/{template}", value)
                chargepoints.update(
                    int(topic.split("/")[1])
                    for topic, other in list(self.values.items())
                    if topic_matches("chargepoint/+/set/charge_template", topic)
                    and other["id"] == template
                )
            for number in sorted(chargepoints):
                self._set_template(number, copy.deepcopy(value))

    def _write_vehicle(self, base: str, topic: str, value: object) -> None:
        if topic == "get/force_soc_update" and value is True:
            self._set(f"{base}/get/force_soc_update", True)
            self._set(f"{base}/get/soc_timestamp", time.time())
            self._set(f"{base}/get/force_soc_update", False)
        elif topic == "charge_template" and _is_int(value) and value >= 0:
            # Like the real one, it does not check whether the template exists.
            self.assign_template(int(base.split("/")[1]), value)
        elif (
            topic == "soc_module/calculated_soc_state/manual_soc"
            and isinstance(value, (int, float))
            and 0 <= value <= 100
        ):
            state = f"{base}/soc_module/calculated_soc_state"
            self._set(state, {**self.values[state], "manual_soc": value})
            if value:
                # It is used once. The real one uses 0 only much later.
                self._set(f"{base}/get/soc", value)
                self._set(state, {**self.values[state], "manual_soc": None})


def _is_int(value: object) -> TypeIs[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _element_values(kind: str) -> dict[str, Any]:
    """Return the values of a new element, relative to its topic."""
    fault = {"get/fault_state": 0, "get/fault_str": "Kein Fehler."}
    phases = {
        "get/powers": [100.0, 110.0, 120.0],
        "get/currents": [0.4, 0.5, 0.5],
        "get/voltages": [230.0, 231.0, 229.0],
    }
    match kind:
        case "cp":
            return {
                **fault,
                "get/power": 6900,
                "get/powers": [2290.0, 2310.0, 2300.0],
                "get/currents": [9.9, 10.1, 10.0],
                "get/voltages": [230.0, 231.0, 229.0],
                "get/daily_imported": 4200,
                "get/imported": 1500000,
                "get/daily_exported": 300,
                "get/exported": 12000,
                "get/frequency": 50.01,
                "get/phases_in_use": 3,
                "get/state_str": "Example status",
                "get/rfid": None,
                "set/rfid": None,
                "get/plug_state": True,
                "get/charge_state": True,
                "set/current": 10,
                "set/manual_lock": False,
                "set/log": {
                    "charged_energy_by_source": {
                        "bat": 500,
                        "cp": 0,
                        "grid": 700,
                        "pv": 2300,
                    },
                    "chargemode_log_entry": "pv_charging",
                    "costs": 0.4321,
                    "ev": 0,
                    "exported_since_plugged": 0,
                    "imported_at_plugtime": 1496500,
                    "imported_since_mode_switch": 3500,
                    "imported_since_plugged": 3500,
                    "range_charged": 20.6,
                    "rfid": None,
                    "soc_at_start": 44,
                    # Only what was charged before the last pause
                    "time_charged": 1800,
                    "timestamp_start_charging": None,
                },
            }
        case "counter":
            return {
                **fault,
                **phases,
                "get/power": -1800,
                "get/frequency": 50.01,
                "get/daily_imported": 2100,
                "get/daily_exported": 6300,
                "get/imported": 3200000,
                "get/exported": 5100000,
                "config/max_total_power": 11000,
                "config/max_currents": [16, 16, 16],
            }
        case "bat":
            return {
                **fault,
                "get/soc": 64,
                "get/power": 800,
                "get/daily_imported": 3000,
                "get/daily_exported": 1200,
                "get/imported": 900000,
                "get/exported": 810000,
            }
        case "inverter":
            return {
                **fault,
                "get/power": -3200,
                "get/daily_exported": 9800,
                "get/monthly_exported": 210000,
                "get/yearly_exported": 5100000,
                "get/exported": 7400000,
            }
        case _:
            return {
                **fault,
                "get/power": 350,
                "get/powers": [350.0, 0.0, 0.0],
                "get/currents": [1.5, 0.0, 0.0],
                "get/voltages": [230.0, 231.0, 229.0],
                "get/charge_state": True,
                "get/exported": 0,
                "get/daily_imported": 1700,
                "get/imported": 640000,
                "get/state_str": "Example state",
            }
