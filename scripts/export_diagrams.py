"""Export every Mermaid diagram in the design doc to docs/diagrams/ as SVG and PNG, for the slides.

    python3 scripts/export_diagrams.py
    MMDC=/path/to/mmdc python3 scripts/export_diagrams.py   # default: npx @mermaid-js/mermaid-cli@12

Files are named after the section each diagram sits in, numbered in document order. Rerun after
editing a diagram; it replaces every exported file.
"""

import os
import re
import shlex
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "reduced-scope" / "option-a-staff-app.md"
OUT = ROOT / "docs" / "diagrams"


def diagrams() -> Iterator[tuple[str, str]]:
    """(name, Mermaid source) per block; the name is the section heading's slug, numbered when repeated."""
    heading, block, seen = "", None, Counter()
    for line in DOC.read_text().splitlines():
        if block is not None:
            if line.startswith("```"):
                title = re.sub(r"^#+\s*[\d.]*\s*", "", heading).lower()
                slug = re.sub(r"[^a-z0-9]+", "-", title).strip("-")
                seen[slug] += 1
                yield (slug if seen[slug] == 1 else f"{slug}-{seen[slug]}"), "\n".join(block)
                block = None
            else:
                block.append(line)
        elif line.startswith("#"):
            heading = line
        elif line.strip() == "```mermaid":
            block = []


def main() -> None:
    mmdc = shlex.split(os.environ.get("MMDC", "npx --yes @mermaid-js/mermaid-cli@12"))
    OUT.mkdir(exist_ok=True)
    for old in [*OUT.glob("*.svg"), *OUT.glob("*.png")]:
        old.unlink()
    with tempfile.TemporaryDirectory() as tmp:
        for n, (name, source) in enumerate(diagrams(), 1):
            src = Path(tmp) / f"{name}.mmd"
            src.write_text(source)
            for ext, extra in (("svg", []), ("png", ["--scale", "2"])):
                target = OUT / f"{n:02d}-{name}.{ext}"
                subprocess.run([*mmdc, "--quiet", "-i", str(src), "-o", str(target), "-b", "white", *extra], check=True)
            print(f"ok   {n:02d}-{name}.svg/.png")


if __name__ == "__main__":
    main()
