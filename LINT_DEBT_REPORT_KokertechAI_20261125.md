# Lint Debt Report — KokertechAI

**Date:** 2026-11-25
**Tool:** ruff 0.16.8, rules from `ruff.toml` (`F`, `E722`, `B`, `S`, `DTZ`, `BLE001`, `C901`, `T201`)
**Data:** `python -m ruff check . --no-cache --output-format json`
**Gate:** `scripts/assert_no_new_lint.py` (baseline: `scripts/lint_baseline.json`)

**Status: 820 → 0 open findings.** `python -m ruff check . --no-cache` prints
`All checks passed!`, and Gate 7 reports `0 baselined, 0 new`.

## 1. Where the 820 went

| Batch | Findings | Mechanism |
|---|---:|---|
| Earlier batches & P0 fixes | 215 | The 175-site `BLE001` sweep, the `B904`/`F841`/`B007`/`F811`/`B009`/`S112` correctness tranche, import cleanup, and the 11-finding P0 batch (§3). |
| `F401` sweep (step 2) | 195 | 192 imports removed with `ruff --fix`; 3 re-export surfaces kept under documented noqas. |
| Test hygiene (step 3) | 86 | `S108`/`F841`/`F811`/`S306`/`B017`/`S604`/`B011` fixed in code. |
| Documented sign-offs (step 4) | 164 | Per-site noqa with a reason; no statement, expression, or ordering changed. |
| Timestamp policy (step 5) | 67 | Routed through one new helper, `time_utils.py`; emitted text is byte-identical. |
| Print policy (step 6) | 42 | 41 via per-file ignores scoped to entrypoints, 1 documented noqa. |
| Loop/`zip`/complexity/bind (step 7) | 42 | 19 loop-variable renames, 3 `zip(strict=True)`, 20 documented noqas. |
| Stale ruff-cache artifacts | 9 | Did not reproduce under `--no-cache`. |
| **Total** | **820** | |

Final state by scope: **0 findings across 0 files** — Runtime modules 0, Tooling &
CI scripts 0, Test harness 0, Tests 0.

> Gate 7 was clean at every checkpoint. The previously reported
> `tabs/settings_tab.py:2836 [C901]` entry never reproduced under `--no-cache`;
> it was a stale-cache artifact, not a real violation.

## 2. Priority model

| Tier | Definition | Open | Closed |
|---|---|---:|---:|
| **P0** | Security-relevant or trust-boundary behaviour | 0 | ✅ all |
| **P1** | Correctness, data semantics, or silent-failure risk | 0 | ✅ all |
| **P2** | Hygiene and policy (dead imports, print policy, loop/style) | 0 | ✅ all |
| **Unclassified** | Bandit/test-only rules | 0 | ✅ all |

Tiering was about **decision urgency**, not effort. Every P0 entry that turned out
to be a false positive was reviewed and signed off in step 4 rather than silently
baselined.

> **Timezone policy (2026-11-25).** All 67 `DTZ` findings route through
> `time_utils.py`. Instant arithmetic uses `utc_now()` / `utc_stamp_from_epoch()`;
> storage and display use `local_stamp*()`, which derive the naive local wall
> clock from an explicit UTC instant and emit exactly the same bytes as the
> `datetime.now()` calls they replaced — no stored value, log line, filename or
> audit record changed, so no data migration was needed. Unifying the *stored*
> format on UTC remains a schema migration: `vault/search.py`, `vault/journal.py`
> and `vault/graph.py` already parse stored stamps as **UTC** while the writers
> emit **local** wall clock. That inconsistency is the tracked follow-up (§10),
> not something to paper over with noqas.

## 3. P0 — security & trust boundary (0 open)

