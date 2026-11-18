"""Prune Hermes backups on R2: keep the 7 newest nightly archives plus the newest archive of each
of the 4 ISO weeks before them. Only ff-hermes-YYYYMMDD.(zip|tar.zst) objects are considered.
Run after a VERIFIED backup only. --dry-run prints the plan."""
import datetime, json, re, subprocess, sys
R2 = "r2-ff:frame-forge-backup/infra-backups/ff-hermes"
DAILY, WEEKLY = 7, 4
dry = "--dry-run" in sys.argv
out = subprocess.run(["/usr/local/bin/rclone", "lsjson", R2], capture_output=True, text=True, check=True).stdout
objs = []
for o in json.loads(out):
    m = re.fullmatch(r"ff-hermes-(\d{8})(\.PARTIAL)?\.(zip|tar\.zst)", o["Name"])
    if m:
        objs.append((datetime.datetime.strptime(m.group(1), "%Y%m%d").date(), o["Name"], o["Size"]))
objs.sort(reverse=True)
keep = {n for _, n, _ in objs[:DAILY]}
weeks = []
for d, n, _ in objs[DAILY:]:
    wk = d.isocalendar()[:2]
    if wk not in weeks and len(weeks) < WEEKLY:
        weeks.append(wk); keep.add(n)
gone = [(n, s) for _, n, s in objs if n not in keep]
print("keep %d, prune %d (%.0f GB)" % (len(keep), len(gone), sum(s for _, s in gone) / 1e9))
locked = []
for n, s in gone:
    if dry:
        print("would delete " + n); continue
    r = subprocess.run(["/usr/local/bin/rclone", "deletefile", "--retries", "1", R2 + "/" + n],
                       capture_output=True, text=True)
    if r.returncode == 0:
        print("deleted " + n)
    elif "ObjectLocked" in r.stderr:
        locked.append(n)   # bucket lock policy still holds it; retried on later runs
    else:
        print("delete FAILED %s: %s" % (n, r.stderr.strip()[-200:]))
if locked:
    print("locked by bucket policy (kept for now): " + " ".join(locked))
