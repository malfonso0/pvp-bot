import collections
import csv
import json
import os
import sys

from common import BASE, matches

OUT = sys.argv[1]
RECOMMENDED = sys.argv[2] if len(sys.argv) > 2 else None
verdicts = {}
vpath = os.path.join(BASE, "verdicts.json")
if os.path.exists(vpath):
    with open(vpath) as fh:
        verdicts = json.load(fh)
sims = {}
spath = os.path.join(BASE, "policies.json")
if os.path.exists(spath):
    with open(spath) as fh:
        sims = json.load(fh)


def sim(mid, name):
    value = (sims.get(mid) or {}).get(name)
    return round(100 * value, 1) if value is not None else None


def norm(name):
    return " ".join(str(name).split())


def stats_for(m, who):
    f = m["me"] if who == "me" else m["en"]
    name = norm(f.get("username"))
    ex = m["exchange"]
    atk, dfn = ex.get((name, "attacking")), ex.get((name, "defending"))
    src = "exchange_table"
    me_fo, en_fo = m["first_attack"]["me"], m["first_attack"]["en_atk"]
    if atk is None:
        fo = me_fo if who == "me" else en_fo
        atk = [fo["attack_core_effective"], fo["equipment_attack"], None, None] if fo else [None] * 4
        src = "first_exchange"
    if dfn is None:
        fo = en_fo if who == "me" else me_fo
        dfn = [None, None, fo["defense_core_effective"], fo["equipment_defense"]] if fo else [None] * 4
        src = "first_exchange"
    if who == "me":
        pet_atk = me_fo.get("pet_attack_base") if me_fo else None
        pet_def = en_fo.get("pet_defense_base") if en_fo else None
    else:
        pet_atk = en_fo.get("pet_attack_base") if en_fo else None
        pet_def = me_fo.get("pet_defense_base") if me_fo else None
    core_atk, eq_atk, core_def, eq_def = atk[0], atk[1], dfn[2], dfn[3]

    def total(a, b):
        return a + b if a is not None and b is not None else None

    return dict(core_atk=core_atk, equip_atk=eq_atk, total_atk=total(core_atk, eq_atk),
                core_def=core_def, equip_def=eq_def, total_def=total(core_def, eq_def),
                pet_atk=pet_atk, pet_def=pet_def, src=src)


rows = []
for m in matches():
    if m["result"] == "UNFINISHED":
        continue
    me, en, st = m["me"], m["en"], m["stats"]
    a, b = stats_for(m, "me"), stats_for(m, "en")
    skills = collections.Counter(t["skill"] for t in m["turns"])
    ak, ek = me["key"], en["key"]
    rows.append({
        "match_id": m["id"],
        "start_time": m["start"].split(",")[0],
        "result": m["result"],
        "strategy": m["strategy"],
        "opener": m["turns"][0]["skill"],
        "my_class": me.get("advanced_class_name") or me.get("role"),
        "my_hp_max": me["hp_max"],
        "my_core_atk": a["core_atk"], "my_equip_atk": a["equip_atk"], "my_total_atk": a["total_atk"],
        "my_core_def": a["core_def"], "my_equip_def": a["equip_def"], "my_total_def": a["total_def"],
        "enemy_name": norm(en.get("username")),
        "enemy_role": en.get("role"),
        "enemy_class": en.get("advanced_class_name") or "(no advanced class)",
        "enemy_hp_max": en["hp_max"],
        "enemy_core_atk": b["core_atk"], "enemy_equip_atk": b["equip_atk"], "enemy_total_atk": b["total_atk"],
        "enemy_core_def": b["core_def"], "enemy_equip_def": b["equip_def"], "enemy_total_def": b["total_def"],
        "my_pet_atk": a["pet_atk"], "my_pet_def": a["pet_def"],
        "enemy_pet_atk": b["pet_atk"], "enemy_pet_def": b["pet_def"],
        "stats_source": a["src"] if a["src"] == b["src"] else f"{a['src']}/{b['src']}",
        "match_turns": m["turn_no"],
        "my_attacks": len(m["turns"]),
        "enemy_attacks": st["enemy_attacks"],
        "my_crits": st["my_crits"],
        "enemy_crits": st["enemy_crits"],
        "my_exchange_win_pct": round(100 * m["exch_rate"], 1) if m["exch_rate"] is not None else None,
        "my_avg_slash_noncrit": round(st["slash_nc_sum"] / st["slash_nc_n"]) if st["slash_nc_n"] else None,
        "my_hit_damage": int(st["damage_dealt_hits"]),
        "enemy_hit_damage": int(st["damage_taken_hits"]),
        "my_retaliation_taken": int(st["retaliation_taken"]),
        "my_hits_evaded": sum(t["evaded"] for t in m["turns"]),
        "my_stunned_turns": st["my_stunned_turns"],
        "volley_rain_damage": int(st["rain_damage"]),
        "poison_damage_on_enemy": int(st["poison_on_enemy"]),
        "enemy_healed": int(st["enemy_healed"] + st["enemy_heal_on_hit"] + st["enemy_heal_on_defend"]),
        "enemy_revived": "yes" if st["enemy_revived"] else "no",
        "my_hp_left_pct": round(100 * m["final_hp"][ak] / me["hp_max"], 1),
        "enemy_hp_left_pct": round(100 * m["final_hp"][ek] / en["hp_max"], 1),
        "skills_used": "; ".join(f"{k} x{v}" for k, v in skills.most_common()),
        "replay_verdict": verdicts.get(m["id"], ""),
        "sim_win_pct_current_strategy": sim(m["id"], "current smart_volley"),
        "sim_win_pct_recommended": sim(m["id"], RECOMMENDED) if RECOMMENDED else None,
    })

with open(OUT, "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
print("rows", len(rows), collections.Counter(r["result"] for r in rows),
      collections.Counter(r["stats_source"] for r in rows))
