"""Chunked-parallel test runner — the KNOWN_FAILURES Group 5 operating mode.

Why this exists (2026-09-22):
  Full-suite monolithic parallel runs (pytest-xdist) crash with INTERNALERROR
  once the collection set reaches ~35 files per worker (xdist workers each
  collect the ENTIRE set). 10 and 20 files/worker are green; >=35 crashes
  deterministically regardless of -n, capture mode, or Qt platform. This is
  the Python 3.14 / pytest capture-fd poisoning documented in pytest.ini
  (upstream pytest#14528), proven to bind inside xdist workers too.

Rules encoded here (all measured, see the known-failures operating notes):
  1. <= 15 files per chunk (measured safe bound: 20; margin for churn).
  2. Heavy-integration files (keyboard hooks, web servers, subprocess
     spawners) run in their own trailing chunk — belt-and-suspenders on top
     of the conftest _no_onboarding_modal guard.
  3. Resource-heavy files (ISOLATED) run ALONE with a capped worker count
     (trailing `-n N`, last -n wins) — added 2026-10-04 after
     test_stress_integration.py crashed its 15-file chunk with `MemoryError:`
     + `[gw1] node down` under `-n auto`. Tuned to `-n 0` (serial): under
     `--dist loadscope` a single file is one worker anyway, so serial is both
     fastest and lowest-memory (measured 29.6s / 667 MB vs 32.9s / 2186 MB at
     -n 2).
  4. Deterministic order (sorted); each chunk a fresh pytest process.
  5. Full-run baseline gate: verifies aggregate test count against
     tests/_baseline_test_count.json and pytest.ini test_drop_threshold so
     chunked runs cannot silently pass when test files are dropped.

Per chunk: fresh log in _scratch/chunked_runs/chunk_NN.log, wall time,
pass/fail/skip counts parsed from the pytest summary, and FAILED test names
collected for classification. A chunk exceeding CHUNK_TIMEOUT_S is
tree-killed and marked as an infra problem — a wedged chunk must never
wedge the whole run.

Usage:
  python -X utf8 scripts/run_parallel_chunked.py              # all chunks
  python -X utf8 scripts/run_parallel_chunked.py --start 3    # resume from chunk 3

Exit code: 0 = no infra problems (test failures are listed, not infra);
           1 = at least one infra-problem chunk (crash or timeout).
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
LOG_DIR = os.path.join(ROOT, "_scratch", "chunked_runs")

CHUNK_SIZE = 15
CHUNK_TIMEOUT_S = 900
HEAVY = (
    "test_hotkey_system.py",
    "test_hotkey_controller_plugin_integration.py",
    "test_kokerpro_web.py",
    "test_git_tracker.py",
    "test_git_tracker_tab.py",
)

ISOLATED = {
    "test_stress_integration.py": 0,
}

_SUMMARY_LINE_RE = re.compile(
    r"^(?:=+\s*)?(\d+\s+(?:passed|failed|skipped|errors?|xfailed|xpassed|warnings?|deselected).*?\s+in\s+[\d.]+s(?:\s*\([^)]+\))?)\s*(?:=+)?\s*$",
    re.MULTILINE,
)


def build_chunks():
    """Return a list of {"files": [...], "workers": int|None} chunk dicts.

    workers=None means `-n auto` for that chunk (passed explicitly on the
    command line, because pytest.ini's default is deliberately serial); an int
    caps the worker count for that chunk via `-n N`.
    """
    files = sorted(os.path.basename(p) for p in glob.glob(os.path.join(TESTS, "test_*.py")))
    heavy = [f for f in files if f in HEAVY]
    isolated = [f for f in files if f in ISOLATED]
    light = [f for f in files if f not in HEAVY and f not in ISOLATED]
    chunks = [{"files": light[i:i + CHUNK_SIZE], "workers": None}
              for i in range(0, len(light), CHUNK_SIZE)]
    if heavy:
        chunks.append({"files": heavy, "workers": 0})
    # Each isolated file runs alone, with its own capped worker count.
    for f in isolated:
        chunks.append({"files": [f], "workers": ISOLATED[f]})
    return chunks


def kill_tree(pid):
    """Kill a process and its children (xdist workers are grandchildren)."""
    if os.name == "nt":
        taskkill_bin = shutil.which("taskkill") or "taskkill"
        subprocess.run([taskkill_bin, "/F", "/T", "/PID", str(pid)],  # noqa: S603, S607
                       capture_output=True)
    else:
        import signal
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_chunk(i, chunk):
    """Run one chunk; returns (exit_code_or_None, elapsed_s, log_path).

    chunk is a {"files": [...], "workers": int|None} dict. Parallelism is
    requested HERE, not inherited from pytest.ini (whose default is serial so
    that a bare `pytest` cannot crash an xdist worker): workers=None requests
    `-n auto`, an int requests `-n N`. `--dist loadscope` keeps module-scoped
    fixtures in one worker in every mode.
    """
    log_path = os.path.join(LOG_DIR, f"chunk_{i:02d}.log")
    cmd = [sys.executable, "-X", "utf8", "-m", "pytest", "-q", "--tb=line",
           "-rf", "-p", "no:cacheprovider"]
    workers = "auto" if chunk["workers"] is None else str(chunk["workers"])
    cmd += ["-n", workers, "--dist", "loadscope"]
    cmd += [os.path.join("tests", f) for f in chunk["files"]]
    t0 = time.monotonic()
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)  # noqa: S603
        try:
            rc = proc.wait(timeout=CHUNK_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            kill_tree(proc.pid)
            rc = None  # None == timeout == infra problem
    return rc, time.monotonic() - t0, log_path


def parse_log(path):
    """Extract counts + FAILED names from the trailing pytest summary footer."""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()

    summary_matches = _SUMMARY_LINE_RE.findall(text)
    summary = summary_matches[-1] if summary_matches else ""

    def count(pattern):
        if not summary:
            return 0
        hits = re.findall(pattern, summary)
        return int(hits[-1]) if hits else 0

    return {
        "passed": count(r"(\d+)\s+passed"),
        "failed": count(r"(\d+)\s+failed"),
        "skipped": count(r"(\d+)\s+skipped"),
        "errors": count(r"(\d+)\s+errors?"),
        "xfailed": count(r"(\d+)\s+xfailed"),
        "xpassed": count(r"(\d+)\s+xpassed"),
        "failed_names": re.findall(r"^FAILED (tests/\S+)", text, re.M),
        "internalerror": "INTERNALERROR" in text,
    }


def _read_drop_threshold(root_dir: str = ROOT) -> int:
    ini_path = Path(root_dir) / "pytest.ini"
    if ini_path.is_file():
        m = re.search(r"^\s*test_drop_threshold\s*=\s*(\d+)", ini_path.read_text(encoding="utf-8", errors="replace"), re.M)
        if m:
            return int(m.group(1))
    return 5


def assert_full_suite_test_count(total_collected: int, root_dir: str = ROOT) -> tuple[bool, str]:
    """Verify aggregate test count across all chunks against tests/_baseline_test_count.json."""
    baseline_path = Path(root_dir) / "tests" / "_baseline_test_count.json"
    if not baseline_path.is_file():
        # Fail CLOSED: a deleted baseline used to disable the gate silently,
        # which is the one failure mode the gate exists to prevent.
        return False, (
            f"[test-count gate] Baseline missing at {baseline_path}; the count "
            "gate is offline. Restore/commit the baseline (or seed it locally "
            "with KOKERTECH_UPDATE_TEST_BASELINE=1)."
        )

    if os.environ.get("KOKERTECH_UPDATE_TEST_BASELINE") == "1":
        # Refused under CI: a PR must not be able to lower the baseline it is
        # measured against. Re-seeding is a local act with a committed diff.
        if os.environ.get("CI"):
            return False, (
                "[test-count gate] KOKERTECH_UPDATE_TEST_BASELINE ignored under "
                "CI; re-seed locally and commit tests/_baseline_test_count.json."
            )
        baseline_path.write_text(
            json.dumps({"count": total_collected, "updated": "auto"}, indent=2),
            encoding="utf-8",
        )
        return True, f"[test-count gate] Baseline UPDATED to {total_collected} ({baseline_path})"

    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        expected = int(baseline.get("count", 0))
    except (json.JSONDecodeError, ValueError, KeyError, OSError) as err:
        return False, f"[test-count gate] Baseline unreadable at {baseline_path}: {err}"

    threshold = _read_drop_threshold(root_dir)
    drop = expected - total_collected
    if drop > threshold:
        return False, (
            f"Test-count CI gate FAILED: expected ~{expected} tests, got {total_collected} "
            f"(drop of {drop} exceeds threshold of {threshold}; baseline={baseline_path})."
        )
    if drop > 0:
        return True, (
            f"[test-count gate] Test count {total_collected} vs baseline {expected} "
            f"({drop} fewer — within threshold of {threshold})."
        )
    return True, f"[test-count gate] Test count {total_collected} >= baseline {expected} (OK)."


def _print_log_excerpt(path, max_lines=25):
    """Echo the tail of a failing chunk log so CI output carries the traceback.

    The chunk logs live only on the runner; without this the CI log shows
    counts and FAILED names but never the assertion or stack that caused
    them, making remote failures undiagnosable.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as err:
        print(f"    (chunk log unreadable: {err})", flush=True)
        return
    tail = [line for line in lines if line.strip()][-max_lines:]
    print(f"    --- last {len(tail)} lines of {os.path.basename(path)} ---", flush=True)
    for line in tail:
        _safe_print(f"    {line}")


def _safe_print(text):
    """Print text without letting an unencodable character abort the run.

    CI consoles are cp1252; a chunk log containing an emoji raised
    UnicodeEncodeError from inside the failure reporting and killed the
    runner before the remaining chunks ran.
    """
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(text.encode(encoding, "replace").decode(encoding, "replace"), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=0, help="chunk index to start from")
    args = ap.parse_args()

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.makedirs(LOG_DIR, exist_ok=True)
    chunks = build_chunks()

    totals = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0, "xfailed": 0, "xpassed": 0}
    all_failed_names = []
    infra_chunks = []

    for i, chunk in enumerate(chunks):
        if i < args.start:
            continue
        workers = chunk["workers"] if chunk["workers"] is not None else "auto"
        print(f"===== CHUNK {i:02d} ({len(chunk['files'])} files, -n {workers}) =====",
              flush=True)
        rc, elapsed, log_path = run_chunk(i, chunk)
        res = parse_log(log_path)
        for k in totals:
            totals[k] += res.get(k, 0)
        all_failed_names.extend(res["failed_names"])

        if rc is None:
            infra_chunks.append((i, f"TIMEOUT after {CHUNK_TIMEOUT_S}s (tree killed)"))
            verdict = "INFRA:TIMEOUT"
        elif res["internalerror"] or rc not in (0, 1):
            infra_chunks.append((i, f"exit {rc}" + (" + INTERNALERROR" if res["internalerror"] else "")))
            verdict = "INFRA:CRASH"
        elif rc == 0 and (res["failed"] > 0 or res["errors"] > 0):
            infra_chunks.append((i, f"exit 0 despite {res['failed']} failed / {res['errors']} errors"))
            verdict = "INFRA:MISMATCH"
        elif rc == 1 and res["failed"] == 0 and res["errors"] == 0:
            infra_chunks.append((i, "exit 1 with 0 parsed failures/errors"))
            verdict = "INFRA:CRASH"
        else:
            verdict = "clean" if rc == 0 else "tests-failed"

        counts = (f"{res['passed']} passed, {res['failed']} failed, "
                  f"{res['skipped']} skipped, {res['errors']} errors")
        print(f"  chunk {i:02d}: {verdict} | {counts} | {elapsed:.1f}s | {log_path}", flush=True)
        for name in res["failed_names"]:
            print(f"    FAILED {name}", flush=True)
        if verdict != "clean":
            _print_log_excerpt(log_path)

    baseline_ok = True
    if args.start == 0 and not infra_chunks:
        total_collected = (
            totals["passed"] + totals["failed"] + totals["skipped"]
            + totals["errors"] + totals["xfailed"] + totals["xpassed"]
        )
        baseline_ok, gate_msg = assert_full_suite_test_count(total_collected, ROOT)
        print(gate_msg, flush=True)

    print("\n===== SUMMARY =====")
    print(f"chunks run: {len(chunks) - args.start} | infra-problem chunks: {len(infra_chunks)}")
    print(f"totals: {totals['passed']} passed, {totals['failed']} failed, "
          f"{totals['skipped']} skipped, {totals['errors']} errors")
    for i, why in infra_chunks:
        print(f"  INFRA chunk {i:02d}: {why}")
    if all_failed_names:
        print(f"failed tests ({len(all_failed_names)}):")
        for name in all_failed_names:
            print(f"  {name}")
    return 1 if (infra_chunks or not baseline_ok or totals["failed"] > 0 or totals["errors"] > 0) else 0


if __name__ == "__main__":
    sys.exit(main())
