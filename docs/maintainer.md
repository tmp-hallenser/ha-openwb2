# Notes for the maintainer

## First push

1. Create an empty **public** repository `tmp-hallenser/ha-openwb2` on GitHub:
   no README, licence or `.gitignore`. The Marketplace check does not work on a
   private repository.
2. Give it what the Marketplace check asks for:
   - a description, e.g. "Unofficial Home Assistant integration for openWB 2.x
     over MQTT";
   - topics, e.g. `home-assistant`, `integration`, `openwb`, `mqtt`;
   - Issues switched on (Settings > General > Features).
3. Settings > Actions > General:
   - Workflow permissions: *Read repository contents and packages permissions*.
   - Leave *Allow GitHub Actions to create and approve pull requests* off.
   - *Require actions to be pinned to a full-length commit SHA*: on.
4. Settings > Advanced Security: switch on Dependabot alerts, Dependabot
   security updates, secret scanning and push protection.
5. Push `main` and wait until all five checks have run once. GitHub offers a
   check for the merge rule only after its first run.

## Merge rule on `main`

Settings > Rules > Rulesets > New ruleset > New branch ruleset:

1. Name `main`, enforcement status **Active**, bypass list empty.
2. Target branches > Add target > **Include default branch**.
3. Switch on these rules:
   - **Restrict deletions**
   - **Block force pushes**
   - **Require a pull request before merging**, with 0 required approvals,
     because you cannot approve your own pull request
   - **Require status checks to pass**, with **Require branches to be up to
     date before merging**, and these checks, each with *GitHub Actions* as
     its source: `Lint`, `Mypy`, `Tests`, `Hassfest`, `Marketplace`
4. Create, then test it: a direct `git push` to `main` must be rejected.

The names are the job names in `.github/workflows/ci.yml`. If a job is renamed,
change the rule too, or every pull request waits forever.

## What is pinned and what is not

- Actions are pinned to commits, Python packages to versions. Dependabot
  proposes updates once a week.
- The hassfest and Marketplace actions are pinned, but each starts a container image
  with a moving tag. These two checks can therefore change, and start failing,
  without a change in this repository. That is accepted: they are meant to
  follow current Home Assistant and its Marketplace.
- `requirements_test.txt` must stay consistent:
  `pytest-homeassistant-custom-component` decides the versions of Home
  Assistant, pytest, coverage and paho-mqtt. If Dependabot raises Home Assistant or
  paho-mqtt without it, the installation fails: close that pull request and wait for
  the matching version.
- All other packages follow the list of versions that Home Assistant ships. This is
  what `scripts/install_test_requirements.sh` is for; `pip install -r` alone can
  install packages that are too new, and then all tests fail.

## The weekly check of the topics

The workflow *Topics* fails if openWB no longer forwards a topic that the
integration uses. It names the topic; look into openWB's source for what took its
place. Exit code 2 means that the list could not be read, for example because
GitHub did not answer. GitHub sends an e-mail about a failed run, and switches
the schedule off after 60 days without activity in the repository; it can be
switched on again, and started by hand, under *Actions*.

## Releasing a version

Steps 1 to 4 are done on a branch, such as `release/2.4.0-alpha.2`.

1. The version is `<openWB major>.<openWB minor>.<ours>`. Set it in
   `custom_components/openwb2/manifest.json`; between releases it ends with `-dev`. Test versions are called
   `2.4.0-alpha.1` or `2.4.0-beta.1`.
2. In `CHANGELOG.md`, replace "Unreleased" by the version and the date.
3. Check that *What has been tested* in the README is true. For a version that is
   neither alpha nor beta, also remove its notice "This is an alpha version".
4. Run `make check` and `make test-broker`, push the branch and open a pull request. Merge it
   when all checks on GitHub have passed.
5. Set the tag on the merged commit on `main`, not on the branch. On GitHub, create a release with the tag `v<version>` on `main` and the text of the changelog.
   As long as there are only alphas and betas, do not mark them as *pre-release*: the
   Marketplace would pass over them and install the current state of `main` instead.
6. Install it from the Marketplace once, as a user would.
7. Set the next version with `-dev`, again with a pull request.

## Pull requests from forks

The Marketplace check looks at the *fork* in that case. It can fail there because forks
have Issues switched off or lack topics, not because of the change.
