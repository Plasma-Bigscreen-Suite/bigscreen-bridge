"""neon-outage.yml repeats the jobs of ci.yml: they must stay the same, but for what the drill changes."""

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
# The jobs a pull request waits for, by their name in ci.yml and in the drill.
JOBS = {
    "ci": "ci",
    "integration": "integration",
    "py312": "py312",
    "py315": "py315",
    "report": "drill-report",
}
# The drill hides hosts and uses no cache.
DIFFERENT = ("blackhole-hosts", "pip-cache", "pip-cache-paths", "image-context", "image-file",
             "image-target", "image-tag")  # fmt: skip


def jobs(name):
    """Each job of a workflow: its lines without comments."""
    text = (WORKFLOWS / name).read_text(encoding="utf-8").split("\njobs:\n")[1]
    found = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if match := re.fullmatch(r"  ([\w-]+):", line):
            current = found.setdefault(match[1], [])
        else:
            current.append(line)
    return found


def compared(lines):
    """The job without the inputs that differ, and without which revision of a shared workflow runs."""
    kept, skipping = [], False
    for line in lines:
        if match := re.match(r"      ([\w-]+):", line):
            skipping = match[1] in DIFFERENT
        elif not line.startswith("        "):
            skipping = False
        if not skipping:
            kept.append(re.sub(r"(shreyasajj/ci/\S+?)@.*", r"\1", line))
    return kept


def test_the_drill_runs_the_jobs_of_ci():
    ci, drill = jobs("ci.yml"), jobs("neon-outage.yml")
    assert sorted(drill) == sorted(JOBS.values())
    assert ci["report"][0] == f"    needs: [{', '.join(name for name in JOBS if name != 'report')}]"
    for ours, theirs in JOBS.items():
        assert compared(drill[theirs]) == compared(ci[ours]), ours


def test_every_job_with_tests_cannot_reach_neon_and_uses_no_cache():
    drill = jobs("neon-outage.yml")
    for name in ("ci", "integration", "py312", "py315"):
        text = "\n".join(drill[name])
        assert re.search(r"blackhole-hosts: [&*]neon", text), name
        assert "image-context" not in text, name
        assert "pip-cache: true" not in text, name
    # The domain ci.yml forbids, which this file therefore cannot spell out.
    domain = drill["ci"][drill["ci"].index("      forbid-hosts: |") + 1].strip()
    for host in (f"archive.{domain}", f"origin.archive.{domain}", "files.kde.org"):
        assert f"        {host}" in drill["ci"]
