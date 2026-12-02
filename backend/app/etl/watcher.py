"""Autonomous inbox watcher: polls data/inbox/ for .xls/.xlsx/.html/.zip (including nested case .rar) and drives the full pipeline."""
import argparse
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import time
import uuid
from zipfile import BadZipFile, ZipFile

from ..db import ADVISORY_LOCK_WATCHER, connect, ensure_import_schema
from ..logger import event
from ..orchestrator import process_next
from ..paths import DATA_DIR
from .etl import is_card, run
from .import_audit import rejected


class InvalidArchive(ValueError):
    pass


def extract_rar(raw_rar_bytes: bytes, dest: Path):
    import libarchive
    from libarchive.exception import ArchiveError

    dest.mkdir(parents=True, exist_ok=True)
    total = count = skipped = 0
    try:
        with libarchive.memory_reader(raw_rar_bytes) as entries:
            for item in entries:
                if item.isdir:
                    continue
                count += 1
                total += item.size
                if count > 15000 or total > 1024**3:
                    raise InvalidArchive("ARCHIVE_LIMIT")
                path = safe_member(item.pathname)
                if not item.isfile:
                    raise InvalidArchive("UNEXPECTED_MEMBER")
                if not is_card(path):
                    skipped += 1
                    continue
                output = dest.joinpath(*path.parts)
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("xb") as out:
                    for block in item.get_blocks():
                        out.write(block)
    except ArchiveError as exc:
        raise InvalidArchive("INVALID_ARCHIVE") from exc
    if not count:
        raise InvalidArchive("EMPTY_ARCHIVE")
    return skipped


def safe_member(value):
    name = PurePosixPath(value.replace("\\", "/"))
    if not name.parts or name.is_absolute() or any(
        p in ("..", ".") or p.endswith((" ", ".")) or len(p) > 200
        or any(ord(c) < 32 or c in '<>:"|?*' for c in p) for p in name.parts
    ):
        raise InvalidArchive("UNEXPECTED_MEMBER")
    return name


def extract_cards(archive: Path, dest: Path):
    try:
        if archive.suffix.lower() == ".rar":
            if archive.stat().st_size > 64 * 1024**2:
                raise InvalidArchive("ARCHIVE_LIMIT")
            return extract_rar(archive.read_bytes(), dest)
        with ZipFile(archive) as z:
            items = [i for i in z.infolist() if not i.is_dir()]
            if len(items) > 15000 or sum(i.file_size for i in items) > 1024**3:
                raise InvalidArchive("ARCHIVE_LIMIT")
            if not items:
                raise InvalidArchive("EMPTY_ARCHIVE")
            dest.mkdir(parents=True, exist_ok=True)
            skipped = 0
            nested = [i for i in items if safe_member(i.filename).suffix.lower() == ".rar"]
            if len(nested) > 1:
                raise InvalidArchive("RAR_COUNT")
            for item in items:
                name = safe_member(item.filename)
                if name.suffix.lower() == ".rar":
                    if item.file_size > 64 * 1024**2:
                        raise InvalidArchive("ARCHIVE_LIMIT")
                    skipped += extract_rar(z.read(item), dest / name.stem)
                elif is_card(name):
                    output = dest.joinpath(*name.parts)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(item) as src, output.open("xb") as out:
                        shutil.copyfileobj(src, out)
                else:
                    skipped += 1
            return skipped
    except InvalidArchive:
        raise
    except (BadZipFile, ValueError, RuntimeError, FileExistsError, NotADirectoryError, ImportError) as exc:
        raise InvalidArchive("INVALID_ARCHIVE") from exc


# Keep the existing import name for callers.
extract_zip = extract_cards


def write_event(code: str, batch=None, metric=None):
    with connect() as db, db.cursor() as cur:
        event(cur, "watcher", batch, code, metric=metric)


def archive_input(path: Path, root: Path, status: str):
    target = root / status / uuid.uuid4().hex
    target.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(target / path.name))


def process_file(path: Path, origin):
    suffix = path.suffix.lower()
    if not is_card(path) and suffix not in {".zip", ".rar"}:
        return rejected(origin, path.name, skipped=1)
    if path.stat().st_size == 0:
        return rejected(origin, path.name, "EMPTY_FILE")
    if suffix not in {".zip", ".rar"}:
        return run(path, origin=origin)
    try:
        with tempfile.TemporaryDirectory() as scratch:
            dest = Path(scratch) / "cards"
            skipped = extract_cards(path, dest)
            return run(dest, origin=origin, archive_name=path.name, skipped_files=skipped)
    except InvalidArchive as exc:
        return rejected(origin, path.name, str(exc))


def handle_file(path: Path, root: Path):
    result = process_file(path, "inbox_watcher")
    if result["statuses"].get("ERROR") or result["skipped_files"] == result["files"]:
        path.unlink()
        outcome = "failed" if result["statuses"].get("ERROR") else "processed"
    else:
        archive_input(path, root, "processed")
        outcome = "processed"
    write_event(outcome, result["batch_id"])
    return result


def scan(root: Path, seen: dict, stable: float = 3.0):
    now = time.monotonic()
    current = set()
    inbox = root / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    for path in sorted(inbox.iterdir()):
        if path.is_symlink() or not path.is_file():
            continue
        current.add(path)
        st = path.stat()
        signature = (st.st_size, st.st_mtime_ns)
        old = seen.get(path)
        if not old or signature != old[0]:
            seen[path] = (signature, now)
        elif now - old[1] >= stable:
            write_event("detected")
            handle_file(path, root)
            seen.pop(path, None)
    for path in set(seen) - current:
        seen.pop(path, None)


def setup(root: Path):
    for folder in ("inbox", "processed"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    with connect() as db, db.cursor() as cur:
        ensure_import_schema(cur)


def serve(root: Path):
    setup(root)
    seen = {}
    with connect() as owner:
        owner.autocommit = True
        if not owner.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_WATCHER,)).fetchone()[0]:
            raise RuntimeError("WATCHER_ALREADY_RUNNING")
        while True:
            try:
                scan(root, seen)
                while process_next():
                    pass
            except Exception:
                event(None, "watcher", None, "retry")
            time.sleep(4)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=DATA_DIR)
    serve(ap.parse_args().data)
