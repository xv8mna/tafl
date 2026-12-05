"""Write the lock files: the exact versions, with their hashes, that the tests run with and the
Windows download is built from. Run it after changing the dependencies in pyproject.toml, with
--upgrade to take the newest versions pyproject.toml allows, or with --upgrade-package NAME (one
or more times) to take the newest version of only these packages:

    .venv\\Scripts\\python -m pip install uv
    .venv\\Scripts\\python tools\\lock.py [--upgrade] [--upgrade-package NAME ...]

requirements.lock has what Tafl needs to run; requirements-dev.lock adds the tools for the tests,
requirements-build.lock the tools for the Windows download (tools/build.py).
All of them work for every Python version Tafl supports (3.12 to 3.14).

After an update of Polars or tzdata, run tools/zone_periods.py and commit the table it writes
(src/tafl/api/_zone_periods.py): the tests and the release check it against these versions.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKS = {"requirements.lock": [], "requirements-dev.lock": ["--extra", "dev"], "requirements-build.lock": ["--extra", "build"]}


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the lock files from pyproject.toml.")
    parser.add_argument("--upgrade", action="store_true", help="take the newest versions that pyproject.toml allows")
    parser.add_argument(
        "--upgrade-package",
        action="append",
        default=[],
        metavar="NAME",
        help="take the newest version of this package (may be given more than once)",
    )
    arguments = parser.parse_args()
    upgrade = ["--upgrade"] if arguments.upgrade else []
    for name in arguments.upgrade_package:
        upgrade += ["--upgrade-package", name]
    for name, extras in LOCKS.items():
        command = [sys.executable, "-m", "uv", "pip", "compile", "pyproject.toml", *extras, "--universal",
                   "--python-version", "3.12", "--generate-hashes", "--quiet", *upgrade, "-o", name]  # fmt: skip
        subprocess.run(command, cwd=ROOT, check=True)
        print(f"wrote {name}")


if __name__ == "__main__":
    main()
