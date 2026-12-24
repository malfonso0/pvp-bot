import collections
import json

rows = json.load(open("classify.json"))
P = json.load(open("policies.json"))
CUR, REC = "current smart_volley", "smart_volley opener + bank + crit gamble only at Focus 100"
losses = [r for r in rows if r["result"] == "LOSS"]
print("losses", len(losses), "wins", sum(r["result"] == "WIN" for r in rows))
cat = collections.Counter(r["verdict"].split(" | ")[0] for r in losses)
for k, v in cat.most_common():
    print(f"  {v:3d}  {k}")
print("bad luck (actual sequence wins at average crits):",
      [(r["id"], r["cls"]) for r in losses if "bad luck" in r["verdict"]])
print("\nPOSSIBLE losses:")
for r in sorted(losses, key=lambda r: r["verdict"]):
    if r["verdict"].startswith("POSSIBLE"):
        print(f"  {r['id']} {r['cls']:12s} enemy left {r['enemy_left_pct']:5.1f}% | {r['n_turns']} turns | actual: {r['actual']}"
              f"\n      best({r['best_mode']}) wins turn {r['best_turn']} with {r['best_hp_left_pct']}% HP: {r['best_path']}"
              f"\n      sim win% current {100 * P[r['id']][CUR]:.0f}% -> recommended {100 * P[r['id']][REC]:.0f}%"
              f"{'  [bad luck]' if 'bad luck' in r['verdict'] else ''}")
print("\nIMPOSSIBLE examples (closest by max damage reachable at average crits):")
imp = [r for r in losses if r["verdict"].startswith("IMPOSSIBLE")]
for r in sorted(imp, key=lambda r: -r["maxdmg_exp_pct"])[:4] + sorted(imp, key=lambda r: r["maxdmg_exp_pct"])[:4]:
    print(f"  {r['id']} {r['cls']:12s} enemy left {r['enemy_left_pct']:5.1f}% | best possible dmg (avg crits) {r['maxdmg_exp_pct']}% "
          f"of needed, all-crit {r['maxdmg_all_pct']}% | {r['verdict'].split(':')[0]} | sim current {100 * P[r['id']][CUR]:.0f}% -> rec {100 * P[r['id']][REC]:.0f}%")
by = collections.defaultdict(collections.Counter)
for r in losses:
    by[r["cls"]][r["verdict"].split(":")[0]] += 1
print("\nby class:")
for c, v in sorted(by.items()):
    print(f"  {c:13s}", dict(v))
w = [r for r in rows if r["result"] == "WIN"]
print("\nrecommended vs current over all matches: current", round(sum(P[r['id']][CUR] for r in rows), 1),
      "rec", round(sum(P[r['id']][REC] for r in rows), 1),
      "| on actual losses:", round(sum(P[r['id']][CUR] for r in losses), 1), "->", round(sum(P[r['id']][REC] for r in losses), 1),
      "| on actual wins:", round(sum(P[r['id']][CUR] for r in w), 1), "->", round(sum(P[r['id']][REC] for r in w), 1))
