"""Test the shared part of all connections."""

import json

from homeassistant.const import CONF_HOST, CONF_PORT, CONF_USERNAME
import pytest

from custom_components.openwb2.connection import (
    CannotConnectError,
    ConnectionSettings,
    Encryption,
    Message,
    OpenWBConnectionError,
    Subscriptions,
    topic_matches,
)
from custom_components.openwb2.const import CONF_ENCRYPTION, CONF_PREFIX

from .fake import CERTIFICATE, HOST, PASSWORD, USERNAME, FakeBroker, FakeConnection


@pytest.mark.parametrize(
    ("topic_filter", "topic", "matches"),
    [
        ("system/time", "system/time", True),
        ("system/time", "system/version", False),
        ("vehicle/+/name", "vehicle/3/name", True),
        ("vehicle/+/name", "vehicle/3/get/name", False),
        ("vehicle/+", "vehicle/3/name", False),
        ("vehicle/+/name", "vehicle/3", False),
        ("vehicle/#", "vehicle/3/name", True),
        ("#", "vehicle", True),
    ],
)
def test_topic_matches(topic_filter: str, topic: str, matches: bool) -> None:
    """Wildcards work as in MQTT."""
    assert topic_matches(topic_filter, topic) is matches


def test_settings_and_entry_data() -> None:
    """Settings survive being stored, empty ones are left out."""
    settings = ConnectionSettings(
        host=HOST,
        port=8883,
        encryption=Encryption.PINNED,
        prefix="openWB",
        username=USERNAME,
        password=PASSWORD,
        certificate=CERTIFICATE,
    )
    assert ConnectionSettings.from_entry_data(settings.as_entry_data()) == settings

    plain = ConnectionSettings(
        host=HOST, port=1883, encryption=Encryption.NONE, prefix="openWB"
    )
    assert plain.as_entry_data() == {
        CONF_HOST: HOST,
        CONF_PORT: 1883,
        CONF_ENCRYPTION: "none",
        CONF_PREFIX: "openWB",
    }
    assert ConnectionSettings.from_entry_data(plain.as_entry_data()) == plain
    assert CONF_USERNAME not in plain.as_entry_data()


def test_settings_hide_secrets() -> None:
    """Neither host nor login can end up in a log by accident."""
    text = repr(
        ConnectionSettings(
            host=HOST,
            port=8883,
            encryption=Encryption.PINNED,
            prefix="openWB",
            username=USERNAME,
            password=PASSWORD,
            certificate=CERTIFICATE,
        )
    )
    for secret in (HOST, USERNAME, PASSWORD, "CERTIFICATE"):
        assert secret not in text


def test_late_subscriber_gets_known_values() -> None:
    """The broker sends stored values only once, but later subscribers need them."""
    subscriptions = Subscriptions()
    first: list[Message] = []
    second: list[Message] = []
    subscriptions.add("vehicle/+/name", first.append)
    assert subscriptions.take_changes() == (["vehicle/+/name"], [])
    subscriptions.dispatch(Message("vehicle/1/name", '"A"', retain=False))
    subscriptions.dispatch(Message("vehicle/2/name", '"B"', retain=False))
    subscriptions.dispatch(Message("vehicle/2/name", "", retain=False))
    assert len(first) == 3

    subscriptions.add("vehicle/+/name", second.append)
    assert second == [Message("vehicle/1/name", '"A"', retain=True)]
    assert subscriptions.take_changes() == ([], [])


