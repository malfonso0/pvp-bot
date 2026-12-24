import collections
import statistics as S

from common import matches, SKILLS
from replay import alt, check, timeline, match_cm

ms = [m for m in matches() if m["result"] != "UNFINISHED"]
all_cm = [t["cm_base"] for m in ms for t in m["turns"] if t["cm_base"]]
global_cm = S.median(all_cm)
print("matches", len(ms), collections.Counter(m["result"] for m in ms), "global base crit mult", round(global_cm, 3))

# Back Stab penetration factor: Back Stab unit vs the neighbouring non-Back-Stab unit.
pen_samples = collections.defaultdict(list)
for m in ms:
    tt = m["turns"]
    for i, t in enumerate(tt):
        if t["skill"] != "Back Stab":
            continue
        nb = [x for x in (tt[i - 1] if i else None, tt[i + 1] if i + 1 < len(tt) else None)
              if x and x["skill"] != "Back Stab"]
        if nb:
            pen_samples[t["poisoned"]].append(t["unit"] / S.mean(x["unit"] for x in nb))
print("back stab pen samples", {k: [round(v, 2) for v in vs] for k, vs in pen_samples.items()})

# Token / Focus reconstruction against SMART decision lines.
tok_ok = tok_n = foc_ok = 0
for m in ms:
    tok, foc = 40, 0
    smart = [s for s in m["smart"]]
    for j, t in enumerate(m["turns"]):
        if foc != t["focus_before"]:
            pass
        else:
            foc_ok += 1
        if j < len(smart):
            tok_n += 1
            tok_ok += smart[j]["tokens"] == tok
        cost = SKILLS[t["skill"]][0]
        tok = min(40, tok - cost + (3 if t["skill"] == "Slash" else 0))
        foc = 25 if foc == 100 else min(100, foc + 25)
print(f"tokens match SMART log {tok_ok}/{tok_n}; focus rule matches {foc_ok}/{sum(len(m['turns']) for m in ms)}")

# Per-hit reproduction with the actual crit outcome.
pen = {False: 1.0, True: 1.0}
errs, rerrs = [], []
outcome_match = collections.Counter()
for m in ms:
    cm = match_cm(m, global_cm)
    cd = cr = 0.0
    result = None
    for t, points, extended in timeline(m, 0):
        if extended:
            break
        dmg, ret = alt(t, t["skill"], t["focus_before"], t["crit"], (t["cm_base"] or cm[0], cm[1]), pen)
        if t["skill"] == "Black Sky Volley":
            dmg -= 3 * t["unit"] * (1.5 if t["poisoned"] else 1)  # rain is in the timeline separately
        if t["d_act"] > 0 or dmg > 0:
            errs.append(dmg / t["d_act"] if t["d_act"] else float("inf"))
        if t["r_act"] > 0 or ret > 0:
            rerrs.append(ret / t["r_act"] if t["r_act"] else float("inf"))
        cd += t["d_act"] + t["rain_act"]
        cr += t["r_act"]
        r = check(points, cd, cr)
        if r != "alive" and result is None:
            result = r
    outcome_match[(m["result"], result)] += 1


def bucket(vals):
    c = collections.Counter()
    for v in vals:
        c["exact(+-1%)" if abs(v - 1) <= 0.01 else ("inf" if v == float("inf") else ("high" if v > 1 else "low"))] += 1
    return dict(c)


print("damage model vs logged hit damage:", bucket(errs))
print("retaliation model vs logged HP loss:", bucket(rerrs))
print("timeline replay of actual damage -> outcome:", dict(outcome_match))
