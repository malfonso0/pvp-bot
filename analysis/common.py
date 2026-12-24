"""Solo PvP match extraction, CSV export and counterfactual replay."""
import collections
import math
import os
import pickle
import re
import statistics as S

BASE = os.path.dirname(os.path.abspath(__file__))

# name: (token cost, damage multiplier, retaliation multiplier, ignores shield)
SKILLS = {
    "Slash": (0, 1, 1, False),
    "Back Stab": (3, 4, 3, True),
    "Killer Instinct": (5, 6, 5, False),
    "Deadeye Release": (8, 12, 8, False),
    "Power Slash": (9, 12, 9, False),
    "Black Sky Volley": (15, 20, 15, False),
    "Piercing Starshot": (15, 24, 15, True),
}
SHORT = {"Slash": "S", "Back Stab": "B", "Killer Instinct": "K", "Deadeye Release": "D",
         "Power Slash": "P", "Black Sky Volley": "V", "Piercing Starshot": "*"}


def load():
    with open(os.path.join(BASE, "matches.pkl"), "rb") as fh:
        return pickle.load(fh)


def fighters(state):
    teams = state["teams"]
    return (list(teams.get("ally", {}).get("players_by_num", {}).values()),
            list(teams.get("enemy", {}).get("players_by_num", {}).values()))


