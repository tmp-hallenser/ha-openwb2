<!--
Copyright the Home Assistant authors. Licensed under the Apache License 2.0,
see LICENSES/Apache-2.0.txt.
Source: https://github.com/home-assistant/core/blob/1c03edd57eeb1bb344fcdd511476ab0f73b249a0/.claude/skills/ha-integration-knowledge/platform-diagnostics.md
Changed for ha-openwb2:
- Path points to custom_components/openwb2/.
- Added the values this project removes from diagnostics.
-->

# Integration Diagnostics

Platform exists as `custom_components/openwb2/diagnostics.py`.

- **Required**: Implement diagnostic data collection
- **Security**: Never expose passwords, tokens, or sensitive coordinates. Also remove host, user name, serial number, MAC address, RFID tags and vehicle names (`SPEC.md`, section 9)
