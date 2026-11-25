import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection


class Command(BaseCommand):
    help = "Rehearse a PostgreSQL backup and restore in an isolated local demo cluster."

    def add_arguments(self, parser):
        parser.add_argument("target_database")
        parser.add_argument("--pg-bin", help="Directory containing pg_dump and pg_restore")

    def handle(self, *args, **options):
        if not settings.BARKAD_DEMO:
            raise CommandError("This rehearsal requires BARKAD_DEMO=1.")
        if connection.vendor != "postgresql":
            raise CommandError("Configure PostgreSQL before running the rehearsal.")

        config = connection.settings_dict
        host = config["HOST"]
        if host not in {"127.0.0.1", "::1"}:
            raise CommandError("Use a loopback address for the isolated PostgreSQL cluster.")
        source = config["NAME"]
        target = options["target_database"]
        if not re.fullmatch(r"[A-Za-z0-9_]{1,63}", source):
            raise CommandError("Use a plain PostgreSQL database name for the source.")
        if target == source or not re.fullmatch(r"barkad_restore_[a-z0-9_]{1,48}", target):
            raise CommandError("Choose a separate database named barkad_restore_<suffix>.")

        tools = [shutil.which(tool, path=options["pg_bin"]) for tool in ("pg_dump", "pg_restore")]
        if not all(tools):
            raise CommandError("Install pg_dump and pg_restore or specify their directory with --pg-bin.")
        pg_dump, pg_restore = tools
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")}
        env["PGPASSWORD"] = config["PASSWORD"]
        connect = [f"--host={host}", f"--port={config['PORT'] or '5432'}", f"--username={config['USER']}", "--no-password"]
        target_identifier = connection.ops.quote_name(target)

        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", [target])
                if cursor.fetchone():
                    raise CommandError(f"Database {target} already exists.")

            with tempfile.TemporaryDirectory(prefix="barkad-postgres-") as directory:
                archive = Path(directory) / "snapshot.dump"
                started = perf_counter()
                self.run_tool([pg_dump, *connect, f"--dbname={source}", "--format=custom", f"--file={archive}"], env)
                dump_seconds = perf_counter() - started
                with archive.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()

                started = perf_counter()
                with connection.cursor() as cursor:
                    cursor.execute(f"CREATE DATABASE {target_identifier} TEMPLATE template0")
                try:
                    self.run_tool([
                        pg_restore, *connect, f"--dbname={target}", "--single-transaction",
                        "--no-owner", "--no-acl", str(archive),
                    ], env)
                except CommandError as restore_error:
                    try:
                        with connection.cursor() as cursor:
                            cursor.execute(f"DROP DATABASE {target_identifier}")
                    except DatabaseError:
                        raise CommandError(f"Restore failed and database {target} requires manual cleanup.") from restore_error
                    raise
                restore_seconds = perf_counter() - started
        except DatabaseError as error:
            if getattr(error.__cause__, "sqlstate", None) == "42P04":
                raise CommandError(f"Database {target} already exists.") from error
            raise CommandError("PostgreSQL could not prepare the rehearsal database. Check the connection and CREATE DATABASE permission.") from error

        self.stdout.write(self.style.SUCCESS(
            f"PostgreSQL snapshot restored to {target}. SHA-256 {digest}. "
            f"Dump {dump_seconds:.2f}s, create and restore {restore_seconds:.2f}s."
        ))

    @staticmethod
    def run_tool(arguments, env):
        tool = Path(arguments[0]).stem
        try:
            subprocess.run(arguments, env=env, capture_output=True, check=True)
        except subprocess.CalledProcessError as error:
            raise CommandError(f"{tool} failed with exit code {error.returncode}.") from None
        except OSError:
            raise CommandError(f"Could not start {tool}.") from None
