"""Unpack the case ZIP -> RAR -> XLS locally; print counts only. Requires UnRAR."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from zipfile import ZipFile


def unpack(outer: Path, destination: Path, unrar: str) -> int:
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("DESTINATION_NOT_EMPTY")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        nested = Path(tmp) / "input.rar"
        with ZipFile(outer) as z:
            entries = [e for e in z.infolist() if e.filename.lower().endswith(".rar")]
            if len(entries) != 1:
                raise ValueError("EXPECTED_ONE_RAR")
            with z.open(entries[0]) as src, nested.open("wb") as dst:
                shutil.copyfileobj(src, dst)
        rsp = subprocess.run([unrar, "lb", "-scfl", str(nested)], capture_output=True, check=True)
        codec = "oem" if os.name == "nt" else "utf8"
        try:
            names = rsp.stdout.decode("utf-8-sig").splitlines()
        except UnicodeDecodeError:
            names = rsp.stdout.decode(codec).splitlines()
        files = []
        for entry in names:
            entry = entry.replace("\\", "/").rstrip("/")
            if entry == "anonymized":
                continue
            if not re.fullmatch(r"anonymized/Визит № [0-9]+\.xls", entry, re.I):
                raise ValueError("UNEXPECTED_MEMBER")
            files.append(entry.split("/")[-1].casefold())
        if not files or len(set(files)) != len(files):
            raise ValueError("EMPTY_OR_DUPLICATE_MEMBERS")
        staging = Path(tmp) / "cards"
        staging.mkdir()
        subprocess.run([unrar, "e", "-inul", "-o-", "-p-", str(nested), "*.xls", str(staging) + os.sep], check=True, capture_output=True)
        destination.mkdir(parents=True, exist_ok=True)
        for card in staging.iterdir():
            card.rename(destination / card.name)
        return len(files)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("zip", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--unrar", default=shutil.which("unrar") or r"C:\Program Files\WinRAR\UnRAR.exe")
    args = ap.parse_args()
    args.destination.parent.mkdir(parents=True, exist_ok=True)
    print("XLS:", unpack(args.zip, args.destination, args.unrar))
