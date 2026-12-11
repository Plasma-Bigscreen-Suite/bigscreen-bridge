"""The Bridge Status screen's QML imports: KDE's public Bigscreen UI library, never the Plasma
Bigscreen shell's private module, and only behind the loader.

main.qml must open without the library so that it can say the library is missing; App.qml and the
cards use it. `bigscreen-suite doctor` decides whether a television needs the library by finding
`import org.kde.bigscreen.ui` in the installed screen.
"""

import re
from pathlib import Path

STATUS = Path(__file__).resolve().parents[2] / "bigscreen-status"
PRIVATE = re.compile(r"^\s*import\s+org\.kde\.bigscreen(\s|$)", re.MULTILINE)
PUBLIC = re.compile(r"^\s*import\s+org\.kde\.bigscreen\.ui\s+as\s+BigscreenUI\s*$", re.MULTILINE)
ANY_PUBLIC = re.compile(r"^\s*import\s+org\.kde\.bigscreen\.ui\b", re.MULTILINE)


def qml(path):
    return (STATUS / path).read_text(encoding="utf-8")


def test_no_qml_imports_the_shells_private_module():
    files = sorted(STATUS.rglob("*.qml"))
    assert files
    assert [str(f.relative_to(STATUS)) for f in files if PRIVATE.search(f.read_text(encoding="utf-8"))] == []


def test_the_library_is_imported_with_its_alias_by_the_page_and_the_cards():
    for path in ("App.qml", "components/Card.qml", "components/UpdateSection.qml"):
        assert PUBLIC.search(qml(path)), path
    for f in STATUS.rglob("*.qml"):
        text = f.read_text(encoding="utf-8")
        if ANY_PUBLIC.search(text):
            assert PUBLIC.search(text), f"{f.relative_to(STATUS)}: import it as BigscreenUI"


def test_the_entry_file_opens_without_the_library():
    assert not ANY_PUBLIC.search(qml("main.qml"))
    assert "BigscreenUI." not in qml("main.qml")


def test_launch_sh_copies_every_top_level_qml_file():
    # The installer's list is checked by tests/test_install.sh; launch.sh has no test of its own.
    copied = re.search(r"-cf - (.*?) \\", (STATUS / "launch.sh").read_text(encoding="utf-8"))
    assert copied
    for f in sorted(STATUS.glob("*.qml")):
        assert f.name in copied.group(1).split(), f.name