| Rule | Open | Owner modules | Assessment | Action |
|---|---:|---|---|---|
| `S603` | 0 ✅ | Root `git_tracker.py` (5), CLI (4), GUI shell `app_lifecycle.py` (1), Inference `docker_sandbox.py` (1), tests (7) | All 18 sites pass list argv with no `shell=True`. | **Signed off:** each site annotated with its argv provenance — `GIT_EXECUTABLE` resolved via `shutil.which`, `_validate_api_cmd_args`, `[sys.executable, path]`, or the fixed argv of the repo script under test. |
| `S608` | 0 ✅ | Vault (10), Tooling `vault_maintenance.py` (4), Web bridge `kokerpro_fastapi.py` (2), test (1) | Every site interpolates module literals, `int()`-derived values, `'?'` placeholders, or names validated against `_FTS_TABLES`; all values use `?` parameters. | **Signed off:** annotated per site. `vault/graph.py`'s existing `# noqa: S608` sat on the last line of an implicit concatenation and never applied — moved to the expression's first line. |
| `S306` | 0 ✅ | Test harness `conftest.py` (1), tests (7) | `tempfile.mktemp` in fixtures — TOCTOU race, test-only. | **Fixed:** every site creates a private `mkdtemp()` directory and removes it afterwards. |
| `S607` | 0 ✅ | Root `git_tracker.py` (5), test (1) | `git` resolved through `PATH`; PATH-hijack risk on a shared machine. | **Fixed:** `GIT_EXECUTABLE = shutil.which("git") or "git"` resolved once at import; all eight call sites use it. |
| `S310` | 0 ✅ | CLI `cli/commands.py` (2), Tooling `scripts/ci_tabs_alert.py` (2) | `urlopen` on a user-supplied fetch URL and a CI webhook URL. | **Fixed:** the CLI validates the entry URL and every redirect hop; the CI webhook rejects non-HTTP(S) schemes in `_validated_webhook_url`. |
| `S324` | 0 ✅ | Tests `test_ai_base.py` (2) | Tests reimplement the production cache-key `md5` — not a security boundary. | **Signed off:** annotated; production already passes `usedforsecurity=False`. |
| `S602` | 0 ✅ | CLI `/pipe` (1) | Deliberate `shell=True` for a user-requested shell command. | **Signed off:** annotated at the call; the env scrub and 30 s timeout are unchanged. |
| `S302` | 0 ✅ | Tooling `scripts/decompile_from_pyc.py` (1) | `marshal.loads` on a local `.pyc` — the tool's purpose. | **Signed off:** annotated. |
| `S314` | 0 ✅ | Services `prompt_service.py` | `ET.fromstring` on model output wrapped in `<root>`. | **Fixed:** DTD/entity declarations are rejected before the stdlib parser runs. |

## 4. P1 — correctness & silent failure (0 open)

| Rule | Open | Owner modules | Action |
|---|---:|---|---|
| `C901` | 0 ✅ | Tooling (5), Inference (2), CLI (2), Orchestration (2), Web bridge (1), GUI shell (1), GUI tabs (1), Services (1), Sensory (1) | **Signed off per function:** all 16 sites (complexity 31–145) carry a `# noqa: C901 — legacy god-function; decomposition tracked in §10`. Refactoring `create_app` (145) or `_read_expression` (92) is not a lint fix; the per-function noqa keeps the rule enforcing on every *new* function in those files, unlike raising `max-complexity`. |
| `DTZ005` | 0 ✅ | Vault (14), CLI (16), Orchestration (13), GUI shell (7), Root (4), Tooling (4), Services (2), Inference (1) | **Fixed:** routed through `local_stamp()` / `local_stamp_str()`; emitted text is byte-identical. |
| `DTZ006` | 0 ✅ | Orchestration `auto_logger.py` (3), CLI `cli/session.py` (1) | **Fixed:** `local_stamp_from_epoch()` for display stamps and `utc_stamp_from_epoch()` for the two duration deltas, now computed entirely in UTC. |
| `DTZ007` | 0 ✅ | Vault `memory_vault.py` (1) | **Fixed:** `parse_local_stamp()` returns an aware local datetime, matching the aware `local_now()` it is compared against. |
| `DTZ003` | 0 ✅ | Services `tool_use_agent.py` (1) | **Fixed:** `utc_now().isoformat().replace("+00:00", "Z")` — the audit-log string is unchanged. |
| `B905` | 0 ✅ | Vault (1), Plugin `classify_intent.py` (1), test (1) | **Fixed with `strict=True`:** all three pair sequences that are equal-length by construction — `top_idx`/`top_ids` derive from one index array, `predict_proba` emits one column per class, and `zip(*CONTEXT_SECTIONS)` unpacks fixed 2-tuples. A future length mismatch is now a loud error rather than silent truncation. |
| `S110` | 0 ✅ | Tests (39), Root harness `conftest.py` (28), Orchestration (5), GUI shell (4), Vault (3), Inference (3), Tooling (3), Sensory (2), Root other (1) | **Signed off:** 21 sites already carried `# noqa: BLE001 — reason` and now list `S110` as well; the rest got a per-cluster reason. No statement changed. |
| `F841` | 0 ✅ | Tests (37), Tooling (3) | **Fixed:** 30 by `ruff --fix --unsafe-fixes` after diff review (calls retained, bindings dropped); 10 hand-edited. |
| `BLE001` | 0 ✅ | Tooling (21), Root `_smoke_test.py` (1) | **Signed off:** each site annotated with its reporting contract — exit code, per-item report, or alerting that must not abort the run. |
| `S101` | 0 ✅ | Tooling `scripts/ci_tabs_regression.py` (12) | **Signed off:** the assert is the gate's intended failure signal and CI never runs the script under `-O`. |
| `B023` | 0 ✅ | Test `test_tab_qt_interface.py` (1) | **Signed off:** the closure is invoked synchronously inside the same iteration. |
| `F811` | 0 ✅ | Tests (3) | **Fixed:** removed the duplicate tail in `test_hotkey_system.py` and the obfuscated first copy in `test_session_browser_tab.py`; both had shadowed tests that never ran. |

