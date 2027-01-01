"""Temporary, compare the bundled data files with the repo."""
import sys
from pathlib import Path

target, layout = Path(sys.argv[1]), sys.argv[2]
package = Path("src/displaycal")
missing, count = [], 0
# The macOS app also has the package itself
extra = list(target.glob('lib/python3*/displaycal'))
for root in ("data", "ui/resources"):
    for path in sorted((package / root).rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        count += 1
        rel = path.relative_to(package / root)
        if layout == "package":
            rel = Path(root) / rel
        if not (target / rel).is_file() and not any(
            (p / root / path.relative_to(package / root)).is_file() for p in extra
        ):
            missing.append(rel.as_posix())
print(target, count, "files in the repo,", len(missing), "missing")
print("\n".join(missing))
needed = ("lang/", "presets/", "ref/", "ti1/", "theme/icons/flags/")
bad = [m for m in missing if layout == "package" or m.startswith(needed)]
sys.exit(f"FAILED: {bad}" if bad else 0)
