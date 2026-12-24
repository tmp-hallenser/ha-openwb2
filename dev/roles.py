"""What the roles of openWB's user management allow, as far as it matters here.

openWB's broker uses Mosquitto's dynamic security plugin. These are the topics that
openWB 2.4.0 assigns to its roles, without the prefix and without those that this
integration does not use. ``<id>`` stands for the ID of an element.
"""

from collections.abc import Sequence
from dataclasses import dataclass
import re
from typing import Any

from .openwb import ANONYMOUS_TOPICS


@dataclass(frozen=True)
class Role:
    """Topics that a user with this role may write and read."""

    write: Sequence[str] = ()
    read: Sequence[str] = ()


_BATTERY = tuple(
    f"general/chargemode_config/bat/{name}"
    for name in ("mode", "min_soc", "max_soc", "power_reserve", "power_reserve_active")
)
# What most roles for settings may read, so elements can appear without their own role
_ELEMENTS = (
    "chargepoint/+/config",
    "consumer/+/module",
    "counter/get/hierarchy",
    "system/device/+/component/+/config",
)
_FAULTS = tuple(
    f"{branch}/+/get/{name}"
    for branch in ("bat", "chargepoint", "consumer", "counter", "io/states", "pv")
    for name in ("fault_state", "fault_str")
)
_FETCH_VERSIONS = "set/command/+/todo/systemFetchVersions"
_ACCESS = "system/security/access"

ROLES = {
    "basic-system-data": Role(read=ANONYMOUS_TOPICS),
    "full-access": Role(write=("set/#",), read=("#",)),
    "chargepoint-<id>-access": Role(
        write=(
            "set/chargepoint/<id>/config/ev",
            "set/chargepoint/<id>/set/charge_template",
            "set/chargepoint/<id>/set/manual_lock",
        ),
        read=("chargepoint/<id>/#",),
    ),
    "vehicle-<id>-access": Role(
        write=("set/vehicle/<id>/soc_module/calculated_soc_state/manual_soc",),
        read=("vehicle/<id>/#",),
    ),
    "counter-<id>-access": Role(
        read=(
            "counter/<id>/config/+",
            "counter/<id>/get/+",
            "system/device/+/component/<id>/config",
        )
    ),
    "load-management-configuration-access": Role(
        write=("set/counter/+/config/max_total_power",),
        read=(
            *_ELEMENTS,
            "counter/+/config/max_total_power",
            f"{_ACCESS}/LoadManagementConfiguration",
        ),
    ),
    "active-bat-control-configuration-access": Role(
        write=tuple(f"set/{topic}" for topic in _BATTERY),
        read=(
            *_BATTERY,
            "system/device/+/component/+/config",
            f"{_ACCESS}/ActiveBatControlConfiguration",
        ),
    ),
    "vehicle-configuration-access": Role(
        write=("set/vehicle/+/charge_template",),
        read=(
            "vehicle/+/charge_template",
            "vehicle/template/charge_template/+",
            "vehicle/+/name",
            "vehicle/+/soc_module/config",
            f"{_ACCESS}/VehicleConfiguration",
        ),
    ),
    "electricity-price-access": Role(
        read=("optional/ep/configured", "optional/ep/get/+")
    ),
    "forecast-configuration-access": Role(read=("optional/forecast/#",)),
    "support-access": Role(
        write=(_FETCH_VERSIONS,),
        read=(
            *_ELEMENTS,
            *_FAULTS,
            "system/io/+/config",
            "vehicle/+/name",
            "vehicle/+/get/fault_state",
            "vehicle/+/get/fault_str",
            f"{_ACCESS}/Support",
        ),
    ),
    "system-configuration-access": Role(
        write=(_FETCH_VERSIONS, "set/command/+/todo/systemUpdate"),
        read=(
            "chargepoint/+/config",
            "system/available_branches",
            f"{_ACCESS}/SystemConfiguration",
        ),
    ),
}


def find_role(name: str) -> Role:
    """Return a role. The name of one for an element contains its ID."""
    if name in ROLES:
        return ROLES[name]
    number = "".join(re.findall(r"-(\d+)-", name))
    role = ROLES[name.replace(f"-{number}-", "-<id>-")]
    return Role(
        *(
            [topic.replace("<id>", number) for topic in topics]
            for topics in (role.write, role.read)
        )
    )


def plugin_role(name: str, role: Role, prefix: str) -> dict[str, Any]:
    """Return a role as the plugin stores it."""
    return {
        "rolename": name,
        "acls": [
            {
                "acltype": kind,
                "topic": f"{prefix}/{topic}",
                "priority": 0,
                "allow": True,
            }
            for kind, topics in (
                ("publishClientSend", role.write),
                ("publishClientReceive", role.read),
            )
            for topic in topics
        ],
    }
