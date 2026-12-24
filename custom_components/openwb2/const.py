"""Constants for the openWB2 integration."""

from datetime import timedelta
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "openwb2"

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DATETIME,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

# Keys of the config entry, besides host, port, username and password.
CONF_ADVANCED: Final = "advanced"
CONF_CERTIFICATE: Final = "certificate"
CONF_ENCRYPTION: Final = "encryption"
CONF_PREFIX: Final = "prefix"

PORT_TLS: Final = 8883
PORT_PLAIN: Final = 1883
DEFAULT_PREFIX: Final = "openWB"

# Only between the setup flow and the first start: whether to search for updates every
# day. Then updates.py stores it, and only the switch changes it.
CONF_SEARCH_UPDATES: Final = "search_updates"

# Options of the config entry: elements with a device, and those the user does not
# want. All others are new (see selection.py).
CONF_ADDED: Final = "added"
CONF_DECLINED: Final = "declined"
# The field for them in the forms
CONF_DEVICES: Final = "devices"

# Option of the config entry: IDs of the chargepoints that may use 32 A. All
# others are limited to 16 A, because openWB does not say what a wallbox can do.
CONF_CHARGEPOINTS_32A: Final = "chargepoints_32a"
LOWER_CURRENT_LIMIT: Final = 16
UPPER_CURRENT_LIMIT: Final = 32

# openWB versions as (major, minor)
MINIMUM_VERSION: Final = (2, 4)
TESTED_VERSION: Final = (2, 4)

# openWB publishes its time every 10 seconds.
HEARTBEAT_TIMEOUT: Final = timedelta(seconds=60)

# How long openWB may take to answer a change, in seconds
CONFIRM_TIMEOUT: Final = 10.0

TOPIC_TIME: Final = "system/time"
TOPIC_VERSION: Final = "system/version"
TOPIC_SERIAL_NUMBER: Final = "system/serial_number"
TOPIC_MAC_ADDRESS: Final = "system/mac_address"
# Only sent to users who may use this area of openWB's settings
TOPIC_ACCESS: Final = "system/security/access/+"
TOPIC_USER_MANAGEMENT: Final = "system/security/user_management_active"
TOPIC_HIERARCHY: Final = "counter/get/hierarchy"
TOPIC_CHARGE_STATES: Final = "chargepoint/+/get/charge_state"
TOPIC_CURRENT_BRANCH: Final = "system/current_branch"
TOPIC_CURRENT_COMMIT: Final = "system/current_commit"
# The newest commit of the current branch
TOPIC_LATEST_COMMIT: Final = "system/current_branch_commit"
TOPIC_AVAILABLE_BRANCHES: Final = "system/available_branches"
TOPIC_UPDATE_IN_PROGRESS: Final = "system/update_in_progress"
TOPIC_BOOT_DONE: Final = "system/boot_done"
TOPIC_IO_ACTION_CONFIGS: Final = "io/action/+/config"
TOPIC_IO_ACTION_TIMESTAMPS: Final = "io/action/+/timestamp"
# The ID of the charge template that a vehicle uses
TOPIC_ASSIGNED_TEMPLATES: Final = "vehicle/+/charge_template"
# All charge templates, of which only the names are used
TOPIC_TEMPLATES: Final = "vehicle/template/charge_template/+"
TOPIC_TEMPORARY_TEMPLATES: Final = "general/temporary_charge_templates_active"
