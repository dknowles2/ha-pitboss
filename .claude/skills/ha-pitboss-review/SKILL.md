---
name: ha-pitboss-review
description: Reviews changes to the ha-pitboss Home Assistant integration. Use when reviewing a pull request, a branch, or uncommitted changes in this repository. Covers what belongs in the pytboss library, Home Assistant entity conventions, and common verification mistakes in this repo.
---

# Review ha-pitboss changes

Adapted from Home Assistant Core's `ha-review` and `ha-integration-knowledge`
skills (Apache-2.0). Changed for a HACS custom component: the quality scale and
the core file paths do not apply here, and the sections about this repository
are new.

## Scope

Compare the branch and any uncommitted changes with the base branch. The base
branch here is `main`, not `dev`:

```sh
git diff "$(git merge-base origin/main HEAD)"
```

For a pull request, get context with `gh pr view` and `gh pr diff` first.

**Review only. Do not change the code that you review.** Report in the console by
default. Post to GitHub only when asked to, and follow "Posting a review" below.
Do not start subagents. This repository is small enough to review directly.

## 1. What belongs in pytboss: check this first

This integration is a small layer on top of
[pytboss](https://github.com/dknowles2/pytboss). Home Assistant Core has these
rules, and this repo has broken them twice:

> Integrations should be thin wrappers. Protocol parsing, device state
> machines, or other domain logic belong in a separate PyPI library, not in the
> integration itself.

> Integrations should not implement fixes or workarounds for limitations in
> libraries. Instead, the library should be updated to fix the issue.

**Flag any change that replaces one control board name with another.**
`control_board` comes from the prefix of the device ID, and describes the real
hardware:

```python
control_board = self._device_id.split("-")[0]
```

Both mistakes were one-line changes in the config flow that made a model
selectable, and both gave wrong data:

- `PBL2` grills used the definitions of `PBL3`. Their temperatures were converted
  to Celsius twice (225°F showed as 107).
- A proposed change used `PBL` for `LBL` grills. `LBL` frames are three bytes
  shorter, so fields would have been read from the wrong positions.

If a user cannot add a model, correct the problem in pytboss.

The table in [REVIEW.md](../../../REVIEW.md) shows which repo each type of
problem belongs to. In short, if the problem would also exist without Home
Assistant, it belongs in pytboss.

## 2. Home Assistant conventions

- Polling intervals are not user-configurable. Reject `scan_interval`,
  `update_interval`, or polling-frequency options in config flows.
- Do not let users set the config entry name in a config flow.
- `async_added_to_hass()` and `async_will_remove_from_hass()` must match. Each
  subscription that one adds, the other must remove.
- Do not declare attributes, properties, or methods again if the entity base
  class already has them. Do not add checks for possible changes to the base
  class.
- If Home Assistant's schema validation makes sure that a key exists, use
  `data["key"]`, not `.get("key")`. A wrong assumption then causes a clear error.
- Do not check values that Home Assistant already validates. Add a check only if
  a value is not validated, or if the code changes it in an unsafe way.
- Tests should not use the internal parts of the integration. Use the interfaces
  of Home Assistant.

## 3. Common verification mistakes in this repo

Each of these has caused a wrong review result before.

- **Run `mypy .`, not `mypy custom_components/pitboss`.** CI checks all
  files, and the shorter command does not find errors in `tests/`.
- **The tests run on all systems, including macOS.** If every test in a file fails
  on `bluetooth_adapters`, including tests for code that did not change, the
  `mock_bluetooth_adapter_history` fixture in `tests/conftest.py` no longer
  replaces everything that Home Assistant reads. Report that the fixture needs a
  change. Do not say that the cause is the local system.
- **Make sure that each test can fail.** A test that checks only that *some*
  models came back also passes when the behaviour in its name no longer exists.
  This is why the `PBL2` mistake was not found for so long. Check the values in
  pytboss directly:

  ```sh
  python -c "from pytboss import grills; print(sorted(g.name for g in grills.get_grills('PBL2')))"
  ```

- **`docs/SUPPORTED_GRILLS.md` is generated.** A person
  should not change it by hand. `update-grill-docs.yml` updates it when the
  `pytboss==` pin changes. Put a version bump in its own PR.

- **The pytboss version is pinned in two files, and CI reads only one.**
  `requirements.txt` sets the version that CI installs.
  `custom_components/pitboss/manifest.json` sets the version that Home Assistant
  installs for users. If a change uses a new pytboss attribute, check both:

  ```sh
  grep pytboss requirements.txt custom_components/pitboss/manifest.json
  ```

  If the versions are different, a change that needs the newer one passes all
  checks, but setup fails on users' systems with an `AttributeError`. Make sure
  that the attribute exists in the version that the *manifest* pins:

  ```sh
  git -C ../pytboss show <pinned-version>:pytboss/grills.py | grep <attribute>
  ```

## 4. Also review for

Code quality and consistency, bugs, performance, security, and test coverage.
Also check whether changes that users see need documentation.

## Output format

List each comment with its file and line, then give an overall assessment. Do not
list things that are correct.

```
Overall assessment: request changes.
- [CRITICAL] config_flow.py:88 - Remaps PBL2 to PBL3; belongs in pytboss
- [PROBLEM] coordinator.py:41 - Subscription is never removed
- [SUGGESTION] test_sensor.py:20 - Assertion passes even if the entity is absent
```

## Posting a review

Post a review only when asked. There are two problems to know about.

**`gh pr review` cannot add comments to lines.** It posts only a summary. To
comment on lines, POST the whole review in one call:

```sh
gh api --method POST repos/dknowles2/ha-pitboss/pulls/<N>/reviews --input review.json
```

```json
{
  "event": "REQUEST_CHANGES",
  "body": "summary",
  "comments": [
    {"path": "custom_components/pitboss/services.py", "line": 60,
     "side": "RIGHT", "body": "..."}
  ]
}
```

`event` is `COMMENT`, `APPROVE` or `REQUEST_CHANGES`. Each `line` must be
a line in the diff. If one is not, GitHub rejects the whole call.

**Contributors' branches are in forks.** Thus `gh api .../contents?ref=<branch>`
returns 404, and you cannot use it to check line numbers. Fetch the PR first, then
read the files from it:

```sh
git fetch origin pull/<N>/head:pr-<N>
git show pr-<N>:custom_components/pitboss/services.py | grep -n ...
```

Check each line number before you post. A wrong line number makes the review look
careless.

Start the summary with what you verified, and then give the problems. This is
especially important for an outside contributor. For each problem, suggest a
specific correction.
