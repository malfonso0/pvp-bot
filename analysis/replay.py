"""Counterfactual replay of Solo matches.

The enemy's actual timeline (their hits, heals, shields, poison ticks, stuns) is kept fixed.
Only our skill choices change: per-turn damage uses the calibrated 1x unit for that turn and
retaliation uses the calibrated self unit for that turn.
"""
import collections
import statistics as S

from common import SKILLS, SHORT

EXT_TURNS = 40
TOKEN_CAP = 40


def gain(tokens, skill):
    return min(TOKEN_CAP, tokens - SKILLS[skill][0] + (3 if skill == "Slash" else 0))


def match_cm(m, global_cm, global_rcm=1.865):
    vals = [t["cm_base"] for t in m["turns"] if t["cm_base"]]
    rvals = [t["rc_m"] for t in m["turns"] if t["rc_m"]]
    return (S.median(vals) if vals else global_cm, S.median(rvals) if rvals else global_rcm)


def alt(t, skill, focus, mode, cms, pen):
    cm, rcm = cms
    cost, mult, rt, pierce = SKILLS[skill]
    focused = focus == 100
    poisoned = t["poisoned"]
    unit = t["unit"] * (pen[poisoned] if skill == "Back Stab" else 1)
    raw = unit * mult * (1.35 if focused else 1)
    p, c = t["p"], cm
    if skill == "Piercing Starshot":
        p += 0.35
        c += 1.0 if poisoned else 0.6
    elif skill == "Deadeye Release":
        p += focus / 500
        c += focus / 100
    elif skill == "Killer Instinct":
        c += 1.5 if poisoned else 1.0
    p = min(1.0, p)
    expected_rc = 1 + t["rc_p"] * (rcm - 1)
    if hasattr(mode, "random"):  # Monte Carlo sample
        crit = mode.random() < p
        factor = 0.0 if mode.random() < t["ev"] else (c if crit else 1.0)
        rfactor = rcm if mode.random() < t["rc_p"] else 1.0
    elif mode == "none":
        factor, rfactor = 1.0 - t["ev"], expected_rc
    elif mode == "exp":
        factor, rfactor = (1 + p * (c - 1)) * (1.0 - t["ev"]), expected_rc
    elif mode == "all":
        factor, rfactor = c, 1.0
    else:  # replay of the logged crit and evasion flags
        factor = 0.0 if t["evaded"] else (c if mode else 1.0)
        rfactor = (t["rc_m"] or rcm) if t["rc"] else 1.0
    dmg = raw * factor * t["post"]
    if not pierce:
        dmg = max(0.0, dmg - t["shield"])
    if skill == "Black Sky Volley":
        dmg += 3 * t["unit"] * (1.5 if poisoned else 1)
    ret = 0.0 if focused else max(0.0, t["self_unit"] * rt * rfactor * t["rpost"] - t["my_shield"])
    return dmg, ret


def timeline(m, ext=EXT_TURNS):
    """Per decision: (turn dict, [(U, E), ...] checkpoints from this attack until the next one)."""
    turns, cps = m["turns"], m["cps"]
    out = []
    for i, t in enumerate(turns):
        end = turns[i + 1]["cp"] if i + 1 < len(turns) else len(cps)
        out.append((t, [(u, e) for u, e, _ in cps[t["cp"]:end]], False))
    if ext:
        k = min(6, len(turns) - 1)
        if k >= 1:
            starts = [cps[t["cp"]] for t in turns[-k - 1:]]
            du = (starts[-1][0] - starts[0][0]) / k
            de = (starts[-1][1] - starts[0][1]) / k
        else:
            du, de = -m["me"]["hp_max"] * 0.05, 0.0
        du = min(du, -1.0)
        last = turns[-1]
        tail = turns[-4:]
        synth = dict(last, unit=S.mean(x["unit"] for x in tail), self_unit=S.mean(x["self_unit"] for x in tail),
                     p=S.mean(x["p"] for x in tail), poisoned=False, shield=0, my_shield=0, evaded=False)
        u, e = cps[-1][0], cps[-1][1]
        for _ in range(ext):
            out.append((synth, [(u, e), (u + du, e + de)], True))
            u, e = u + du, e + de
    return out


