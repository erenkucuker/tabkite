"""Print license texts for the crates linked into a release binary.

python3 scripts/licenses.py MANIFEST PACKAGE
"""

import json
import re
import subprocess
import sys
from pathlib import Path

TARGET = "aarch64-apple-darwin"
manifest, package = sys.argv[1:]


def cargo(*args):
    return subprocess.check_output(
        ["cargo", *args, "--locked", "--manifest-path", manifest], text=True
    )


# Normal dependencies only: build scripts and proc macros are not distributed.
tree = cargo(
    "tree", "-p", package, "-e", "normal,no-proc-macro", "--target", TARGET,
    "--prefix", "none", "--format", "{p}",
)  # fmt: skip
linked = set(re.findall(r"^(\S+) v(\S+)", tree, re.MULTILINE))
metadata = cargo("metadata", "--format-version", "1", "--filter-platform", TARGET)
packages = json.loads(metadata)["packages"]
crates = sorted(
    (p for p in packages if p["source"] and (p["name"], p["version"]) in linked),
    key=lambda p: (p["name"], p["version"]),
)
if not crates:
    sys.exit(f"no third-party crates found for {package}")

# Crates often share identical license files. Print each distinct text once.
texts = {}
for p in crates:
    root = Path(p["manifest_path"]).parent
    label = f"{p['name']} {p['version']} ({p['license']})"
    files = sorted(
        f
        for f in root.iterdir()
        if f.is_file()
        and re.match(r"(?i)(licen[cs]e|copying|notice|unlicense)", f.name)
    )
    if not files:
        print(f"note: {label} ships no license file", file=sys.stderr)
    source = p["repository"] or f"https://crates.io/crates/{p['name']}"
    print(f"{label}\n  {', '.join(p['authors']) or 'authors not listed'}\n  {source}")
    for f in files:
        text = f.read_text(errors="replace").strip()
        texts.setdefault(text, []).append(f"{p['name']} {p['version']}: {f.name}")

for text, users in texts.items():
    print("\n" + "=" * 78)
    print("\n".join(users))
    print("=" * 78 + "\n")
    print(text)
