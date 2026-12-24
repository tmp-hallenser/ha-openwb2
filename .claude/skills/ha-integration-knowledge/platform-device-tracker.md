<!--
Copyright the Home Assistant authors. Licensed under the Apache License 2.0,
see LICENSES/Apache-2.0.txt.
Source: https://github.com/home-assistant/core/blob/1c03edd57eeb1bb344fcdd511476ab0f73b249a0/.claude/skills/ha-integration-knowledge/platform-device-tracker.md
Changed for ha-openwb2:
- Path points to custom_components/openwb2/.
- Removed everything about migrating existing legacy platforms: this integration never had one.
-->

# Device tracker platform

Platform exists as `custom_components/openwb2/device_tracker.py`. The specification does not plan one.

## Legacy device trackers

Legacy device tracker platforms define `get_scanner`, `async_get_scanner`, `setup_scanner` or `async_setup_scanner`, use `DeviceScanner` or the `DeviceTracker.see` or `DeviceTracker.async_see` callback, and store their devices in `known_devices.yaml`. They are deprecated and will be removed in Home Assistant 2027.5.

- Do not add a legacy device tracker platform. Use config entry based `ScannerEntity` or `TrackerEntity` entities.
