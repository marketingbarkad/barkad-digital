import hashlib
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management.base import BaseCommand, CommandError


def readonly(path):
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)


def copy_database(source, destination):
    with closing(readonly(source)) as original, closing(sqlite3.connect(destination, timeout=5)) as copy:
        original.backup(copy)


class Command(BaseCommand):
    help = "Create a SQLite snapshot and verify a restored copy without replacing an existing database."

    def add_arguments(self, parser):
        parser.add_argument("source")
        parser.add_argument("destination")

    def handle(self, *args, **options):
        try:
            source = Path(options["source"]).resolve(strict=True)
            destination = Path(options["destination"]).absolute()
            if not source.is_file() or destination.exists() or destination.is_symlink():
                raise CommandError("Use an existing SQLite file and a new snapshot destination.")
            with TemporaryDirectory(prefix=".barkad-backup-", dir=destination.parent) as temp:
                snapshot = Path(temp) / "snapshot.sqlite3"
                restored = Path(temp) / "restored.sqlite3"
                snapshot.touch(mode=0o600, exist_ok=False)
                restored.touch(mode=0o600, exist_ok=False)
                copy_database(source, snapshot)
                copy_database(snapshot, restored)
                with closing(readonly(restored)) as check:
                    if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise CommandError("Restored snapshot did not pass integrity_check.")
                    if check.execute("PRAGMA foreign_key_check").fetchone():
                        raise CommandError("Restored snapshot did not pass foreign_key_check.")
                with snapshot.open("rb") as handle:
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                if os.name == "nt":
                    # Windows rename fails if another process has already created the destination.
                    snapshot.rename(destination)
                else:
                    os.link(snapshot, destination)
        except (OSError, sqlite3.Error) as exc:
            raise CommandError("SQLite snapshot could not be created or verified.") from exc
        self.stdout.write(f"SQLite snapshot restored and verified. SHA-256 {digest}")
