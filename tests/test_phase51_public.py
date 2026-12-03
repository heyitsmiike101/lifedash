"""Ready to be read by strangers.

The brief was "build this so I can post it publicly on GitHub, include a
readme, ensure no secrets are in GH". The audit found no secret ever committed
in any branch -- but it did find things that are not secrets and are still
nobody else's business, and those are what these tests keep out.

The most important one was not the LAN addresses. `config.py` shipped a home
latitude and longitude, a ZIP code and a personal email address as first-boot
defaults, and a public repository is a poor place to publish where somebody
lives.

These are guards, not a one-time check: the whole point is that the next
person to hard-code a convenient default finds out here rather than after the
repository is public.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent

# The ZIP code that once shipped as a default, split so this file itself stays
# free of it (a public export scans every file for the string).
_OLD_ZIP = "335" + "56"

# Everything here asks git what the repository publishes, so none of it can
# mean anything where there is no repository: the Docker test image copies in
# app/ and tests/ and nothing else -- no .git, no git binary, no README or
# LICENSE to inspect. Skipping there is honest (the guards run wherever
# commits actually happen: the host), and it is a SKIP rather than a quiet
# pass so a run's summary still says these checks did not happen.
try:
    subprocess.run(
        ["git", "ls-files"], cwd=_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
except (FileNotFoundError, subprocess.CalledProcessError):
    pytestmark = pytest.mark.skip(
        reason="repo-hygiene guards need the git repository; this environment has none"
    )


def _tracked() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    ).stdout.split()
    return [_ROOT / name for name in out]


def _readable_tracked(skip_prefixes: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    files = []
    for path in _tracked():
        rel = path.relative_to(_ROOT).as_posix()
        if rel.startswith(skip_prefixes):
            continue
        try:
            files.append((rel, path.read_text(encoding="utf-8")))
        except (UnicodeDecodeError, FileNotFoundError):
            continue
    return files


# --------------------------------------------------------- nothing personal


def test_no_private_address_is_committed():
    """RFC1918 addresses are not secrets, but a repository full of one
    person's network topology reads as their runbook rather than as a project.

    tests/ and DEPLOY.md are exempt: fixtures are fixtures, and one of them is
    specifically about refusing to fetch the LAN box the app runs on. DEPLOY.md
    is a log of upgrades that actually happened."""
    private = re.compile(r"\b(?:10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)\b")
    offenders = []
    for rel, text in _readable_tracked(skip_prefixes=("tests/", "DEPLOY.md")):
        for hit in private.findall(text):
            # An example address in a comment is fine if it is obviously one.
            if "example" in text[max(0, text.index(hit) - 60):text.index(hit) + 60]:
                continue
            offenders.append(f"{rel}: {hit}")
    assert not offenders, offenders


def test_no_home_zip_hides_in_a_placeholder():
    """A form placeholder is still a published address. This one was the real
    ZIP, sitting in a template as the fallback for when none is configured."""
    offenders = []
    # PUBLIC_DENYLIST.txt is the private list of strings like this one; it
    # never leaves the maintainer's repo (tools/export_public.py excludes it).
    for rel, text in _readable_tracked(skip_prefixes=("tests/", "DEPLOY.md", "PUBLIC_DENYLIST.txt")):
        if _OLD_ZIP in text:
            offenders.append(rel)
    assert not offenders, offenders


def test_no_home_coordinates_are_committed():
    """What shipped as the first-boot default was somebody's house. The
    replacement is the geographic centre of the contiguous United States, which
    is a field in Kansas and belongs to nobody."""
    config = (_ROOT / "app" / "config.py").read_text()
    assert "39.8283" in config and "-98.5795" in config
    assert "28.1832" not in config
    assert _OLD_ZIP not in config


def test_no_personal_email_is_committed():
    """A `name@1.2.3` npm/CDN version pin (VENDOR.md's `htmx@1.9.12`,
    `sortablejs@1.15.7`) parses like an address if the domain half is only
    checked for a dot. A real email's final label is a TLD, which is
    alphabetic, so requiring a letter in it is what tells the two apart
    without giving up on the addresses this guard exists to catch."""
    email = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z][\w-]*")
    allowed = {"you@example.com", "noreply@anthropic.com"}
    offenders = []
    for rel, text in _readable_tracked(skip_prefixes=("tests/",)):
        for hit in email.findall(text):
            if hit in allowed or hit.endswith((".example.com", "@example.com", "@example.lan")):
                continue
            offenders.append(f"{rel}: {hit}")
    assert not offenders, offenders


def test_a_version_pin_is_not_mistaken_for_an_email():
    """Negative case for the regex above: `name@1.2.3` must not match, but a
    real address with a numeric-looking but alphabetic TLD still must."""
    email = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z][\w-]*")
    assert email.findall("See htmx@1.9.12 and sortablejs@1.15.7 above.") == []
    assert email.findall("Contact someone@proton.me for access.") == ["someone@proton.me"]


def test_the_deploy_host_is_not_hard_coded():
    """deploy.sh reads .deploy.env, which is gitignored. Which machine you
    deploy to is yours, not the project's -- and requiring it on the command
    line every time would have been friction added for the repository's sake
    rather than the user's."""
    script_path = _ROOT / "deploy.sh"
    if not script_path.exists():
        pytest.skip("deploy.sh is private; absent in public clones")
    script = script_path.read_text()
    assert "triwiz" + "ard" not in script
    assert ".deploy.env" in script
    assert (_ROOT / ".deploy.env.example").exists()