@pytest.mark.parametrize(
    ("topic", "payload", "expected"),
    [
        (
            "vehicle/0/soc_module/config",
            f'{{"type": "manual", "configuration": {{"password": "{PASSWORD}"}}}}',
            {"type": "manual"},
        ),
        ("vehicle/0/soc_module/config", f'"{PASSWORD}"', None),
        ("vehicle/0/soc_module/config", f'{{"{PASSWORD}', None),
        (
            "consumer/6/module",
            f'{{"name": "A", "type": "B", "configuration": ["{PASSWORD}"]}}',
            {"name": "A", "type": "B"},
        ),
        (
            "system/device/3/component/4/config",
            f'{{"name": "A", "type": "B", "configuration": ["{PASSWORD}"]}}',
            {"name": "A", "type": "B"},
        ),
    ],
)
def test_logins_are_not_kept(topic: str, payload: str, expected: object) -> None:
    """What nobody needs is removed before anyone gets it, now or later."""
    subscriptions = Subscriptions()
    messages: list[Message] = []
    subscriptions.add(topic, messages.append)
    subscriptions.take_changes()
    subscriptions.dispatch(Message(topic, payload, retain=False))
    subscriptions.add(topic, messages.append)
    assert [json.loads(message.payload) for message in messages] == [expected] * 2
    assert PASSWORD not in repr(vars(subscriptions))
    # Deleted is still deleted.
    subscriptions.dispatch(Message(topic, "", retain=False))
    assert messages[-1].payload == ""


def test_values_are_forgotten_with_the_last_subscriber() -> None:
    """After an unsubscribe, the broker sends the stored values again."""
    subscriptions = Subscriptions()
    messages: list[Message] = []
    subscriptions.add("system/time", messages.append)
    subscriptions.add("system/version", messages.append)
    subscriptions.take_changes()
    subscriptions.dispatch(Message("system/time", "1", retain=True))
    subscriptions.dispatch(Message("system/version", "2", retain=True))
    subscriptions.add("system/time", print)
    subscriptions.remove("system/time", print)
    assert subscriptions.take_changes() == ([], [])
    subscriptions.remove("system/time", messages.append)
    assert subscriptions.take_changes() == ([], ["system/time"])

    messages.clear()
    subscriptions.add("system/time", messages.append)
    subscriptions.add("system/version", messages.append)
    assert [message.topic for message in messages] == ["system/version"]
    assert subscriptions.take_changes() == (["system/time"], [])


def test_reset_subscribes_everything_again() -> None:
    """A new connection knows neither subscriptions nor values."""
    subscriptions = Subscriptions()
    messages: list[Message] = []
    subscriptions.add("system/time", messages.append)
    subscriptions.take_changes()
    subscriptions.dispatch(Message("system/time", "1", retain=True))
    subscriptions.reset()
    subscriptions.add("system/time", messages.append)
    assert len(messages) == 1
    assert subscriptions.take_changes() == (["system/time"], [])


async def test_errors_of_listeners_are_logged(
    broker: FakeBroker, caplog: pytest.LogCaptureFixture
) -> None:
    """An error in one place does not keep others from being informed."""
    connection = FakeConnection(
        broker,
        ConnectionSettings(
            host=HOST,
            port=8883,
            encryption=Encryption.PINNED,
            prefix="openWB",
            certificate=CERTIFICATE,
        ),
    )
    states: list[tuple[bool, OpenWBConnectionError | None]] = []

    def broken(*_args: object) -> None:
        raise RuntimeError

    connection.add_state_listener(broken)
    stop = connection.add_state_listener(lambda *state: states.append(state))
    await connection.connect()
    assert connection.connected
    assert states == [(True, None)]
    assert "Error while processing a connection change" in caplog.text

    subscriptions = Subscriptions()
    messages: list[Message] = []
    subscriptions.add("system/time", broken)
    subscriptions.add("system/time", messages.append)
    subscriptions.dispatch(Message("system/time", "1", retain=False))
    assert len(messages) == 1
    assert "Error while processing the topic system/time" in caplog.text

    stop()
    connection.lose()
    assert len(states) == 1


async def test_fake_does_not_publish_without_connection(broker: FakeBroker) -> None:
    """The fake keeps to the interface."""
    settings = ConnectionSettings(
        host=HOST, port=1883, encryption=Encryption.NONE, prefix="openWB"
    )
    connection = FakeConnection(broker, settings)
    with pytest.raises(CannotConnectError):
        await connection.publish("set/chargepoint/2/set/manual_lock", "true")
    await connection.connect()
    await connection.publish("set/chargepoint/2/set/manual_lock", "true")
    assert broker.published == [("openWB/set/chargepoint/2/set/manual_lock", "true")]
    await connection.disconnect()
    assert not connection.connected
