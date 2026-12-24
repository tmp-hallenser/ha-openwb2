"""Test that nothing but the listed commands can be sent."""

import ast
import json
from pathlib import Path

import pytest

from custom_components.openwb2.aiomqtt_connection import AiomqttConnection
from custom_components.openwb2.commands import (
    COMMANDS,
    ForbiddenCommandError,
    check_command,
)
from custom_components.openwb2.connection import (
    BaseConnection,
    ConnectionSettings,
    Encryption,
)
from dev.openwb import charge_template

from .fake import HOST, FakeBroker, FakeConnection

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "openwb2"
TEMPLATE = json.dumps(charge_template(0, "Example"))

TODO = "set/command/openwb2/todo"
FETCH = f"{TODO}/systemFetchVersions"
UPDATE = f"{TODO}/systemUpdate"
UPDATE_PAYLOAD = '{"command": "systemUpdate", "data": {}}'
# Other orders that openWB knows, as they are called in its source
OTHER_ORDERS = [
    "systemReboot",
    "systemShutdown",
    "chargepointReboot",
    "chargepointShutdown",
    "sendDebug",
    "createBackup",
    "createCloudBackup",
    "restoreBackup",
    "factoryReset",
    "resetUserManagement",
    "dataMigration",
    "initCloud",
    "addDevice",
    "removeVehicle",
]

# The complete list. A new entry needs a look at openWB's source and SPEC.md.
WRITE_TOPICS = [
    "set/chargepoint/<id>/set/manual_lock",
    "set/chargepoint/<id>/config/ev",
    "set/chargepoint/<id>/set/charge_template",
    "set/general/chargemode_config/bat/mode",
    "set/general/chargemode_config/bat/min_soc",
    "set/general/chargemode_config/bat/max_soc",
    "set/general/chargemode_config/bat/power_reserve",
    "set/general/chargemode_config/bat/power_reserve_active",
    "set/counter/<id>/config/max_total_power",
    "set/vehicle/<id>/charge_template",
    "set/vehicle/<id>/get/force_soc_update",
    "set/vehicle/<id>/soc_module/calculated_soc_state/manual_soc",
    "set/command/openwb2/todo/systemFetchVersions",
    "set/command/openwb2/todo/systemUpdate",
]


