"""Regenerate the generated sections of README.md from controller.spec (the single source of truth).

    python -m tools.build_docs          # rewrite
    python -m tools.build_docs --check  # exit 1 if README is out of date (used by the test-suite)
"""
import re
import sys
from pathlib import Path

from backend.config import load_config
from controller import spec

README = Path(__file__).resolve().parents[1] / "README.md"
BLOCK = re.compile(r"(<!-- PARAMETERS:BEGIN -->\n)(.*?)(<!-- PARAMETERS:END -->)", re.S)


def generated():
    return spec.markdown(load_config().policy).strip() + "\n\n"


def main(check=False):
    text = README.read_text()
    new = BLOCK.sub(lambda m: m.group(1) + "\n" + generated() + m.group(3), text)
    if check:
        return new == text
    README.write_text(new)
    return True


if __name__ == "__main__":
    ok = main("--check" in sys.argv)
    sys.exit(0 if ok else 1)
