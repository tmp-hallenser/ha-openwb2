---
name: ha-quality-scale-verify
description: Verifies that a Home Assistant integration follows a specific quality scale rule, checking whether it implements the required patterns, configurations, or code structures defined by the quality scale system. Use when asked to check a rule (e.g. "check if the integration follows the config-flow rule") or to verify an integration reaches a quality tier (Bronze, Silver, Gold, Platinum).
---

<!--
Copyright the Home Assistant authors. Licensed under the Apache License 2.0,
see LICENSES/Apache-2.0.txt.
Source: https://github.com/home-assistant/core/blob/1c03edd57eeb1bb344fcdd511476ab0f73b249a0/.claude/skills/ha-quality-scale-verify/SKILL.md
Changed for ha-openwb2:
- Paths point to custom_components/openwb2/ and tests/; documentation is README.md and docs/ instead of home-assistant.io.
- The target tier comes from SPEC.md, because manifest.json declares none.
- Checks replaced by the ones of this repository: hassfest as a container, mypy strict for the whole project, coverage per module by scripts/check_coverage.py, brand images in brand/.
- The options flow is in options_flow.py.
- Removed core-only parts: .strict-typing, mypy.ini, generated translations, the brands repository and docs pull requests.
-->

# Verify Quality Scale Rule

You are verifying whether a Home Assistant integration follows a quality scale rule. Verify one rule at a time; to check a full tier, verify each of that tier's rules (parallel subagents when possible).

Reading the code is not enough. Many rules have an objective threshold or a validator that CI enforces — run the tool and read its result instead of inferring from the source. Report the measured number or the tool's verdict; when a rule is a judgment from reading code, say so; when you could not check it, mark it **unverified** rather than implying a pass.

A caller's limits on tools, network access or reporting override this skill.

## 1. Understand the rule
Fetch the rule doc from `https://raw.githubusercontent.com/home-assistant/developers.home-assistant/refs/heads/master/docs/core/integration-quality-scale/rules/{rule_name}.md` and read the exact requirement — the wording matters (e.g. test-coverage is "Above 95% test coverage for all integration modules": per module, strictly above 95%). Note the tier the rule belongs to, its required patterns, and its exemption criteria.

## 2. Inspect the integration
Verify the code as it currently is (local working tree, or a checked-out PR head), not the base branch. In `custom_components/openwb2`, read `manifest.json`, `quality_scale.yaml` (each rule's `done`/`todo`/`exempt`), and the modules and `tests/` relevant to the rule. The target tier is in `SPEC.md`, section 9; `AGENTS.md` lists the deliberate exceptions.

Other sources: the library on PyPI (`https://pypi.org/pypi/<package>/json`); and the integration docs, which are `README.md` and `docs/` in this repository.

## 3. Which rules to verify
- **Tier claim** (a release, or `SPEC.md`, claims a tier): verify every rule from Bronze up to the target tier, from scratch — do not trust the existing `done`/`exempt` marks.
- **Rule status changes, same tier** (flips in `quality_scale.yaml`): verify every rule whose status the diff changes, in any direction. A revert to `todo` at or below the target tier breaks the tier claim.
- **Code change only** (no `quality_scale.yaml` change): verify the changed code still satisfies the rules marked `done`. Map the diff to the rules it implicates and check those — the bar is no regression.
- **A single requested rule**: verify just that rule.

## 4. How to prove each rule
Run checks in the project's dev environment. Use the tools in `.venv`, which match the versions pinned in `requirements_test.txt` (the library also in `manifest.json`) — version drift gives false passes and false failures. A missing or stale dependency (ModuleNotFoundError, mypy flagging library symbols) is a build-environment gap to fix, not a rule violation; don't assume an unfamiliar imported package is a mistake without confirming it is absent from the project's requirements.

- **hassfest** (`docker run --rm -v "$PWD":/github/workspace ghcr.io/home-assistant/hassfest`, or its job in GitHub Actions) — validates the manifest, translations, icons and services. It skips `quality_scale.yaml` and all rule validators for custom integrations, so a clean run proves no rule: check `config-flow`, `runtime-data`, `test-before-setup`, `unique-config-entry`, `discovery` and `reconfiguration-flow` directly in the code.
- **strict-typing** (platinum) — run `.venv/bin/mypy`; `pyproject.toml` sets strict mode for the integration, tests and scripts. Also check that `py.typed` exists, that the libraries in `manifest.json` ship type information, and that `runtime_data` uses a typed config entry.
- **test-coverage** (silver+) — run `.venv/bin/pytest --cov --cov-report=term --cov-report=json`, then `.venv/bin/python scripts/check_coverage.py`. The rule is strictly above 95% **per module**; report every module not above 95% by exact covered/total (a rounded "95%" can be 94.7%), with missing lines.
- **config-flow-test-coverage** (bronze) — `config_flow.py` fully covered, and every supported flow tested through error recovery to its correct terminal result: `CREATE_ENTRY` for user/discovery/import setup, `ABORT` + `reauth_successful`/`reconfigure_successful` for reauth/reconfigure, plus proof that a duplicate or otherwise-disallowed second entry is rejected — require the test to assert that the flow aborts, but accept the integration's reason (e.g. `already_configured`). Options flows count too; they live in `options_flow.py`, which needs 100 % as well. 100% line coverage without these scenarios still fails.
- **docs-*** — confirm the required sections exist in the docs (`README.md` and `docs/`). An absent section is a finding.
- **brands** (bronze) — the images are in `custom_components/openwb2/brand/`, not in the `home-assistant/brands` repository: `icon.png` (256x256) and `icon@2x.png` (512x512). They must not be openWB's logo.
- **Everything else** — verify by reading the code against the rule doc.

Rules are cumulative and enforced at or above their own tier (e.g. `test-coverage` is Silver — it does not fail a Bronze claim). A `done` rule whose check fails is a finding; so is an `exempt` reason that masks an implementation gap rather than genuine non-applicability.

## 5. Report findings
Report the rules with issues and the rules you could not check. For each issue: the rule and the problem (non-compliance, over-claimed `done`, or invalid `exempt`), the evidence (measured result / tool output / file location), and the fix. For each unchecked rule: mark it unverified and say what is needed. State which checks you ran. If every rule you could check passes and nothing is left unverified, say so in one line.