def test_list() -> None:
    """The list grows only on purpose."""
    assert [command.topic for command in COMMANDS] == WRITE_TOPICS
    # I/O devices are only shown. A wrong output could switch anything.
    assert not any("io" in topic.split("/") for topic in WRITE_TOPICS)


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        ("set/chargepoint/2/set/manual_lock", "true"),
        ("set/chargepoint/12/config/ev", "0"),
        ("set/chargepoint/2/set/charge_template", TEMPLATE),
        ("set/general/chargemode_config/bat/mode", '"ev_mode"'),
        ("set/general/chargemode_config/bat/min_soc", "0"),
        ("set/general/chargemode_config/bat/max_soc", "100"),
        ("set/general/chargemode_config/bat/power_reserve", "0"),
        ("set/general/chargemode_config/bat/power_reserve", "100000"),
        ("set/general/chargemode_config/bat/power_reserve_active", "true"),
        ("set/general/chargemode_config/bat/power_reserve_active", "false"),
        ("set/counter/1/config/max_total_power", "1000"),
        ("set/vehicle/0/charge_template", "0"),
        ("set/vehicle/0/get/force_soc_update", "true"),
        ("set/vehicle/0/soc_module/calculated_soc_state/manual_soc", "50"),
        (FETCH, '{"command": "systemFetchVersions", "data": {}}'),
        (UPDATE, UPDATE_PAYLOAD),
    ],
)
def test_allowed(topic: str, payload: str) -> None:
    """Each command accepts a sensible value."""
    check_command(topic, payload)


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        # Other topics, also similar ones
        ("set/counter/1/config/max_currents", "[16, 16, 16]"),
        ("set/chargepoint/2/set/current", "16"),
        ("set/chargepoint/2/config", "{}"),
        ("set/chargepoint/2/config/ev/x", "1"),
        ("set/chargepoint/+/set/manual_lock", "true"),
        ("set/chargepoint/#", "true"),
        ("set/chargepoint//set/manual_lock", "true"),
        ("set/chargepoint/2/set/manual_lock\n", "true"),
        ("set/chargepoint/²/set/manual_lock", "true"),
        ("chargepoint/2/set/manual_lock", "true"),
        ("openWB/set/chargepoint/2/set/manual_lock", "true"),
        ("set/vehicle/template/charge_template/0", TEMPLATE),
        ("set/general/temporary_charge_templates_active", "true"),
        # Nothing about I/O devices
        ("set/system/io/0/set/manual/digital_output/DO1", "true"),
        ("set/io/0/set/manual/digital_output/DO1", "true"),
        ("set/io/states/0/set/digital_output", '{"DO1": true}'),
        ("set/io/states/0/get/digital_input", '{"DI1": true}'),
        ("set/io/action/0/config", "{}"),
        ("set/io/action/0/timestamp", "null"),
        ("set/system/io/0/config", "{}"),
        ("set/command/x/todo", "{}"),
        # Orders: neither another one, nor through the topic of an allowed one
        *(
            (topic, json.dumps({"command": order, "data": {}}))
            for order in OTHER_ORDERS
            for topic in (f"{TODO}/{order}", TODO, FETCH, UPDATE)
        ),
        # Another branch or version
        (UPDATE, '{"command": "systemUpdate", "data": {"branch": "master"}}'),
        (
            UPDATE,
            '{"command": "systemUpdate", "data": {"branch": "Beta", "tag": "2.5.0"}}',
        ),
        (UPDATE, '{"command": "systemUpdate", "data": {"tag": "2.5.0"}}'),
        (UPDATE, '{"command": "systemUpdate", "data": []}'),
        (UPDATE, '{"command": "systemUpdate", "data": null}'),
        (UPDATE, '{"command": "systemUpdate"}'),
        (UPDATE, '{"command": "systemUpdate", "data": {}, "x": 1}'),
        (UPDATE, '{"command": "systemFetchVersions", "data": {}}'),
        (FETCH, UPDATE_PAYLOAD),
        (UPDATE, ""),
        (UPDATE, "{}"),
        ("set/command/x/todo/systemUpdate", UPDATE_PAYLOAD),
        ("set/command/openwb2/todo", UPDATE_PAYLOAD),
        ("set/command/openwb2/systemUpdate", UPDATE_PAYLOAD),
        ("command/openwb2/todo/systemUpdate", UPDATE_PAYLOAD),
        ("set/system/perform_update", "true"),
        ("set/system/update_in_progress", "false"),
        ("set/system/version", '"1"'),
        ("", ""),
        # Values that openWB would accept or misunderstand
        ("set/chargepoint/2/set/manual_lock", "1"),
        ("set/chargepoint/2/set/manual_lock", ""),
        ("set/chargepoint/2/set/manual_lock", "no JSON"),
        ("set/chargepoint/2/config/ev", "-1"),
        ("set/chargepoint/2/config/ev", "true"),
        ("set/chargepoint/2/config/ev", "null"),
        ("set/chargepoint/2/set/charge_template", ""),
        ("set/chargepoint/2/set/charge_template", "{}"),
        ("set/chargepoint/2/set/charge_template", '{"id": null, "chargemode": {}}'),
        ("set/chargepoint/2/set/charge_template", '{"id": true, "chargemode": {}}'),
        ("set/chargepoint/2/set/charge_template", '{"id": 1, "chargemode": []}'),
        ("set/general/chargemode_config/bat/mode", '"other"'),
        ("set/general/chargemode_config/bat/mode", "[]"),
        ("set/general/chargemode_config/bat/min_soc", "50.0"),
        ("set/general/chargemode_config/bat/max_soc", "101"),
        ("set/general/chargemode_config/bat/power_reserve", "-1"),
        ("set/general/chargemode_config/bat/power_reserve", "100001"),
        ("set/general/chargemode_config/bat/power_reserve", "1500.0"),
        ("set/general/chargemode_config/bat/power_reserve", "true"),
        ("set/general/chargemode_config/bat/power_reserve", "null"),
        ("set/general/chargemode_config/bat/power_reserve", '"1500"'),
        ("set/general/chargemode_config/bat/power_reserve", "NaN"),
        ("set/general/chargemode_config/bat/power_reserve_active", "1"),
        ("set/general/chargemode_config/bat/power_reserve_active", "null"),
        ("set/general/chargemode_config/bat/power_reserve_active", '"true"'),
        # Neighbours of these topics
        ("set/general/chargemode_config/bat/power_reserve/x", "1"),
        ("set/general/chargemode_config/bat/power_reserve_active/x", "true"),
        ("set/general/chargemode_config/bat/power_discharge", "1000"),
        ("set/general/chargemode_config/bat/power_discharge_active", "true"),
        ("set/counter/1/config/max_total_power", "0"),
        ("set/counter/1/config/max_total_power", "999"),
        ("set/counter/1/config/max_total_power", "1000001"),
        ("set/counter/1/config/max_total_power", "NaN"),
        ("set/vehicle/0/charge_template", "-1"),
        ("set/vehicle/0/charge_template", "1.0"),
        ("set/vehicle/0/charge_template", "null"),
        ("set/vehicle/0/charge_template", '"1"'),
        ("set/vehicle/0/charge_template/1", "1"),
        ("set/vehicle/0/get/force_soc_update", "false"),
        ("set/vehicle/0/soc_module/calculated_soc_state/manual_soc", "0"),
        ("set/vehicle/0/soc_module/calculated_soc_state/manual_soc", "101"),
    ],
)
async def test_forbidden(broker: FakeBroker, topic: str, payload: str) -> None:
    """No connection sends anything else, whoever asks for it."""
    with pytest.raises(ForbiddenCommandError):
        check_command(topic, payload)
    settings = ConnectionSettings(
        host=HOST, port=1883, encryption=Encryption.NONE, prefix="openWB"
    )
    for connection in (FakeConnection(broker, settings), AiomqttConnection(settings)):
        with pytest.raises(ForbiddenCommandError):
            await connection.publish(topic, payload)
    assert broker.published == []