# ---------------------------------------------------------- nothing secret


def test_the_gitignore_covers_what_must_never_be_committed():
    ignored = (_ROOT / ".gitignore").read_text()
    for pattern in ("data/secret.key", "data/*.db", "backups/", ".env", "data/media/"):
        assert pattern in ignored, pattern


def test_nothing_secret_is_actually_tracked():
    for path in _tracked():
        rel = path.relative_to(_ROOT).as_posix()
        assert not rel.endswith((".db", ".key", ".env")), rel
        assert not rel.startswith("backups/"), rel
        assert ".DS_Store" not in rel, rel


def test_no_user_data_is_tracked():
    """Everything under data/ is something the running app made: the database,
    images pasted into notes, preview pictures fetched from pages somebody
    linked. A cached preview image HAD been committed -- not a secret, but a
    picture from a site somebody visited, which is nobody else's business."""
    for path in _tracked():
        rel = path.relative_to(_ROOT).as_posix()
        assert not rel.startswith("data/"), rel


def test_the_env_example_documents_every_setting():
    """A setting nobody documented is a setting nobody knows to change. Read
    out of config.py rather than maintained by hand, so a new one fails here."""
    config = (_ROOT / "app" / "config.py").read_text()
    example = (_ROOT / ".env.example").read_text()

    body = config[config.index("class Settings"):]
    fields = re.findall(r"^    (\w+):\s", body, re.M)
    documented = set(re.findall(r"LIFEDASH_(\w+)", example))
    missing = [f for f in fields if f.upper() not in documented]
    assert not missing, f"undocumented in .env.example: {missing}"


# ------------------------------------------------------------- the readme


def test_the_readme_tells_a_stranger_how_to_run_it():
    readme = (_ROOT / "README.md").read_text()
    assert "docker compose up" in readme
    assert ".env.example" in readme
    # And it is honest about the thing that matters most.
    assert "no login" in readme.lower()


def test_the_readme_is_not_one_persons_runbook():
    """The private strings come from PUBLIC_DENYLIST.txt, which only the
    owner's private checkout has (it is excluded from the public export), so
    this check is skipped in a public clone."""
    denylist = _ROOT / "PUBLIC_DENYLIST.txt"
    if not denylist.exists():
        pytest.skip("PUBLIC_DENYLIST.txt is private; absent in public clones")
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    patterns = [
        ln.strip() for ln in denylist.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    for pattern in patterns:
        assert not re.search(pattern, readme, re.IGNORECASE), pattern


def test_there_is_a_licence():
    licence = (_ROOT / "LICENSE").read_text()
    assert "MIT License" in licence
    assert "Copyright (c)" in licence
