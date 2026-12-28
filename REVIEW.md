# Reviewing changes to ha-pitboss

This integration is a small Home Assistant layer on top of
[pytboss](https://github.com/dknowles2/pytboss). pytboss does all the protocol
work, and `requirements.txt` pins its version. That repo has its own
`REVIEW.md`, which describes the same division of work.

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to fork the repo and open a PR.
This document tells you *which repo* a change belongs in.

## What belongs here

Only the Home Assistant part:

- The config and options flows (`config_flow.py`)
- The update coordinator and its polling (`coordinator.py`)
- The entity platforms (`climate`, `sensor`, `binary_sensor`, `switch`, `light`,
  `number`) and their names, units, device classes, and registry entries
- Translations

## What does not belong here

The data format, the commands, the control boards, and the list of models. If a
change would also be correct without Home Assistant, it belongs in pytboss.

## Deciding which repo a bug belongs to

| Symptom | Repo |
| --- | --- |
| An entity is missing, has the wrong name, or has the wrong unit | here |
| Setup steps, options flow, reauthentication, discovery text | here |
| Polling frequency, availability, coordinator behaviour | here |
| A grill can be discovered but not added | pytboss (definitions) |
| Temperatures are wrong, doubled, or different by a constant | pytboss (board parsing) |
| A model is missing from the list | pytboss (definitions) |
| A command does nothing | pytboss |

This repo cannot correct the behaviour of the grill itself.

## The mistake to look for

**Never correct a protocol problem by changing one control board name to another
here.**

This mistake was made twice. Both times, the change *appeared* to work:

- `config_flow.py` contained `if control_board == "PBL2": control_board =
  "PBL3"`, because pytboss had no `PBL2` definitions. Users could then select
  the grill, but its Celsius temperatures were wrong. `PBL3` converts Fahrenheit
  to Celsius, and `PBL2` does not. Setpoints were converted twice, so 225°F
  showed as 107. #315 removes this code.
- #258 proposed to use the board `PBL` for grills with the BLE prefix `LBL`, so
  that users could add them. `LBL` frames are three bytes shorter than `PBL`
  frames. Each field after the missing bytes would have been read from the wrong
  position. New definitions in pytboss replaced this proposal.

You can recognize this mistake in the same way each time. A one-line change in
the config flow makes a model selectable, but no code was added to parse its
data. The board that a grill advertises describes the real hardware. If the
board is not supported, add support in pytboss.

`control_board` comes from the prefix of the device ID:

```python
control_board = self._device_id.split("-")[0]
```

Use this value without changes. This is why `pytboss.PitBoss` accepts
`control_board=`. Some models were sold with two generations of board that use
different data formats. If you omit the argument, pytboss uses the vendor's most
recent board, which can be the wrong one. A device ID that a user types can have
no prefix. Decide what to do in that case, and do not assume a value.

## Generated files

`scripts/generate_grill_docs.py` makes `docs/SUPPORTED_GRILLS.md` from the
installed pytboss version. Do not edit the file by hand, and do not include it
in a version bump PR. `.github/workflows/update-grill-docs.yml` updates and
commits it when the `pytboss==` pin in `requirements.txt` changes. You can also
start that workflow manually with `workflow_dispatch`.

That workflow pushes directly to `main`. The `Main` ruleset normally rejects
such a push with the error `GH013: Repository rule violations`. Deploy keys can
bypass the ruleset, but the GitHub Actions app cannot. Thus the `GITHUB_TOKEN`
of a workflow cannot push to `main`. The job clones the repo with a deploy key
that has write access. The private key is a secret of the `docs` environment,
and only `main` can use that environment.

**Be careful when you add another deploy key with write access.** It can also
bypass the ruleset, with no warning. The rulesets API gives the bypass to all
deploy keys, not to one key.

`release.yml` sets the `version` in `manifest.json` when a release is published.
In the repo, it is always `0000.0.0`.

## Release versions

Releases use CalVer, with the format `YYYY.M.PATCH`. The month has no leading
zero (`2026.8.1`). Release Drafter understands only SemVer. It reads the last
published release as major/minor/patch and increases the patch number. That is
correct during one month. It is wrong from the first day of the next month,
because the action never changes the year or the month.

Thus `release-drafter.yml` calculates the version with
`scripts/calver_version.py`. It gives the result to the action in the `version`
input, which replaces the action's own calculation. The year and month come from
today's date. The patch number continues from the last *published* release only
if that release is in the same month. Because of this, the version of a draft
does not increase on each push to `main`.

No check fails when the version is wrong. The draft is created and CI passes.
The wrong month is visible only when the release is published. For example, a
draft from August 2026 still had the version `2026.8.2` in late November. If an
open draft shows an old month, the next push to `main` or the next daily run
corrects it. You do not have to change it by hand.

The daily run also adds merges that started no push run. This happens when
`auto-merge.yml` merges a Dependabot PR with `GITHUB_TOKEN`.

In the same workflow, Claude writes the description of the draft for grill
owners. It uses the descriptions of the PRs in the release. The list from
Release Drafter is below it, in a collapsed changelog. The workflow saves the
draft one time, when the notes are complete, so you can publish it at any time.

A daily run does nothing if the version and the list of PRs are the same. Other
runs write the notes again from the beginning, and remove changes that you made
to the draft by hand. Thus make such changes after the last merge, immediately
before you publish. To write the notes again, start the workflow by hand.

This step needs the Actions secret `CLAUDE_CODE_OAUTH_TOKEN`. If Claude writes
no notes, the draft keeps its old notes, the run fails, and the next daily run
tries again. A new draft gets the simple list instead.

## Testing

CI runs these commands, and a PR must pass them:

```sh
uv run pytest
uv run ruff check .
uv run mypy .
```

Run `mypy .`, not `mypy custom_components/pitboss`. CI checks all files, and the
shorter command does not find errors in `tests/`.

The tests run on all systems, including macOS. `mock_bluetooth_adapter_history`
in `tests/conftest.py` replaces the part of the `bluetooth` component that needs
Linux. If *every* test in a file fails on `bluetooth_adapters`, including tests
that you did not change, extend that fixture. Do not assume that the problem is
your system.

When a test checks pytboss data, make sure that the test can fail. Print the
same values directly:

```sh
python -c "from pytboss import grills; print(sorted(g.name for g in grills.get_grills('PBL2')))"
```

A test that checks only that "some models came back" also passes when the
behaviour in its name no longer exists. This is why the `PBL2` mistake was not
found for so long.

## Version bumps

Protocol corrections come to this repo in a pytboss release:

1. pytboss is released.
2. Change the pin in **both** files. Do this in a separate PR, without code that
   needs the new version:

   - `requirements.txt` sets the version that CI installs.
   - `custom_components/pitboss/manifest.json`, in the `requirements` array,
     sets the version that Home Assistant installs for users.

3. After you merge the PR, `docs/SUPPORTED_GRILLS.md` is updated automatically.

**Always change both pins.** If you change only `requirements.txt`, CI tests one
version and users run another. You do not see the problem until the code uses
something that the old release does not have. All checks then pass, but setup
fails on users' systems with an `AttributeError`. This happened with 2026.8.2.
`requirements.txt` was changed, but `manifest.json` was not. PR #333 then used
`Grill.has_mpc`, which users did not have.

Dependabot changes only `requirements.txt`. On its PRs,
`sync-manifest-version.yml` then commits the same version to `manifest.json`. The
workflow does not run on other PRs. When you review a version bump, always
compare the two values with each other:

```sh
grep pytboss requirements.txt custom_components/pitboss/manifest.json
```

If a change here needs a pytboss version that is not released yet, write that in
the PR, and merge the PRs in order. Until the release, CI fails on the PR, and
the failure looks like an error in the change.

The same applies when a pytboss change is merged but not released. A PR that
uses a new attribute must wait for the release *and* for the version bump. CI
and GitHub cannot show this dependency, so write it in the PR.
