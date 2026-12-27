"""Prepare official Ubuntu archives and verify them offline inside the display lab."""

import argparse
import hashlib
import lzma
from pathlib import Path
import re
import subprocess
from urllib.request import urlopen


ORIGIN = "https://archive.ubuntu.com/ubuntu"
INDEXES = {"noble-main": ("noble", "main"), "noble-updates-main": ("noble-updates", "main"),
           "noble-updates-universe": ("noble-updates", "universe")}
PACKAGES = {"xvfb": "noble-updates-universe", "xserver-common": "noble-updates-main",
            "libxfont2": "noble-updates-main", "libfontenc1": "noble-main",
            "x11-xkb-utils": "noble-main", "libxkbfile1": "noble-main",
            "libsm6": "noble-main", "libice6": "noble-main"}
FILES = ["noble.release", "noble-updates.release", *(key + ".xz" for key in INDEXES),
         *(key + ".deb" for key in PACKAGES)]


def _records(directory, key, verify):
    data = (directory / (key + ".xz")).read_bytes()
    if verify:
        suite, component = INDEXES[key]
        release = subprocess.run([
            "/usr/bin/gpgv", "--homedir", str(directory), "--keyring",
            "/usr/share/keyrings/ubuntu-archive-keyring.gpg", "--output", "-", str(directory / (suite + ".release")),
        ], check=True, capture_output=True, timeout=10).stdout.decode("utf-8")
        header = release.partition("\nSHA256:\n")[2].splitlines()
        reference = f"{hashlib.sha256(data).hexdigest()} {len(data)} {component}/binary-amd64/Packages.xz"
        if (f"\nSuite: {suite}\n" not in release or "\nCodename: noble\n" not in release
                or not any(" ".join(line.split()) == reference for line in header if line.startswith(" "))):
            raise RuntimeError(f"Ubuntu signature or index digest did not match {key}")
    records = {}
    for paragraph in lzma.decompress(data).decode("utf-8").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines() if ": " in line and not line.startswith(" "))
        name = fields.get("Package")
        if PACKAGES.get(name) == key:
            if name in records or fields["Architecture"] not in ("amd64", "all"):
                raise RuntimeError("Unexpected Ubuntu package record")
            records[name] = fields
    return records


def verify_and_extract(directory, destination):
    records = {name: fields for key in INDEXES for name, fields in _records(directory, key, verify=True).items()}
    for name in PACKAGES:
        package = directory / (name + ".deb")
        expected = records[name]
        data = package.read_bytes()
        if len(data) != int(expected["Size"]) or hashlib.sha256(data).hexdigest() != expected["SHA256"]:
            raise RuntimeError(f"Ubuntu archive digest did not match {name}")
        subprocess.run(["/usr/bin/dpkg-deb", "-x", str(package), str(destination)], check=True, timeout=10)
    return records["xvfb"]["Version"]


def _fetch(root, name, url):
    if (root / name).exists():
        return
    with urlopen(ORIGIN + url, timeout=30) as response:
        contents = response.read(16 * 1024 * 1024)
    with (root / name).open("xb") as output:
        output.write(contents)


def prepare(directory):
    directory.mkdir(exist_ok=True)
    for key, (suite, component) in INDEXES.items():
        _fetch(directory, suite + ".release", f"/dists/{suite}/InRelease")
        _fetch(directory, key + ".xz", f"/dists/{suite}/{component}/binary-amd64/Packages.xz")
        for name, fields in _records(directory, key, verify=False).items():
            path = fields["Filename"]
            if not re.fullmatch(r"pool/(main|universe)/[a-z0-9+./_~-]+\.deb", path) or ".." in path.split("/"):
                raise RuntimeError("Unexpected Ubuntu archive URL")
            _fetch(directory, name + ".deb", "/" + path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    prepare(parser.parse_args().directory)
