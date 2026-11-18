"""hermes-stream-backup.py - write a full Hermes home backup as an uncompressed tar to STDOUT.

Runs INSIDE the ff-hermes container (HERMES_HOME=/opt/data) with the Hermes venv, and reuses
hermes_cli.backup's own walk policy and WAL-safe SQLite snapshot, so the archive holds exactly
what `hermes backup` would put in its zip. The difference is transport: the host pipes stdout
through zstd into `rclone rcat`, so the only local disk used is ONE database snapshot at a time
(staged in STAGE, on the host disk, never /tmp).

Restore: extract the tar into an empty HERMES_HOME (stop the gateway first); `_external/<path>`
entries belong under the container user's home. MANIFEST.json (last member) lists every entry.

Exit 0 only when every file and every *.db snapshot was archived; a summary goes to stderr.
"""
import io
import json
import os
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, "/opt/hermes")
from hermes_cli import backup as hb  # noqa: E402

ROOT = Path(os.environ.get("HERMES_HOME", "/opt/data"))
STAGE = ROOT / "backups"


def main():
    STAGE.mkdir(parents=True, exist_ok=True)
    out = sys.stdout.buffer
    tf = tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT)
    entries, failures, dbs, total, vanished = 0, [], 0, 0, []
    marker = STAGE / ".stream-backup-in-progress"   # never matches a real file; keeps the walk honest
    files = list(hb._iter_backup_files(ROOT, marker))
    ext, skipped_ext = hb._collect_external_entries()
    items = [(p, str(r)) for p, r in files] + list(ext)
    for abs_path, arc in items:
        if Path(abs_path).resolve().parent == STAGE.resolve() and Path(abs_path).name.startswith("stream-snap-"):
            continue
        try:
            if abs_path.suffix == ".db":
                with tempfile.NamedTemporaryFile(prefix="stream-snap-", suffix=".db", delete=False,
                                                 dir=str(STAGE)) as t:
                    snap = Path(t.name)
                try:
                    if not hb._safe_copy_db(abs_path, snap):
                        failures.append({"path": arc, "error": "sqlite snapshot failed"})
                        continue
                    ti = tf.gettarinfo(str(snap), arcname=arc)
                    ti.mtime = abs_path.stat().st_mtime
                    with open(snap, "rb") as fh:
                        tf.addfile(ti, fh)
                    dbs += 1
                    total += ti.size
                finally:
                    snap.unlink(missing_ok=True)
            else:
                ti = tf.gettarinfo(str(abs_path), arcname=arc)
                with open(abs_path, "rb") as fh:
                    tf.addfile(ti, fh)
                total += ti.size
            entries += 1
        except FileNotFoundError:
            vanished.append(arc)   # deleted between the walk and the read (cron output churn)
        except (OSError, ValueError) as e:
            failures.append({"path": arc, "error": str(e)[:200]})
    manifest = {"created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "root": str(ROOT),
                "entries": entries, "sqlite_snapshots": dbs, "bytes": total,
                "failures": failures, "vanished": vanished, "skipped_external": skipped_ext}
    data = json.dumps(manifest, indent=1).encode()
    ti = tarfile.TarInfo("MANIFEST.json")
    ti.size, ti.mtime = len(data), time.time()
    tf.addfile(ti, io.BytesIO(data))
    tf.close()
    out.flush()
    print(json.dumps({k: v for k, v in manifest.items() if k not in ("failures", "vanished")}
                     | {"failures": len(failures), "vanished": len(vanished)}),
          file=sys.stderr)
    for f in failures[:20]:
        print("FAIL %s: %s" % (f["path"], f["error"]), file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