def parse_exchange(lines):
    rows = {}
    for line in lines:
        cells = [c.strip() for c in line.split(" | ")]
        if len(cells) != 6 or cells[0] == "Fighter" or set(line.strip()) <= set("-+"):
            continue
        rows[(cells[0], cells[1])] = [None if c == "unavailable" else int(float(c)) for c in cells[2:]]
    return rows


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def build(rec):
    if not rec["states"]:
        return None
    allies, enemies = fighters(rec["states"][0])
    if len(allies) != 1 or len(enemies) != 1:
        return None
    me, en = allies[0], enemies[0]
    ended = [s for s in rec["states"] if s["match"].get("ended")]
    winner = ended[-1]["match"].get("winner_side") if ended else None
    result = {"ally": "WIN", "enemy": "LOSS"}.get(winner, "UNFINISHED")
    ak, ek = me["key"], en["key"]
    hp = {ak: me["hp_max"], ek: en["hp_max"]}
    enemy_class = en.get("advanced_class_name") or ""
    events = [rec["events"][lid] for lid in sorted(rec["events"])]
    revive_obs = [e["details"]["formula"]["revive_hp"] for e in events
                  if (e.get("details") or {}).get("kind") == "advanced_effect"
                  and (e["details"].get("formula") or {}).get("effect") == "saint_miracle_thread"
                  and e["details"]["actor"]["key"] == ek]
    revive_amt = revive_obs[0] if revive_obs else (0.2 * en["hp_max"] if enemy_class == "Saint" else 0)
    revive_left = revive_amt
    cps = []          # checkpoints after each HP-relevant event: (U, E, turns_done)
    turns = []
    cum_d = cum_r = rain_cum = 0.0
    pending_rain = []
    last_res = None
    first_attack = {"me": None, "en_atk": None}
    stats = collections.Counter()
    exch_win = exch_n = 0
    for ev in events:
        d = ev.get("details") or {}
        kind = d.get("kind")
        fo = d.get("formula") or {}
        for role in ("actor", "target"):
            f = d.get(role) or {}
            if f.get("key") in hp and num(f.get("hp_after")) is not None:
                hp[f["key"]] = f["hp_after"]
        if kind == "advanced_effect" and fo.get("effect") == "saint_miracle_thread" and d["actor"]["key"] == ek:
            hp[ek] = fo["revive_hp"]
            revive_left = 0
            stats["enemy_revived"] = 1
        if kind == "advanced_resource" and d["actor"]["key"] == ak:
            last_res = fo
        if kind == "advanced_effect" and fo.get("effect") == "Black Sky Volley rain" and d["actor"]["key"] == ak \
                and (d.get("target") or {}).get("key") == ek:
            rain_cum += fo["dealt"]
            stats["rain_damage"] += fo["dealt"]
            volleys = [x for x in turns if x["skill"] == "Black Sky Volley"]
            if volleys and volleys[-1]["rain_ticks"] < 3:
                volleys[-1]["rain_act"] += fo["dealt"]
                volleys[-1]["rain_ticks"] += 1
            else:
                pending_rain.append(fo["dealt"])
        if kind == "status" and fo.get("effect") == "poison_tick" and d["actor"]["key"] == ek:
            stats["poison_on_enemy"] += fo.get("dealt", 0)
        if (kind == "status" and "stunned and loses the turn" in ev["content"]
                and ev["content"].startswith(me["username"])):
            stats["my_stunned_turns"] += 1
        if kind in ("heal",) and (d.get("target") or {}).get("key") == ek:
            stats["enemy_healed"] += max(0, d["target"]["hp_after"] - d["target"]["hp_before"])
        if kind == "passive" and fo.get("effect") == "mana_shield_heal" and (d.get("actor") or {}).get("key") == ek:
            stats["enemy_healed"] += fo.get("healed", 0) or 0
        if kind == "attack" and d["actor"]["key"] == ek:
            stats["enemy_attacks"] += 1
            stats["enemy_crits"] += bool(fo.get("critical_triggered"))
            stats["damage_taken_hits"] += fo.get("target_damage_dealt", 0)
            stats["enemy_heal_on_hit"] += fo.get("actor_cleric_passive_heal", 0) or 0
            if first_attack["en_atk"] is None:
                first_attack["en_atk"] = fo
        if kind == "attack" and d["actor"]["key"] == ak:
            skill = d["skill"]["name"]
            focused = bool(last_res and last_res.get("consumed_before_gain"))
            focus_before = 100 if focused else (last_res or {}).get("before", 0)
            last_res = None
            mult = fo["skill_exchange_multiplier"] * fo["power_slash_multiplier"] * (1.35 if focused else 1)
            unit = fo["pre_critical_target_damage"] / mult if mult else 0
            rt = fo["retaliation_token_multiplier"]
            if fo["self_damage_input"] > 0 and rt:
                self_unit = fo["pre_critical_self_damage"] / rt
            else:
                self_unit = (fo["exchange_self_damage_base"] * fo["global_damage_multiplier"]
                             * fo["turn_bonus_multiplier"] * fo["actor_damage_taken_multiplier"])
            m = re.search(r"Deadeye Release used (\d+) Focus", ev["content"])
            dead_focus = int(m.group(1)) if m else 0
            bonus_cc = {"Piercing Starshot": 0.35, "Deadeye Release": dead_focus / 500}.get(skill, 0)
            poisoned = bool(fo["target_poisoned_before_exchange"])
            bonus_cm = {"Piercing Starshot": 1.0 if poisoned else 0.6, "Deadeye Release": dead_focus / 100,
                        "Killer Instinct": 1.5 if poisoned else 1.0}.get(skill, 0)
            crit = bool(fo["critical_triggered"])
            # HP deltas also include reactive passives (e.g. Saint "Last Dawn"); keep those exogenous.
            r_act = fo["self_damage_dealt"]
            d_act = fo["target_damage_dealt"]
            pre_total = fo["pre_critical_target_damage"] * (fo["critical_multiplier"] or 1)
            evaded = "evaded with" in ev["content"]
            post = (fo["target_damage_input"] / pre_total) if (pre_total > 0 and not evaded) else None
            pre_self = (fo.get("pre_critical_self_damage") or 0) * (fo.get("retaliation_critical_multiplier") or 1)
            rpost = (fo["self_damage_input"] / pre_self) if pre_self > 0 and fo.get("self_damage_input") else None
            tgt = d["target"]
            shield_cap = max(tgt.get("shield_before", 0) or 0,
                             (fo.get("target_blocked") or 0) + (tgt.get("shield_after", 0) or 0))
            turns.append(dict(
                skill=skill, focused=focused, focus_before=focus_before, unit=unit, self_unit=self_unit,
                p=max(0.0, fo["critical_chance"] - bonus_cc), crit=crit,
                cm_base=(fo["critical_multiplier"] - bonus_cm) if crit else None,
                poisoned=poisoned, shield=shield_cap,
                my_shield=d["actor"].get("shield_before", 0) or 0,
                d_act=d_act, r_act=r_act, rain_act=0.0, rain_ticks=0, cp=None,
                rc_p=fo.get("retaliation_critical_chance") or 0.0,
                rc=bool(fo.get("retaliation_critical_triggered")),
                rc_m=fo.get("retaliation_critical_multiplier") if fo.get("retaliation_critical_triggered") else None,
                evaded=evaded, post=post, rpost=rpost, dmg_in=fo.get("target_damage_input"), lid=ev["id"],
            ))
            cum_d += d_act
            cum_r += r_act
            if skill == "Black Sky Volley" and pending_rain:
                turns[-1]["rain_act"] += sum(pending_rain)
                turns[-1]["rain_ticks"] += len(pending_rain)
                pending_rain.clear()
            stats["my_crits"] += crit
            stats["enemy_heal_on_defend"] += fo.get("defender_cleric_passive_heal", 0) or 0
            stats["damage_dealt_hits"] += d_act
            stats["retaliation_taken"] += r_act
            exch_n += 1
            exch_win += fo.get("exchange_winner") == "attacker"
            if first_attack["me"] is None:
                first_attack["me"] = fo
            if skill == "Slash" and not crit:
                stats["slash_nc_sum"] += fo["target_damage_input"]
                stats["slash_nc_n"] += 1
        if kind == "attack" and d["actor"]["key"] == ak:
            pass
        pool = hp[ek] + revive_left
        cps.append((hp[ak] + cum_r, pool + cum_d + rain_cum, len(turns)))
        if kind == "attack" and d["actor"]["key"] == ak:
            turns[-1]["cp"] = len(cps) - 1
    if not turns:
        return None
    smart = rec["smart"]
    strategy = smart[0]["strategy"] if smart else (rec.get("config_strategy") or "")
    ex = parse_exchange(rec["exchange"])
    return dict(id=rec["id"], start=rec["first_ts"], result=result, me=me, en=en, turns=turns, cps=cps,
                revive_amt=revive_amt, enemy_class=enemy_class, stats=stats, exchange=ex,
                first_attack=first_attack, strategy=strategy, smart=smart,
                exch_rate=exch_win / exch_n if exch_n else None,
                end_state=rec["states"][-1], turn_no=rec["states"][-1]["match"].get("turn_no"),
                final_hp={ak: hp[ak], ek: hp[ek]})


def matches():
    out = []
    for rec in load().values():
        b = build(rec)
        if b:
            out.append(b)
    out.sort(key=lambda m: m["start"])
    evades, hits = collections.Counter(), collections.Counter()
    for m in out:
        for t in m["turns"]:
            hits[m["enemy_class"]] += 1
            evades[m["enemy_class"]] += t["evaded"]
    for m in out:
        posts = [t["post"] for t in m["turns"] if t["post"]]
        default_post = S.median(posts) if posts else 1.0
        rposts = [t["rpost"] for t in m["turns"] if t["rpost"]]
        default_rpost = S.median(rposts) if rposts else 1.0
        m["evade_rate"] = evades[m["enemy_class"]] / hits[m["enemy_class"]] if hits[m["enemy_class"]] else 0.0
        for t in m["turns"]:
            t["ev"] = m["evade_rate"]
            if t["post"] is None:
                t["post"] = default_post
            if t["rpost"] is None:
                t["rpost"] = default_rpost
    return out
