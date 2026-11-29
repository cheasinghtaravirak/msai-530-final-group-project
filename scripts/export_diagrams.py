"""Export every Mermaid diagram in the design doc to docs/diagrams/ as SVG and PNG, for the slides.

    python3 scripts/export_diagrams.py          # re-render only the diagrams whose source changed
    python3 scripts/export_diagrams.py --all    # re-render every diagram
    MMDC=/path/to/mmdc python3 scripts/export_diagrams.py   # default: npx @mermaid-js/mermaid-cli@12

Files are named after the section each diagram sits in, numbered in document order. Each diagram's
source is kept next to its images as a .mmd file. Rendering is not byte-stable (ER layouts shift by
fractions of a pixel), so unchanged diagrams are skipped to keep the diff to the ones that changed.
"""

import os
import re
import shlex
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "reduced-scope" / "option-a-staff-app.md"
OUT = ROOT / "docs" / "diagrams"
FORMATS = ((".svg", []), (".png", ["--scale", "2"]))


def diagrams(text: str) -> Iterator[tuple[str, str]]:
    """(file stem, Mermaid source) per block; the stem is the order plus the section heading's slug."""
    heading, block, seen, n = "", None, Counter(), 0
    for line in text.splitlines():
        if block is not None:
            if line.startswith("```"):
                title = re.sub(r"^#+\s*[\d.]*\s*", "", heading).lower()
                slug = re.sub(r"[^a-z0-9]+", "-", title).strip("-")
                seen[slug] += 1
                n += 1
                yield f"{n:02d}-{slug if seen[slug] == 1 else f'{slug}-{seen[slug]}'}", "\n".join(block) + "\n"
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
    wanted = set()
    for stem, source in diagrams(DOC.read_text()):
        mmd = OUT / f"{stem}.mmd"
        outputs = [OUT / f"{stem}{ext}" for ext, _ in FORMATS]
        wanted |= {mmd.name, *(o.name for o in outputs)}
        if "--all" not in sys.argv and mmd.exists() and mmd.read_text() == source and all(o.exists() for o in outputs):
            print(f"same {stem}")
            continue
        mmd.write_text(source)
        for (_, extra), target in zip(FORMATS, outputs, strict=True):
            # Mermaid scopes its CSS to #<svgId>, and a CSS id can't start with a digit.
            svg_id = f"diagram-{stem}"
            command = [*mmdc, "--quiet", "-i", str(mmd), "-o", str(target), "-b", "white", "-I", svg_id, *extra]
            subprocess.run(command, check=True)
        print(f"ok   {stem}.svg/.png")
    for old in OUT.iterdir():
        if old.name not in wanted:
            old.unlink()
            print(f"gone {old.name}")


if __name__ == "__main__":
    main()
