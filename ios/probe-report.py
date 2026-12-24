"""Temporary, for ticket 137: prints the traces around each fault and around one good launch."""
import re, sys
from datetime import datetime, timedelta

def read(path):
    out = []
    try:
        for line in open(path, errors="replace"):
            m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})", line)
            if m:
                out.append((datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S.%f"), line.rstrip()[:420]))
    except FileNotFoundError:
        print("missing", path)
    return out

app, system = read(sys.argv[1]), read(sys.argv[2])
results = [(t, l) for t, l in app if " RESULT " in l]
print("lines app", len(app), "system", len(system))
for _, l in results: print(l)
faults = [r for r in results if "FAULT" in r[1]]
print("SUMMARY launches", len(results), "faults", len(faults))
print("===== whole app trace"); [print(l) for _, l in app]
KEEP = re.compile(r"launch|terminat|intent|reason|spawn|exit|bootstrap|death|kill|relaunch", re.I)
for end, label in faults[:4] + [r for r in results if "OK" in r[1]][:1]:
    cycle = re.search(r"cycle (\d+)", label).group(1)
    start = next(t for t, l in app if f"cycle {cycle} stop tapped" in l) - timedelta(seconds=1)
    print("=====", label)
    rows = [r for r in system if start <= r[0] <= end and KEEP.search(r[1])]
    for _, l in rows[:450]: print("SYS", l)