## 5. P2 — hygiene & policy (0 open)

| Rule | Open | Owner modules | Action |
|---|---:|---|---|
| `T201` | 0 ✅ | `subagents/` (15), `_smoke_test.py` (13), `Discovery.py` (5), `kokertech_terminal.py` (5), `mcp_server.py` (2), `tests/_gen.py` (1), `keepalive_helper.py` (1) | **Policy, applied in `ruff.toml`:** stdout is the product for entrypoints and diagnostic tools, so `_smoke_test.py`, `Discovery.py`, `kokertech_terminal.py`, `mcp_server.py` and `subagents/**` are ignored per file with a comment each; `tests/**` now includes `T201`. The single library hit — `keepalive_helper.py`'s fallback write after *logging itself* raised — got a line-level noqa so the rule stays active for the rest of that module. No print was converted to logging, because every site is user-facing output; `mcp_server.py`'s stdio path emits nothing on stdout, so the JSON-RPC transport is unaffected. |
| `B007` | 0 ✅ | Tests (15), Tooling (4) | **Fixed:** 17 renamed by ruff's own span-aware fix (`i` → `_i`, `key` → `_key`, …), 2 hand-renamed where the fix declined (`for i in range(3)` → `for _ in range(3)`, and the first of two identically shaped loops in `test_settings_tab.py`, where only the second uses `key`). |
| `F401` | 0 ✅ | — | **Closed:** 192 imports removed; 3 kept under documented re-export noqas. `cli/commands.py`'s re-export surface was restored and declared in `__all__`. |
| `S311` | 0 ✅ | Inference `ai_base.py` (1), Orchestration `kokertechController.py` (1) | **Signed off:** non-security randomness — retry jitter and mock-mode text selection. |

## 6. Unclassified (0 open)

| Rule | Open | Owner | Note |
|---|---:|---|---|
| `S104` | 0 ✅ | Tests `test_mcp_server.py` | **Signed off:** all four hits are `"0.0.0.0"` *string literals* fed to the `--host` argument parser (two inputs, two assertions). Nothing binds a socket, so loopback is not applicable; each line carries `# noqa: S104 — parser test input; no socket is bound`. |
| `S108` | 0 ✅ | Tests | **Fixed:** the 29 mock/fixture paths never touch disk, so they use ordinary relative fixture paths. |
| `B017` | 0 ✅ | Tests `test_models.py` | **Fixed:** asserts `pydantic.ValidationError`, which is what the frozen/constrained models actually raise. |
| `F402` | 0 ✅ | — | Cleared with the unused `call` import it shadowed. |
| `S604` | 0 ✅ | Tests `test_safe_subprocess.py` | **Fixed:** annotated per site — the flag is the input being rejected / never forwarded to `Popen`. |
| `B011` | 0 ✅ | Tests `test_hotkey_system.py` | **Fixed:** `assert False` replaced with `self.fail(...)`. |

## 7. Sign-off ledger

Zero findings means **no unaddressed violation**, not "no legacy code". 185 sites
carry a documented noqa with a written reason, and that is the debt a future
reader should treat as open design work:

