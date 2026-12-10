"""The TV's runtime lock, requirements-tv.txt, matches pyproject.toml and what CI tests.

scripts/install-tv.sh installs only from that lock, with hashes. These checks fail when the lock
no longer covers pyproject.toml's dependencies, or pins a version, file hash or package that
requirements-test.txt (what CI installs on the TV's Python) does not.
"""

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]
COMMAND = (
    "uv pip compile --python-version 3.12 --python-platform x86_64-manylinux_2_28 --generate-hashes "
    "--strip-extras -c requirements-test.txt -o requirements-tv.txt requirements-tv.in"
)
STALE = f"requirements-tv.txt is out of date; regenerate it with:\n    {COMMAND}\n"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)")
HASH = re.compile(r"--hash=(sha256:[0-9a-f]{64})")
VIA = re.compile(r"^\s+#\s+(?:via\s+)?(\S.*)$")


def parse_lock(text):
    """{name: (version, {hashes}, {parents})} from uv pip compile output with hashes."""
    lock, current, in_via = {}, None, False
    for line in text.splitlines():
        if pin := PIN.match(line):
            current = canonicalize_name(pin.group(1))
            lock[current] = (pin.group(2), set(), set())
            in_via = False
        elif current is None:
            continue
        elif found := HASH.findall(line):
            lock[current][1].update(found)
        elif line.strip() == "# via":
            in_via = True
        elif (via := VIA.match(line)) and (in_via or "# via " in line):
            lock[current][2].add(via.group(1).strip())
    return lock


def parse_in(text):
    return {str(Requirement(line)) for line in text.splitlines() if line.strip() and not line.startswith("#")}


def needed(roots, lock):
    """The packages in `lock` that `roots` pull in, from its `# via` annotations."""
    names = {canonicalize_name(Requirement(root).name) for root in roots}
    grown = True
    while grown:
        grown = False
        for name, (_version, _hashes, parents) in lock.items():
            if name not in names and {canonicalize_name(p) for p in parents} & names:
                names.add(name)
                grown = True
    return names


def check(pyproject, tv_in, tv_lock_text, test_lock_text):
    """Every way the TV lock can be stale, as a list of messages (empty when it is current)."""
    project = tomllib.loads(pyproject)
    runtime = [*project["project"]["dependencies"], *project["project"]["optional-dependencies"]["mqtt"]]
    build = project["build-system"]["requires"]
    problems = []
    wanted = {str(Requirement(r)) for r in [*runtime, *build]}
    if parse_in(tv_in) != wanted:
        problems.append(
            "requirements-tv.in is not pyproject.toml's runtime, mqtt and build requirements: "
            f"{sorted(wanted)}"
        )
    if f"#    {COMMAND}" not in tv_lock_text.splitlines():
        problems.append("requirements-tv.txt was not made by the command below")
    tv, tested = parse_lock(tv_lock_text), parse_lock(test_lock_text)
    for requirement in map(Requirement, wanted):
        pinned = tv.get(canonicalize_name(requirement.name))
        if pinned is None or not requirement.specifier.contains(pinned[0], prereleases=True):
            problems.append(f"{requirement} is not satisfied by requirements-tv.txt")
    for name, (version, hashes, _parents) in sorted(tv.items()):
        if not hashes:
            problems.append(f"{name} has no hash")
        if name in tested and (version, hashes) != tested[name][:2]:
            problems.append(f"{name}=={version} differs from requirements-test.txt ({tested[name][0]})")
    expected = needed(runtime, tested) | needed(build, tv)
    if set(tv) != expected:
        problems.append(
            f"requirements-tv.txt pins {sorted(set(tv) - expected)} it should not "
            f"and lacks {sorted(expected - set(tv))}"
        )
    return problems


def read(name):
    return (ROOT / name).read_text()


def test_the_tv_lock_is_current():
    problems = check(
        read("pyproject.toml"),
        read("requirements-tv.in"),
        read("requirements-tv.txt"),
        read("requirements-test.txt"),
    )
    assert not problems, STALE + "\n".join(problems)


def test_the_installer_installs_only_from_the_lock_with_hashes():
    script = read("scripts/install-tv.sh")
    assert "--require-hashes --only-binary :all: -r requirements-tv.txt" in script
    assert "install --quiet --no-deps --no-index --no-build-isolation ." in script
    assert ".[mqtt]" not in script


def test_a_stale_lock_is_reported():
    pyproject, tv_in, tv_lock, test_lock = (
        read(name)
        for name in ("pyproject.toml", "requirements-tv.in", "requirements-tv.txt", "requirements-test.txt")
    )
    assert check(pyproject, tv_in, tv_lock, test_lock) == []

    # A dependency added to pyproject.toml and not to the lock.
    added = pyproject.replace('"dbus-next==0.2.3"', '"dbus-next==0.2.3", "zeroconf==1.0"')
    assert any("requirements-tv.in is not" in p for p in check(added, tv_in, tv_lock, test_lock))
    assert any(
        "zeroconf==1.0 is not satisfied" in p
        for p in check(added, tv_in + "zeroconf==1.0\n", tv_lock, test_lock)
    )

    # CI moves to a new aiohttp (a Dependabot bump of the test lock) and the TV lock stays behind.
    bumped = test_lock.replace("aiohttp==3.14.5", "aiohttp==3.14.6")
    assert any(p.startswith("aiohttp==3.14.5 differs") for p in check(pyproject, tv_in, tv_lock, bumped))

    # One file hash changed in the TV lock only.
    tampered = tv_lock.replace("--hash=sha256:0133c3c3", "--hash=sha256:ffffffff", 1)
    assert tampered != tv_lock
    assert any(p.startswith("aiohttp==3.14.5 differs") for p in check(pyproject, tv_in, tampered, test_lock))

    # A new indirect dependency of aiohttp in what CI tests, missing from the TV lock.
    grown = test_lock + "newdep==1.0 \\\n    --hash=sha256:" + "a" * 64 + "\n    # via aiohttp\n"
    assert any("lacks ['newdep']" in p for p in check(pyproject, tv_in, tv_lock, grown))

    # A lock made some other way, or with a package dropped.
    assert any(
        "not made by" in p
        for p in check(pyproject, tv_in, tv_lock.replace("-c requirements-test.txt ", ""), test_lock)
    )
    dropped = re.sub(r"(?ms)^yarl==.*?(?=^\S|\Z)", "", tv_lock)
    assert any("lacks ['yarl']" in p for p in check(pyproject, tv_in, dropped, test_lock))
    unhashed = re.sub(r"(?m)^(idna==3\.21) \\\n(?:[ ]+--hash=\S+(?: \\)?\n)+", r"\1\n", tv_lock)
    assert any(p == "idna has no hash" for p in check(pyproject, tv_in, unhashed, test_lock))


def test_lock_parsing_reads_pins_hashes_and_parents():
    text = (
        "# header\n"
        "a==1.0 \\\n    --hash=sha256:" + "1" * 64 + " \\\n    --hash=sha256:" + "2" * 64 + "\n    # via b\n"
        "b==2.0 \\\n    --hash=sha256:" + "3" * 64 + "\n    # via\n    #   -r x.in\n    #   c\n"
    )
    lock = parse_lock(text)
    assert lock["a"] == ("1.0", {"sha256:" + "1" * 64, "sha256:" + "2" * 64}, {"b"})
    assert lock["b"] == ("2.0", {"sha256:" + "3" * 64}, {"-r x.in", "c"})
    assert needed(["b"], lock) == {"a", "b"}
