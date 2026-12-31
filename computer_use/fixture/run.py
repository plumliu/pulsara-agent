"""Build a disposable AppKit target. The native helper never imports this module."""

import argparse
import os
import plistlib
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "Pulsara Fixture"
BUNDLE_ID = "dev.pulsara.fixture"


def build(directory: Path) -> Path:
    """Build in a directory owned by the test invoking this function."""
    app = directory.resolve() / f"{NAME}.app"
    contents = app / "Contents"
    executable = contents / "MacOS" / NAME
    executable.parent.mkdir(exist_ok=True, parents=True)
    (contents / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleExecutable": NAME,
                "CFBundleName": NAME,
                "CFBundleDisplayName": NAME,
                "CFBundleIdentifier": BUNDLE_ID,
                "CFBundlePackageType": "APPL",
                "LSMinimumSystemVersion": "15.0",
                "LSUIElement": True,
                "NSHighResolutionCapable": True,
            }
        )
    )
    subprocess.run(
        [
            "xcrun",
            "swiftc",
            "-target",
            "arm64-apple-macosx15",
            "-parse-as-library",
            HERE / "Fixture.swift",
            "-o",
            executable,
        ],
        check=True,
    )
    subprocess.run(
        ["codesign", "--force", "--sign", "-", "--identifier", BUNDLE_ID, app],
        check=True,
    )
    subprocess.run(["codesign", "--verify", "--strict", app], check=True)
    return executable


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--windows", choices=["single", "same", "different"], default="single"
    )
    parser.add_argument("--sheet", action="store_true")
    parser.add_argument(
        "--secure", action="store_true", help="Show a synthetic Test PIN"
    )
    parser.add_argument(
        "--visible", action="store_true", help="Order in front without activation"
    )
    parser.add_argument("--reject-first-mouse", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    executable = build(HERE / "build")
    if args.build_only:
        print(executable)
        return
    command = [str(executable), "--pipe", "--windows", args.windows]
    if args.sheet:
        command.append("--sheet")
    if args.secure:
        command.append("--secure")
    if args.visible:
        command.append("--visible")
    if args.reject_first_mouse:
        command.append("--reject-first-mouse")
    os.execv(executable, command)


if __name__ == "__main__":
    main()