| Rule | Sites | Why it is a sign-off, not a fix |
|---|---:|---|
| `S110` | 88 | Teardown/cleanup guards whose failure must not mask the real error; 21 merged into existing `BLE001` reasons instead of a second comment. |
| `BLE001` | 22 | Script entrypoints whose reporting contract is an exit code or per-item report. |
| `S603` | 18 | List argv with no `shell=True`; annotated with argv provenance. |
| `S608` | 17 | Interpolation of module literals, `int()` values, `'?'` placeholders or `_FTS_TABLES`-validated names; values always parameterised. |
| `C901` | 16 | Legacy god-functions (31–145); decomposition is real work, tracked in §10. |
| `S101` | 12 | The CI gate's intended failure signal; CI never runs it under `-O`. |
| `S104` | 4 | Parser test inputs, not binds. |
| `S324` / `S311` | 2 / 2 | Test-only md5; non-security randomness. |
| `S602` / `S302` / `B023` / `T201` | 4 | Deliberate `shell=True`; `marshal` on a local `.pyc`; synchronous closure; last-resort stderr after logging raised. |

**New code is held to the full rule set.** No rule was disabled globally and
`max-complexity` was not raised, so a new print, naive `datetime`, bare
`except`, or 31-branch function in any of these files still fails the gate.

## 8. Recommended sequence — complete

1. ✅ **P0 real fixes** — `S310` scheme validation, `S314` XML hardening, `S607` git resolution: 11 findings.
2. ✅ **`F401` sweep** — 192 imports removed; re-export surfaces and two test probe imports kept under documented noqas.
3. ✅ **Test-only hygiene** — 86 findings closed; the Test suite dropped from 153 to 71.
4. ✅ **Documented sign-offs** — 164 findings closed with per-site reasons: `S110` 88, `BLE001` 22, `S603` 18, `S608` 17, `S101` 12, `S324` 2, `S311` 2, `S602`/`S302`/`B023` 1 each. Comments only.
5. ✅ **Timestamp policy** — 67 findings closed through one helper, `time_utils.py`; instant math is UTC-aware and stored/displayed strings are unchanged.
6. ✅ **Print policy** — 42 `T201` findings closed: per-file ignores scoped to entrypoints with a comment each, plus one line-level noqa for the library fallback in `keepalive_helper.py`.
7. ✅ **`C901` + `B007` + `B905` + `S104`** — 42 findings closed: 19 renames, 3 `zip(strict=True)`, 20 documented noqas.

Verification at close: `ruff check . --no-cache` → **All checks passed**; Gate 7 →
**0 baselined, 0 new**; `ast.parse` over every touched module; module-import smoke
of the 21 files that gained `time_utils` imports plus the four `scripts/` entrypoints
(executed with `sys.path[0]` forced to `scripts/`, proving the new bootstrap line
precedes the helper import); focused pytest across every touched test file and
module → **808 passed, 1 skipped**.

## 9. Reproduce

```bash
# Everything (must print "All checks passed!")
python -m ruff check . --no-cache

# Per-rule statistics
python -m ruff check . --statistics

# Baseline gate (fails only on NEW violations)
python scripts/assert_no_new_lint.py

# Confirm a sign-off still applies after an edit
python -m ruff check . --no-cache --select C901 --output-format concise
```

## 10. Remaining follow-ups

1. **Reset `scripts/lint_baseline.json`.** It still holds 820 keys, while the gate
   now matches 0. A stale key `(path, code, enclosing symbol)` would let a
   *reintroduced* violation in that same file/symbol pass silently, so the
   baseline should be regenerated empty (`--rebaseline`) once the owner accepts
   the gate going fully strict. Deliberately not done here: that is a policy
   change to the gate, not part of closing the findings.
2. **Unify vault timestamps on UTC.** Readers already parse stored stamps as UTC
   while writers emit local wall clock (§2). Fixing it means changing the stored
   format and back-filling existing rows — a schema migration with a
   compatibility path for old rows.
3. **Decompose the 16 `C901` functions**, worst first: `kokerpro_fastapi.create_app`
   (145), `scripts/decompile_from_pyc._read_expression` (92) and `decompile_body`
   (75). Each is a refactor with its own test surface, best done when that file is
   touched for a feature reason.
4. **Keep the `T201` ignores narrow.** They are per file, not per directory tree,
   except `subagents/**` and `tests/**`; if a new module starts printing as a
   debugging aid, it should fail the gate rather than be added to the list.