def test_roles() -> None:
    """Each command names the role that openWB asks for, with the ID of the element.

    openWB's interface shows them like this; the README lists the same ones.
    """
    battery = "Einstellungen: Ladeeinstellungen - Speichersteuerung"
    topics = [topic.replace("<id>", "12") for topic in WRITE_TOPICS]
    roles = [
        command.role_for(topic) for command, topic in zip(COMMANDS, topics, strict=True)
    ]
    assert roles == [
        "Daten: Ladepunkt '…' (12) lesen und bedienen",
        "Daten: Ladepunkt '…' (12) lesen und bedienen",
        "Daten: Ladepunkt '…' (12) lesen und bedienen",
        battery,
        battery,
        battery,
        battery,
        battery,
        "Einstellungen: Konfiguration - Lastmanagement",
        "Einstellungen: Konfiguration - Fahrzeuge",
        "Voller Zugang lesen und schreiben",
        "Daten: Fahrzeug '…' (12) lesen und bedienen",
        "Einstellungen: System - Support",
        "Einstellungen: System - System",
    ]
    readme = (INTEGRATION.parent.parent / "README.md").read_text(encoding="utf-8")
    for command in COMMANDS:
        shown = command.role.replace("'…' (<ID>)", r"'\<Name>' (\<ID>)")
        assert f"| {shown} |" in readme, command.name


def test_only_way_out() -> None:
    """Everything that is sent passes the check.

    - No class replaces publish() of the base class, which does the check.
    - Only the base class calls _publish(), and only the module with the MQTT
      library calls publish() of the library, in one place.
    - No other module imports an MQTT library or uses Home Assistant's.
    """
    for connection in (AiomqttConnection, FakeConnection):
        assert connection.publish is BaseConnection.publish
    calls = []
    for file in sorted(INTEGRATION.glob("*.py")):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and "publish" in node.attr:
                calls.append(f"{file.name}: {ast.unparse(node)}")
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{alias.name}" for alias in node.names]
            if file.name != "aiomqtt_connection.py":
                parts = {part for name in names for part in name.split(".")}
                assert not parts & {"aiomqtt", "paho", "mqtt"}, file.name
    assert calls == [
        "aiomqtt_connection.py: self._pending_publishes",
        "aiomqtt_connection.py: super()._on_publish",
        "aiomqtt_connection.py: self.publish",
        "aiomqtt_connection.py: self._client.publish_checked",
        "button.py: self._async_publish",
        "charge_template.py: self._group.connection.publish",
        "connection.py: self._publish",
        "control.py: self._hub.connection.publish",
        "control.py: self._async_publish",
        "updates.py: self._hub.connection.publish",
    ]
