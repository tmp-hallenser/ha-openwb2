# Adapted Home Assistant guidelines

The skills in `.claude/skills/` are adapted from
[home-assistant/core](https://github.com/home-assistant/core), branch `dev`,
folder `.claude/skills/`. They stay under the Apache License 2.0
(`LICENSES/Apache-2.0.txt`); the rest of this repository is MIT.

Pinned commit: `1c03edd57eeb1bb344fcdd511476ab0f73b249a0` (2026-12-23)

| File | Adapted |
|---|---|
| `ha-integration-knowledge/SKILL.md` | yes |
| `ha-integration-knowledge/platform-device-tracker.md` | yes, shortened |
| `ha-integration-knowledge/platform-diagnostics.md` | yes |
| `ha-integration-knowledge/platform-repairs.md` | yes |
| `ha-review/SKILL.md` | yes |
| `ha-quality-scale-verify/SKILL.md` | yes |

Each file names its source and our changes in a comment at the top. The reasons
for the larger differences are in `AGENTS.md`, "Deliberate exceptions".

## Updating

Do this by hand, about once per milestone. Do not overwrite our files.

1. Look up the newest commit that touched the folder:
   `https://api.github.com/repos/home-assistant/core/commits?sha=dev&path=.claude/skills&per_page=1`
2. For each file, show what changed upstream since the pinned commit:

   ```sh
   old=1c03edd57eeb1bb344fcdd511476ab0f73b249a0
   new=<new commit>
   file=ha-review/SKILL.md
   base=https://raw.githubusercontent.com/home-assistant/core
   diff <(curl -sSf "$base/$old/.claude/skills/$file") \
        <(curl -sSf "$base/$new/.claude/skills/$file")
   ```

3. Apply the changes that make sense here, and leave out rules that only
   concern the core repository. Look for new platform files too.
4. Update the commit in the comment of every file and in this one, and the list
   of changes if it differs.
