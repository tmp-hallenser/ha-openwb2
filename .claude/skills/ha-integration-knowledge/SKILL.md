---
name: ha-integration-knowledge
description: Everything you need to know to build, test and review Home Assistant Integrations. If you're looking at an integration, you must use this as your primary reference.
---

<!--
Copyright the Home Assistant authors. Licensed under the Apache License 2.0,
see LICENSES/Apache-2.0.txt.
Source: https://github.com/home-assistant/core/blob/1c03edd57eeb1bb344fcdd511476ab0f73b249a0/.claude/skills/ha-integration-knowledge/SKILL.md
Changed for ha-openwb2:
- Paths point to custom_components/openwb2/ and tests/; test helpers come from pytest_homeassistant_custom_component.
- Protocol logic may live in the integration (deliberate exception, see AGENTS.md); the rule about fixing libraries is limited to third-party libraries.
- Quality scale: self-assessed; hassfest does not check the file; scaffold path replaced by our own file.
- Removed core-only rules: standalone dependency pull requests, helper integrations, and the advice against OptionsFlowWithConfigEntry being limited to core.
-->

## File Locations
- **Integration code**: `./custom_components/openwb2/`
- **Integration tests**: `./tests/`
- **Decisions**: `./SPEC.md`; project rules: `./AGENTS.md`. Both win over this file.

## General guidelines

- When looking for examples, prefer Home Assistant core integrations with the platinum or gold quality scale level first. Never use the original `openwb2mqtt` integration as an example.
- Polling intervals are NOT user-configurable. Never add scan_interval, update_interval, or polling frequency options to config flows or config entries.
- Do NOT allow users to set config entry names in config flows. Names are automatically generated or can be customized later in UI.
- For entity actions and entity services, avoid requesting redundant defensive checks for fields already enforced by Home Assistant validation schemas and entity filters; only request extra guards when values bypass validation or are transformed unsafely.
- When validation guarantees a key is present, prefer direct dictionary indexing (`data["key"]`) over `.get("key")` so invalid assumptions fail fast.
- Protocol parsing and the charge template logic live in this integration, not in a separate PyPI library (deliberate exception, see `AGENTS.md`). Keep them in their own modules, separate from the entities. Only the connection module imports the MQTT library.
- Do not implement workarounds for limitations of third-party libraries such as `aiomqtt`. Instead, the library should be updated to fix the issue.
- Do not add entities for data that Home Assistant intentionally only exposes through an action, for example weather forecasts (`weather.get_forecasts`).
- In config flows, map known failures to the matching standard error (for example `invalid_auth`, `cannot_connect`) without logging them. If unexpected exceptions are caught, log them with `_LOGGER.exception()` and map them to `unknown`. Do not mix translated and untranslated text in an error shown to the user.
- Options flows read their config entry from the inherited `config_entry` property. `async_get_options_flow(config_entry)` receives the entry, but returns the handler without passing it on, as in the [options flow docs](https://developers.home-assistant.io/docs/config_entries_options_flow_handler/). Do not suggest assigning `self.config_entry` (the setter was removed in 2025.12) or using `OptionsFlowWithConfigEntry`. To type `runtime_data`, declare `config_entry: OpenWBConfigEntry` on the options flow class.

The following platforms have extra guidelines:
- **Device tracker**: [`platform-device-tracker.md`](platform-device-tracker.md) for replacing legacy device trackers
- **Diagnostics**: [`platform-diagnostics.md`](platform-diagnostics.md) for diagnostic data collection
- **Repairs**: [`platform-repairs.md`](platform-repairs.md) for user-actionable repair issues

## Entity platforms

- Ensure `async_added_to_hass()` and `async_will_remove_from_hass()` have symmetrical behavior. For example, if a subscription is created in `async_added_to_hass()`, it should be unsubscribed in `async_will_remove_from_hass()`. Also, if something is torn down in `async_will_remove_from_hass()`, it should be set up in `async_added_to_hass()`.
- Use `_attr_*` attributes instead of properties for values that never change. Define them as class attributes only when the value is shared by all instances.
- When overriding `available`, combine it with the parent's value (`return super().available and ...`).
- Entity base class (e.g. `SensorEntity`, `TrackerEntity`) provide a stable API for child classes to inherit from. Do not suggest redeclaring or duplicating attributes, properties, or methods the base class already provides, and do not add guards against the parent's behavior changing — rely on the base class instead.

## Actions

- Action names and action fields are defined in `<Prefix>Service` and `<Prefix>ServiceArgument` `StrEnum`s, using the integration's usual class prefix (for example `TadoService`, `AITaskServiceArgument`). Integrations define them in `services.py`, or in `const.py` when other modules need them; entity platforms define them in `const.py` and export them.
- The members cover the registered actions and their fields as listed in `services.yaml`. Do not add members for actions that are not registered, such as stale `services.yaml` entries or description templates for legacy per-platform actions.
- Use the members for action registration, schema keys and `call.data` lookups instead of raw strings or other string constants (whatever their prefix, for example `SERVICE_*`, `ATTR_*` or `CONF_*`). Shared selector fields such as `config_entry_id`, `device_id` and `entity_id` keep using the `homeassistant.const` constants.
- Only request these enums, as a blocking change, when a PR adds an integration's first actions (a new `services.yaml`). Do not flag or suggest them for an integration that already has actions.

## Integration Quality Scale

- When validating the quality scale rules, check them at https://contributors.home-assistant.io/core/quality-scale/rules/
- When implementing or reviewing an integration, always consider the quality scale rules, since they promote best practices.

Scale file: `./custom_components/openwb2/quality_scale.yaml`. The scale is self-assessed: custom integrations are not graded, and hassfest skips this file for them. The target tier is in `SPEC.md`, section 9.

### How Rules Apply
1. **Check `SPEC.md`, section 9** for the target tier; `manifest.json` declares none
2. **Bronze Rules**: Always required
3. **Higher Tier Rules**: Only apply if integration targets that tier or higher
4. **Rule Status**: Check `quality_scale.yaml` for:
   - `done`: Rule implemented
   - `exempt`: Rule doesn't apply (with reason in comment)
   - `todo`: Rule needs implementation
5. **Rule comments**: A comment describes what is missing or why the rule is exempt, never a pull request. When work is left for a later milestone, keep the rule `todo` with a description of the gap or the milestone; the later change sets it to `done` and removes the comment.


## Testing Requirements

- Tests should avoid interacting or mocking internal integration details. For more info, see https://contributors.home-assistant.io/core/development/tests/#test-through-home-assistant
- Define shared mocks as fixtures in `conftest.py` so every platform test can reuse them, including a `mock_config_entry`. Give it a `unique_id` when the integration's config entries have one.
- Load substantial or reused mock API data from JSON fixture files with `load_json_object_fixture` or `load_json_array_fixture` from `pytest_homeassistant_custom_component.common` (or their `async_` variants) instead of building it inline with `json.dumps()`.
- Do not manually assert values that a snapshot test already covers.
- When a `Platform` member or an `ATTR_*` constant exists for a value, use it instead of a string literal.
- Patch objects where they are used, not where they are defined.
- To give one test different mock data, parametrize the fixture that provides it with `pytest.mark.parametrize` instead of patching again inside the test. Use `indirect=True` when the fixture reads the value from `request.param`.
