"""Writes the test results of every shard (test-results/junit-*.xml) and the combined coverage
as Markdown, to $GITHUB_STEP_SUMMARY in CI or to the terminal. Failures are listed with their
first line, so the run's page says what broke without opening the logs."""

import os
import subprocess
import sys
import xml.etree.ElementTree as ET  # noqa: S405 (our own pytest output)
from pathlib import Path


def main() -> int:
    rows, failures = [], []
    for path in sorted(Path("test-results").glob("junit-*.xml")):
        shard = path.stem.removeprefix("junit-")
        root = ET.parse(path).getroot()  # noqa: S314
        suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
        total = {
            k: sum(int(s.get(k, 0)) for s in suites)
            for k in ("tests", "failures", "errors", "skipped")
        }
        seconds = sum(float(s.get("time", 0)) for s in suites)
        rows.append(
            f"| {shard} | {total['tests']} | {total['failures'] + total['errors']} "
            f"| {total['skipped']} | {seconds:.0f}s |"
        )
        for case in root.iter("testcase"):
            for bad in (*case.findall("failure"), *case.findall("error")):
                first = (bad.get("message") or "").strip().splitlines()[:1]
                failures.append(
                    f"- `{case.get('classname')}::{case.get('name')}`: {''.join(first)[:200]}"
                )
    out = [
        "## Tests",
        "",
        "| Shard | Tests | Failed | Skipped | Time |",
        "|---|---|---|---|---|",
        *rows,
    ]
    # SHARDS (CI): every shard that ran; one without results is named, not silently left out.
    found = {p.stem.removeprefix("junit-") for p in Path("test-results").glob("junit-*.xml")}
    missing = [shard for shard in os.environ.get("SHARDS", "").split() if shard not in found]
    for shard in missing:
        print(
            f"::warning::No test results from shard {shard} (its upload failed or it did not run)."
        )
    if missing:
        out += ["", f"**No results from: {', '.join(missing)}** (pass or fail is still that job's)"]
    if not rows:
        out.append("| (no results: a shard did not run) | | | | |")
    if failures:
        out += ["", f"### {len(failures)} failed", *failures[:50]]
    total = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "coverage", "report", "--format=total"],
        capture_output=True,
        text=True,
        check=False,
    )
    if total.returncode == 0 and total.stdout.strip():
        out += [
            "",
            f"**Coverage of app/: {total.stdout.strip()}%** (details in the coverage artifact)",
        ]
    text = "\n".join(out) + "\n"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
