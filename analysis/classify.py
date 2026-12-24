import collections
import json
import statistics as S

from common import matches
from replay import best_plan, max_damage, replay_policy, compress, match_cm, timeline

PEN = {False: 1.0, True: 1.1}
ms = [m for m in matches() if m["result"] != "UNFINISHED"]
global_cm = S.median([t["cm_base"] for m in ms for t in m["turns"] if t["cm_base"]])

verdicts, rows = {}, []
for m in ms:
    cm = match_cm(m, global_cm)
    actual = [t["skill"] for t in m["turns"]]

    def actual_policy(ctx, actual=actual):
        return actual[ctx["i"]] if ctx["i"] < len(actual) else "Slash"

    replay_logged = replay_policy(m, actual_policy, None, cm, PEN, ext=0)
    replay_exp = replay_policy(m, actual_policy, "exp", cm, PEN)
    if m["result"] == "WIN":
        verdicts[m["id"]] = "WIN"
        rows.append(dict(id=m["id"], result="WIN", cls=m["enemy_class"], actual_exp=replay_exp[0]))
        continue
    plans = {}
    for mode in ("none", "exp", "all"):
        plans[(mode, False)] = best_plan(m, mode, cm, PEN, ext=0)
        plans[(mode, True)] = plans[(mode, False)] or best_plan(m, mode, cm, PEN)
    if plans[("none", False)]:
        v = "POSSIBLE: wins even with zero crits"
    elif plans[("exp", False)]:
        v = "POSSIBLE: wins with average crit luck"
    elif plans[("exp", True)]:
        v = "POSSIBLE?: average luck, but only if the fight ran longer than it did (extrapolated)"
    elif plans[("all", False)] or plans[("all", True)]:
        v = "IMPOSSIBLE in practice: needs (nearly) every hit to crit"
    else:
        v = "IMPOSSIBLE: no skill sequence wins even if every hit crits"
    if replay_exp[0] == "WIN":
        v += " | bad luck: our actual sequence wins at average crits"
    verdicts[m["id"]] = v
    pool_needed = m["cps"][-1][1]
    best = plans[("none", False)] or plans[("exp", False)] or plans[("exp", True)] or plans[("all", False)] or plans[("all", True)]
    rows.append(dict(
        id=m["id"], result="LOSS", cls=m["enemy_class"], verdict=v, n_turns=len(actual),
        enemy_hp=m["en"]["hp_max"], revive=m["revive_amt"],
        enemy_left_pct=round(100 * (m["final_hp"][m["en"]["key"]] + (0 if m["stats"]["enemy_revived"] else m["revive_amt"])) / m["en"]["hp_max"], 1),
        actual=compress(actual), actual_exp=replay_exp[0], logged_replay=replay_logged[0],
        maxdmg_exp_pct=round(100 * max_damage(m, "exp", cm, PEN) / pool_needed, 1) if pool_needed else None,
        maxdmg_all_pct=round(100 * max_damage(m, "all", cm, PEN) / pool_needed, 1) if pool_needed else None,
        best_mode=next((f"{k[0]}{'+ext' if k[1] else ''}" for k in [("none", False), ("exp", False), ("exp", True), ("all", False), ("all", True)] if plans[k]), None),
        best_turn=best[0] + 1 if best else None, best_ext=best[1] if best else None,
        best_path=compress(best[2]) if best else None,
        best_hp_left_pct=round(100 * best[3] / m["me"]["hp_max"], 1) if best else None,
    ))

json.dump(verdicts, open("verdicts.json", "w"), indent=1)
json.dump(rows, open("classify.json", "w"), indent=1)
losses = [r for r in rows if r["result"] == "LOSS"]
print("logged replay reproduces:", collections.Counter((r["logged_replay"]) for r in losses))
print(collections.Counter(r["verdict"].split(" | ")[0] for r in losses))
print("bad luck losses:", sum("bad luck" in r["verdict"] for r in losses))
print("wins that would be losses at average crits:", sum(r["actual_exp"] != "WIN" for r in rows if r["result"] == "WIN"))
by = collections.defaultdict(collections.Counter)
for r in losses:
    by[r["cls"]][r["verdict"].split(":")[0]] += 1
for c, v in sorted(by.items()):
    print(f"  {c:14s} {dict(v)}")
for r in losses:
    print(r["id"], r["cls"], r["verdict"][:40], "| enemy left", r["enemy_left_pct"], "% | maxdmg exp", r["maxdmg_exp_pct"],
          "% | actual", r["actual"], "| best", r["best_mode"], r["best_turn"], r["best_path"], "hp left", r["best_hp_left_pct"])
