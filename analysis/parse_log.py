import json
import pickle
import re
import sys

LOG = sys.argv[1]
OUT = sys.argv[2]

TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+) - (\w+) - (.*)$")
STATE = re.compile(r"BATTLE STATE \| match=(\d+) \| (.*)$")
EVENT = re.compile(r"BATTLE EVENT \| match=(\d+) log=(\d+) \| (.*)$")
SMART = re.compile(r"^SMART \| strategy=(\S+) match=(\d+) turn=(\d+) .*?tokens=(\d+) Focus=(\d+) "
                   r"poison_turns=(\d+) \| ([^|]+?) \|.*\| (.*)$")
EXCH = re.compile(r"^EXCHANGE STATS \| match=(\d+) log=(\d+)")
CONFIG = re.compile(r"^Configuration: .*strategy=(\S+)")

matches = {}
current = None
exch_target = None
config_strategy = None


def get(mid):
    return matches.setdefault(mid, {
        "id": mid, "states": [], "events": {}, "order": [], "smart": [], "exchange": [],
        "first_ts": None, "result_line": None, "config_strategy": config_strategy,
    })


with open(LOG, encoding="utf-8", errors="replace") as fh:
    for raw in fh:
        line = raw.rstrip("\n")
        m = TS.match(line)
        if not m:
            if exch_target is not None and line.strip():
                exch_target["exchange"].append(line)
            continue
        exch_target = None
        ts, _, msg = m.groups()
        if msg.startswith("BATTLE EVENT"):
            e = EVENT.search(msg)
            mid, lid = e.group(1), int(e.group(2))
            rec = get(mid)
            if lid not in rec["events"]:
                rec["events"][lid] = json.loads(e.group(3))
                rec["order"].append(("event", lid))
            current = mid
        elif msg.startswith("BATTLE STATE"):
            s = STATE.search(msg)
            mid = s.group(1)
            rec = get(mid)
            rec["states"].append(json.loads(s.group(2)))
            rec["order"].append(("state", len(rec["states"]) - 1))
            if rec["first_ts"] is None:
                rec["first_ts"] = ts
            current = mid
        elif msg.startswith("SMART | strategy="):
            s = SMART.match(msg)
            if s:
                strat, mid, turn, tokens, focus, poison, skill, reason = s.groups()
                get(mid)["smart"].append({"strategy": strat, "turn": int(turn), "tokens": int(tokens),
                                          "focus": int(focus), "poison": int(poison),
                                          "skill": skill.strip(), "reason": reason.strip(), "ts": ts})
        elif msg.startswith("EXCHANGE STATS"):
            s = EXCH.match(msg)
            exch_target = get(s.group(1))
        elif "MATCH WON" in msg or "MATCH LOST" in msg:
            if current is not None:
                get(current)["result_line"] = "WON" if "MATCH WON" in msg else "LOST"
        else:
            c = CONFIG.match(msg)
            if c:
                config_strategy = c.group(1)

with open(OUT, "wb") as fh:
    pickle.dump(matches, fh, protocol=pickle.HIGHEST_PROTOCOL)
print("matches", len(matches))
