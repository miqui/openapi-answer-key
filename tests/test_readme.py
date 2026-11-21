"""The README's promises that are cheap to keep true."""

import re
from pathlib import Path

README = Path("README.md").read_text()


def test_every_shell_command_has_a_comment_above_it():
    for block in re.findall(r"```bash\n(.*?)```", README, flags=re.S):
        previous = ""
        for line in (line.strip() for line in block.strip().splitlines()):
            if line and not line.startswith("#"):
                assert previous.startswith("#"), f"no # comment above: {line}"
            previous = line


def test_make_targets_named_in_the_readme_exist():
    makefile = Path("Makefile").read_text()
    targets = set(re.findall(r"^([a-z-]+):", makefile, flags=re.M))
    for target in set(re.findall(r"^make ([a-z-]+)", README, flags=re.M)):
        assert target in targets, f"README mentions `make {target}`, which the Makefile does not define"


def test_pinned_openlint_version_matches_the_readme():
    import json

    pinned = json.loads(Path("package.json").read_text())["devDependencies"]["openlint"]
    assert f"OpenLint {pinned} is pinned" in README
