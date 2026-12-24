<!--
Copyright the Home Assistant authors. Licensed under the Apache License 2.0,
see LICENSES/Apache-2.0.txt.
Source: https://github.com/home-assistant/core/blob/1c03edd57eeb1bb344fcdd511476ab0f73b249a0/.claude/skills/ha-integration-knowledge/platform-repairs.md
Changed for ha-openwb2:
- Path points to custom_components/openwb2/.
- Added that texts are needed in English and German.
-->

# Repairs platform

Platform exists as `custom_components/openwb2/repairs.py`.

- **Actionable Issues Required**: All repair issues must be actionable for end users
- **Issue Content Requirements**:
  - Clearly explain what is happening
  - Provide specific steps users need to take to resolve the issue
  - Use friendly, helpful language
  - Include relevant context (device names, error details, etc.)
- **Languages**: every text in `translations/en.json` and `translations/de.json`
- **String Content Must Include**:
  - What the problem is
  - Why it matters
  - Exact steps to resolve (numbered list when multiple steps)
  - What to expect after following the steps
- **Avoid Vague Instructions**: Don't just say "update firmware" - provide specific steps
- **Severity Guidelines**:
  - `CRITICAL`: Reserved for extreme scenarios only
  - `ERROR`: Requires immediate user attention
  - `WARNING`: Indicates future potential breakage
- Only create issues for problems users can potentially resolve
