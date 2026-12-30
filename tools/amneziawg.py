"""Build and test the LuCI patch in a disposable directory."""

import argparse
import hashlib
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
MODULE = Path("www/luci-static/resources/protocol/amneziawg.js")
PATCH = ROOT / "patches/0002-luci-amneziawg-replace.patch"
TEST = ROOT / "tests/amneziawg-import.cjs"
UPSTREAM = (
    "https://raw.githubusercontent.com/Slava-Shchipunov/awg-openwrt/"
    "03b62269e2edc168504f057cffaafda11b25ed92/"
    "luci-proto-amneziawg/htdocs/luci-static/resources/protocol/amneziawg.js"
)
EXPECTED = "8199620ca4c21910be4c03068648db5c555f9ab7e2dc99af718974a083332e5d"


def original(source):
    if source is None:
        with urlopen(UPSTREAM, timeout=30) as response:
            data = response.read(65536)
    else:
        data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != EXPECTED:
        raise ValueError("Unexpected source SHA-256. Use the unmodified 3.1.0-r1 module.")
    return data


def build(data, section):
    patch = PATCH.read_text(encoding="utf-8").replace("__AWG_INTERFACE__", section)
    with tempfile.TemporaryDirectory() as directory:
        module = Path(directory) / MODULE
        module.parent.mkdir(parents=True)
        module.write_bytes(data)
        subprocess.run(
            ["git", "-c", "core.autocrlf=false", "apply", "--no-index",
             "--unidiff-zero", "--whitespace=error-all", "-"],
            cwd=directory, input=patch.encode("utf-8"), check=True,
        )
        subprocess.run(["node", TEST, module, section], cwd=directory, check=True)
        return module.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="local original amneziawg.js for offline use")
    parser.add_argument("--section", help="UCI interface name (demo in test mode)")
    parser.add_argument("--output", type=Path, help="new .js file outside this repository")
    args = parser.parse_args()
    if args.section is not None and not re.fullmatch(r"[A-Za-z0-9_]{1,15}", args.section):
        parser.error("Use 1 to 15 ASCII letters, digits or underscores for the UCI name.")
    if args.output is not None:
        if not args.section:
            parser.error("--output requires an explicit --section")
        if args.output.resolve().is_relative_to(ROOT) or args.output.suffix != ".js":
            parser.error("Choose a .js file outside this repository.")
        if args.output.exists():
            parser.error("Output already exists. Choose a new file.")

    try:
        result = build(original(args.source), args.section or "vpn_demo")
        if args.output is not None:
            with args.output.open("xb") as output:
                output.write(result)
            print("Saved verified module. SHA-256:", hashlib.sha256(result).hexdigest())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