def check(points, nd, nr):
    for u, e in points:
        if u - nr <= 0:
            return "dead"
        if e - nd <= 0:
            return "win"
    return "alive"


def prune(points, cap=24):
    points.sort(key=lambda x: (-x[0], x[1]))
    kept, best_r = [], float("inf")
    for p in points:
        if p[1] < best_r:
            kept.append(p)
            best_r = p[1]
    if len(kept) > cap:
        step = len(kept) / cap
        kept = [kept[int(i * step)] for i in range(cap)]
    return kept


def path_list(path):
    out = []
    while path:
        out.append(path[0])
        path = path[1]
    return out[::-1]


def best_plan(m, mode, cm, pen, ext=EXT_TURNS, skills=tuple(SKILLS)):
    """Earliest win over all skill sequences (hindsight). Returns (turn index, extended?, path) or None."""
    states = {(40, 0): [(0.0, 0.0, None)]}
    for i, (t, points, extended) in enumerate(timeline(m, ext)):
        new = collections.defaultdict(list)
        wins = []
        for (tok, foc), pts in states.items():
            for sk in skills:
                cost = SKILLS[sk][0]
                if tok < cost or (sk == "Piercing Starshot" and foc < 100):
                    continue
                dmg, ret = alt(t, sk, foc, mode, cm, pen)
                key = (gain(tok, sk), 25 if foc == 100 else min(100, foc + 25))
                for cd, cr, path in pts:
                    nd, nr = cd + dmg, cr + ret
                    outcome = check(points, nd, nr)
                    if outcome == "win":
                        wins.append((points[0][0] - nr, (sk, path)))
                    elif outcome == "alive":
                        new[key].append((nd, nr, (sk, path)))
        if wins:
            hp_left, path = max(wins, key=lambda w: w[0])
            return i, extended, path_list(path), hp_left
        states = {k: prune(v) for k, v in new.items() if v}
        if not states:
            return None
    return None


def max_damage(m, mode, cm, pen):
    """Most damage we could have dealt within our actual number of attacks (ignoring survival)."""
    states = {(40, 0): 0.0}
    for t, _, extended in timeline(m, 0):
        new = {}
        for (tok, foc), dmg_sum in states.items():
            for sk in SKILLS:
                cost = SKILLS[sk][0]
                if tok < cost or (sk == "Piercing Starshot" and foc < 100):
                    continue
                dmg, _ = alt(t, sk, foc, mode, cm, pen)
                key = (gain(tok, sk), 25 if foc == 100 else min(100, foc + 25))
                new[key] = max(new.get(key, 0.0), dmg_sum + dmg)
        states = new
    return max(states.values())


def replay_policy(m, policy, mode, cm, pen, ext=EXT_TURNS):
    """Run a non-hindsight policy along the timeline. Returns ('WIN'|'LOSS'|'DRAW', turn index, path)."""
    tok, foc, cd, cr = 40, 0, 0.0, 0.0
    path = []
    for i, (t, points, extended) in enumerate(timeline(m, ext)):
        u0, e0 = points[0]
        ctx = dict(i=i, tokens=tok, focus=foc, enemy_left=e0 - cd, my_hp=u0 - cr, turn=t, m=m, cm=cm, pen=pen,
                   enemy_max=m["en"]["hp_max"], my_max=m["me"]["hp_max"])
        sk = policy(ctx)
        cost = SKILLS[sk][0]
        dmg, ret = alt(t, sk, foc, mode, cm, pen)
        cd, cr = cd + dmg, cr + ret
        tok = gain(tok, sk)
        foc = 25 if foc == 100 else min(100, foc + 25)
        path.append(sk)
        outcome = check(points, cd, cr)
        if outcome != "alive":
            return ("WIN" if outcome == "win" else "LOSS"), i, extended, path
    return "DRAW", None, True, path


def compress(path):
    out = []
    for sk in path:
        s = SHORT[sk]
        if out and out[-1][0] == s:
            out[-1][1] += 1
        else:
            out.append([s, 1])
    return " ".join(f"{s}x{n}" if n > 1 else s for s, n in out)
