# Releasing KokertechAI

The release for the current version (`0.43.1`) shipped through the normal
path: bump, verify, tag, push. Publishing the tag is the only trigger a
release needs — `workflow_dispatch` exists as a repair lever, not a step in
the routine.

- Workflow: `.github/workflows/release.yml` ("Release Standalone Windows Executable")
- Trigger: `push` of a tag matching `v*`
- Output: a **draft** GitHub release with `KokertechAI-Windows-x64.zip` and
  `KokertechAI-Windows-x64.zip.sha256`

## 1. Bump the version

`config.py::__version__` is the source of truth; `get_project_version()` reads
it first and only falls back to `CHANGELOG.md` or the `scripts/build_exe.py`
constants when it is unavailable. Change, in one commit:

| File | Change |
| --- | --- |
| `config.py` | `__version__ = "X.Y.Z"` |
| `CHANGELOG.md` | rename `[Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD`, add a fresh empty `[Unreleased]` |
| `scripts/build_exe.py` | the three `version_str` fallbacks, the `return` tuple, and the `create_version_info` defaults |
| `tests/test_config.py`, `tests/test_build_exe.py`, `tests/test_build_exe_metadata.py` | the pinned version assertions |
| `SECURITY.md` | the supported-versions row, if the minor series changed |
| `.github/workflows/release.yml` | the `tag_name` dispatch default (`vX.Y.Z`) |

Confirm the result before committing:

```bash
python -c "from scripts.build_exe import get_project_version; print(get_project_version())"
# ((0, 43, 1, 0), '0.43.1')
```

## 2. Verify locally

```bash
python scripts/run_all_gates.py --ci --strict
python scripts/run_parallel_chunked.py
```

CI runs **Python 3.11.9**; the developer venv is 3.14. A green local suite on
3.14 does not prove a green CI suite. Reproduce CI's interpreter before
tagging:

```bash
uv venv --python 3.11 _scratch/venv311
_scratch/venv311/Scripts/python.exe -m pip install --require-hashes --no-deps -r requirements.lock
_scratch/venv311/Scripts/python.exe scripts/run_parallel_chunked.py
```

Monolithic `pytest` over `tests/` is unsupported; the chunked runner is the
only valid full-suite invocation, and it enforces the test-count gate against
`tests/_baseline_test_count.json` (the count may grow, never shrink).

## 3. Green master before the tag

Commit the bump, push `master`, and wait for the "Pre-Flight Quality Gates"
run on that commit to pass. The release build runs the same gates; tagging a
red commit only wastes a 20-minute release run.

## 4. Tag and push

```bash
git tag vX.Y.Z          # lightweight, matching the existing tags
git push origin vX.Y.Z
```

The run's parity step asserts `tag == "v" + get_project_version()[1]`, so a
mismatched or annotated-wrong tag fails fast.

## 5. Watch the run and verify the artifacts

```bash
gh run list --workflow=release.yml --limit 1
gh run view <run-id> --log-failed
gh release view vX.Y.Z --json isDraft,assets --jq '.isDraft, .assets[] | "\(.name) \(.size)"'
```

The published zip's checksum asset must match GitHub's own digest for the
upload:

```bash
gh api repos/StallionNz/KokertechAI/releases/tags/vX.Y.Z --jq '.assets[] | "\(.name) \(.digest)"'
```

## 6. Publish the draft

Drafts are deliberate: the workflow never makes a release public on its own.
Review the generated notes, then:

```bash
gh release edit vX.Y.Z --draft=false
```

## 7. Build the local Windows artifacts (optional)

The zip is what GitHub serves; the installer is built on a Windows machine
with the packaging dependencies installed:

```bash
python scripts/build_exe.py --onedir      # dist/KokertechAI/ + frozen smoke test
python scripts/build_installer_exe.py     # dist/KokertechAI_Setup.exe + silent install/-boot smoke test
```

Both scripts fail the build if their smoke test fails, so a green exit code
means the bundle booted (`KOKERTECH_SMOKE_OK`) and, for the installer, that a
silent install produced a bootable `KokertechAI.exe`.

## Lessons that shaped this runbook

- **A tag-triggered run uses the workflow file at the tag, not at `master`.**
  `v0.43.1` was tagged on a commit whose `release.yml` pinned a
  `softprops/action-gh-release` SHA that does not exist upstream, so the
  publish job failed to resolve the action while every build step passed.
  The fix landed on `master` afterwards, which makes the tag one commit behind
  the workflow that actually published the assets. That is why the run had to
  be dispatched by hand with `-f tag_name=v0.43.1`. **Verify workflow changes
  are on the tagged commit before tagging.**
- **Never write an action pin from memory.** Resolve it first:

  ```bash
  gh api repos/OWNER/REPO/tags --jq '.[] | "\(.name) \(.commit.sha)"' | head -5
  gh api repos/OWNER/REPO/commits/<sha> --jq '.sha'   # 404 means the pin is wrong
  ```

- **Failures can be confined to one job.** `gh run list` reports the run, not
  the step: inspect `gh run view <id> --json jobs` before assuming the build
  broke.
- **A machine's Docker/tooling changes test behaviour.** The `execute_script`
  tests only passed because the local machine lacked Docker; the CI runner
  took the sandbox path and tried to pull an image. Tests that mock a backend
  should pin which backend they exercise.
