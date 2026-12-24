"""Monte Carlo comparison of non-hindsight policies on the actual enemy timelines."""
import collections
import json
import random
import statistics as S
import sys

from common import matches, SKILLS
from replay import alt, check, timeline, match_cm, gain

PEN = {False: 1.0, True: 1.1}
N = int(sys.argv[1]) if len(sys.argv) > 1 else 200


def estimate(t, sk, foc, cms):
    """What the bot can estimate: non-crit and crit damage plus retaliation (no evasion)."""
    cm, _ = cms
    cost, mult, rt, pierce = SKILLS[sk]
    raw = t["unit"] * mult * (1.35 if foc == 100 else 1) * t["post"]
    p, c = t["p"], cm
    if sk == "Piercing Starshot":
        p, c = p + 0.35, c + (1.0 if t["poisoned"] else 0.6)
    elif sk == "Deadeye Release":
        p, c = p + foc / 500, c + foc / 100
    elif sk == "Killer Instinct":
        c += 1.5 if t["poisoned"] else 1.0
    shield = 0 if pierce else t["shield"]
    nc, cr = max(0, raw - shield), max(0, raw * c - shield)
    ret = 0 if foc == 100 else t["self_unit"] * rt * t["rpost"]
    return nc, cr, min(1.0, p), ret


def make_policy(opener, low_token_focus="deadeye", finisher=True, crit_gamble=True):
    def policy(ctx):
        t, tok, foc, m = ctx["turn"], ctx["tokens"], ctx["focus"], ctx["m"]
        avail = [s for s in SKILLS if tok >= SKILLS[s][0] and (s != "Piercing Starshot" or foc == 100)
                 and s != "Power Slash"]
        if ctx["i"] == 0 and opener:
            choice = opener(m)
            if choice and choice in avail:
                return choice
        if ctx["i"] == 1 and opener and opener(m):
            return "Slash"  # calibration Slash after a skill opener
        visible = ctx["enemy_left"]
        if m["revive_amt"] and visible > m["revive_amt"]:
            visible -= m["revive_amt"]
        est = {s: estimate(t, s, foc, ctx["cm"]) for s in avail}
        alive = [s for s in avail if est[s][3] < ctx["my_hp"]] or avail
        if finisher:
            fin = [(1.0 if est[s][0] >= visible else est[s][2]) for s in alive]
            cands = [(f, -est[s][3], -SKILLS[s][0], s) for f, s in zip(fin, alive)
                     if est[s][0] >= visible or (crit_gamble and (crit_gamble != "focused" or foc == 100)
                                                 and est[s][1] >= visible)]
            if cands:
                return max(cands)[3]
        if foc < 100:
            return "Slash"
        if tok >= 15:
            return "Piercing Starshot"
        if low_token_focus == "deadeye" and tok >= 8:
            return "Deadeye Release"
        return "Slash"
    return policy


def smart_volley_opener(m):
    return "Black Sky Volley" if m["enemy_class"].casefold() in ("archer", "grand mage") else "Deadeye Release"


POLICIES = {
    "current smart_volley": make_policy(smart_volley_opener),
    "smart_deadeye (Deadeye opener always)": make_policy(lambda m: "Deadeye Release"),
    "Volley opener always": make_policy(lambda m: "Black Sky Volley"),
    "no opener (Slash from turn 1)": make_policy(None),
    "no opener + bank tokens (focused Slash when <15 tokens)": make_policy(None, "bank"),
    "smart_volley opener + bank tokens": make_policy(smart_volley_opener, "bank"),
    "Deadeye opener always + bank tokens": make_policy(lambda m: "Deadeye Release", "bank"),
    "Deadeye opener + bank + no crit-only finisher gamble": make_policy(lambda m: "Deadeye Release", "bank", crit_gamble=False),
    "Deadeye opener + bank + crit gamble only at Focus 100": make_policy(lambda m: "Deadeye Release", "bank", crit_gamble="focused"),
    "current smart_volley, crit gamble only at Focus 100": make_policy(smart_volley_opener, crit_gamble="focused"),
    "smart_volley opener + bank + crit gamble only at Focus 100": make_policy(smart_volley_opener, "bank", crit_gamble="focused"),
    "current smart_volley, no crit-only finisher gamble": make_policy(smart_volley_opener, crit_gamble=False),
}


def run(m, tl, policy, rng, cms):
    tok, foc, cd, cr = 40, 0, 0.0, 0.0
    for i, (t, points, extended) in enumerate(tl):
        u0, e0 = points[0]
        sk = policy(dict(i=i, tokens=tok, focus=foc, enemy_left=e0 - cd, my_hp=u0 - cr, turn=t, m=m, cm=cms))
        dmg, ret = alt(t, sk, foc, rng, cms, PEN)
        cd, cr = cd + dmg, cr + ret
        tok = gain(tok, sk)
        foc = 25 if foc == 100 else min(100, foc + 25)
        outcome = check(points, cd, cr)
        if outcome != "alive":
            return outcome == "win", extended
    return False, True


def main():
    ms = [m for m in matches() if m["result"] != "UNFINISHED"]
    global_cm = S.median([t["cm_base"] for m in ms for t in m["turns"] if t["cm_base"]])
    rng = random.Random(1234)
    totals = collections.defaultdict(float)
    ext_wins = collections.defaultdict(float)
    per_match = collections.defaultdict(dict)
    by_class = collections.defaultdict(lambda: collections.defaultdict(float))
    for m in ms:
        cms = match_cm(m, global_cm)
        tl = timeline(m)
        actual = [t["skill"] for t in m["turns"]]
        pols = dict(POLICIES)
        pols["actual sequence (re-rolled luck)"] = lambda ctx, a=actual: a[ctx["i"]] if ctx["i"] < len(a) else "Slash"
        for name, pol in pols.items():
            wins = ext = 0
            for s in range(N):
                w, e = run(m, tl, pol, random.Random(f"{m['id']}-{s}"), cms)
                wins += w
                ext += w and e
            totals[name] += wins / N
            ext_wins[name] += ext / N
            per_match[m["id"]][name] = wins / N
            per_match[m["id"]][name + " |horizon"] = (wins - ext) / N
            by_class[name + " |horizon"][m["enemy_class"]] += (wins - ext) / N
            by_class[name][m["enemy_class"]] += wins / N
    print(f"{len(ms)} finished solo matches; actual wins {sum(m['result'] == 'WIN' for m in ms)}; N={N} sims per match")
    for name in sorted(totals, key=lambda k: -totals[k]):
        print(f"  {name:58s} expected wins {totals[name]:6.1f} | within real fight length {totals[name] - ext_wins[name]:5.1f}")
    classes = sorted({m["enemy_class"] for m in ms})
    count = collections.Counter(m["enemy_class"] for m in ms)
    actual_w = collections.Counter(m["enemy_class"] for m in ms if m["result"] == "WIN")
    print("by class (expected wins):", "actual", {c: f"{actual_w[c]}/{count[c]}" for c in classes})
    for name in sorted(totals, key=lambda k: -totals[k]):
        print(f"  {name[:40]:40s}", {c: f"{by_class[name][c]:.1f}/{by_class[name + ' |horizon'][c]:.1f}" for c in classes})
    json.dump(per_match, open("policies.json", "w"), indent=1)


if __name__ == "__main__":
    main()
