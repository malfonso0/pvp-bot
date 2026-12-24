"""Experimental Solo Hunter strategies; no browser actions or battle requests."""

from dataclasses import dataclass, replace
import logging
import math


logger = logging.getLogger(__name__)
MULTIPLIERS = {
    "slash": 1, "power slash": 12, "back stab": 4, "killer instinct": 6,
    "poison bloom": 16, "deadeye release": 12, "black sky volley": 20,
    "piercing starshot": 24,
}


def number(value, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} is missing or not a finite non-negative number")
    return float(value)


def whole_number(value, label: str) -> int:
    parsed = number(value, label)
    if not parsed.is_integer():
        raise ValueError(f"{label} must be a whole number")
    return int(parsed)


@dataclass(frozen=True)
class CombatContext:
    match_id: str
    turn: int
    actor: str
    target: str
    hp: float
    shield: float
    target_hp: float
    target_max_hp: float
    target_shield: float
    tokens: int
    focus: int
    poison_turns: int
    target_stunned: bool
    target_class: str = ""

    @classmethod
    def from_snapshot(cls, snapshot: dict) -> "CombatContext":
        match_id = snapshot.get("match_id")
        if not isinstance(match_id, str) or not match_id.isdecimal() or int(match_id) <= 0:
            raise ValueError("match identity is unavailable")
        state = snapshot["state"]
        me, match = state["me"], state["match"]
        if snapshot.get("busy") is not False or match["ended"] or not me["in_match"] or not me["alive"]:
            raise ValueError("battle is busy, ended, or player cannot act")
        side = state["viewer"]["side"]
        teams = state["teams"]
        own = list(teams[side]["players_by_num"].values())
        enemies = [f for other, team in teams.items() if other != side
                   for f in team["players_by_num"].values() if f["alive"]]
        if len(own) != 1 or len(enemies) != 1 or own[0]["user_id"] != me["user_id"]:
            raise ValueError("smart strategies require a Solo match with one known opponent")
        actor, target = own[0], enemies[0]
        if target["key"] != snapshot["target_key"] or state["turn"]["key"] != actor["key"]:
            raise ValueError("selected target or current turn does not belong to this decision")
        if me.get("advanced_resource_name") != "Focus":
            raise ValueError("smart strategies require the Hunter/Archer Focus resource")
        effects = target["effects"]
        poison_turns = max((whole_number(e["turns"], "poison turns")
                            for e in effects if e["key"] == "poison"), default=0)
        focus = whole_number(me["advanced_resource"], "Focus")
        if focus > 100:
            raise ValueError("Focus exceeds the supported 100-point scale")
        context = cls(
            match_id=match_id, turn=whole_number(match["turn_no"], "turn"),
            actor=actor["key"], target=target["key"],
            hp=number(actor["hp"], "player HP"), shield=number(actor["shield"], "player shield"),
            target_hp=number(target["hp"], "target HP"),
            target_max_hp=number(target["hp_max"], "target max HP"),
            target_shield=number(target["shield"], "target shield"),
            tokens=whole_number(me["tokens"], "tokens"), focus=focus, poison_turns=poison_turns,
            target_stunned=any(e["key"] == "stun" and whole_number(e["turns"], "stun turns") > 0 for e in effects),
            target_class=(target.get("advanced_class_name")
                          if isinstance(target.get("advanced_class_name"), str) else ""),
        )
        if not context.match_id or context.hp <= 0 or context.target_hp <= 0 or context.target_max_hp <= 0:
            raise ValueError("match identity or living fighter HP is unavailable")
        return context


@dataclass(frozen=True)
class Skill:
    name: str
    cost: int
    resource_cost: int = 0
    requires_full_resource: bool = False
    enabled: bool = True

    def __post_init__(self):
        for label, value in (("skill cost", self.cost), ("resource cost", self.resource_cost)):
            whole_number(value, label)

    def affordable(self, context: CombatContext) -> bool:
        required = max(self.resource_cost, 100 if self.requires_full_resource or self.name == "piercing starshot" else 0)
        return self.cost <= context.tokens and required <= context.focus


@dataclass(frozen=True)
class DamageProfile:
    event_id: int
    slash: float
    rain: float
    crit_chance: float
    crit_multiplier: float | None
    retaliation: float
    healing: float


@dataclass(frozen=True)
class Estimate:
    noncrit: float
    critical: float
    crit_chance: float
    expected: float
    shield_damage: float
    retaliation: float
    rain_tick: float

    def finish_chance(self, hp: float) -> float:
        if self.noncrit >= hp:
            return 1.0
        return self.crit_chance if self.critical >= hp else 0.0


@dataclass(frozen=True)
class Decision:
    skill: Skill
    reason: str
    estimate: Estimate | None
    score: float


class SmartStrategy:
    name = "smart"

    def __init__(self):
        self.profiles: dict[tuple[str, str, str], DamageProfile] = {}
        self.incoming: dict[tuple[str, str, str], float] = {}

    def observe(self, match_id: str, state: dict) -> None:
        for event in state.get("new_logs", []):
            details = event.get("details") or {}
            if details.get("kind") != "attack":
                continue
            actor, target = details.get("actor") or {}, details.get("target") or {}
            if not actor.get("key") or not target.get("key"):
                continue
            key = (match_id, actor["key"], target["key"])
            formula = details.get("formula") or {}
            try:
                damage = number(formula["target_damage_dealt"], "observed damage")
                self.incoming[key] = max(self.incoming.get(key, 0), damage)
                skill = details["skill"]["name"].strip().lower()
                if skill not in MULTIPLIERS:
                    continue
                old = self.profiles.get(key)
                event_id = whole_number(event["id"], "event id")
                if old is not None and event_id <= old.event_id:
                    continue
                if old is None and skill in ("deadeye release", "piercing starshot"):
                    continue
                slash = number(formula["exchange_target_damage_base"], "exchange damage")
                rain = slash
                for field in ("global_damage_multiplier", "turn_bonus_multiplier", "outgoing_multiplier",
                              "actor_exchange_damage_multiplier", "target_damage_taken_multiplier"):
                    slash *= number(formula[field], field)
                chance = old.crit_chance if old else 0.0
                if skill not in ("deadeye release", "piercing starshot"):
                    chance = min(1.0, number(formula["critical_chance"], "crit chance"))
                critical = old.crit_multiplier if old else None
                if formula.get("critical_triggered") and skill != "deadeye release":
                    bonus = 0.0
                    if skill == "killer instinct":
                        bonus = 1.5 if formula.get("target_poisoned_before_exchange") else 1.0
                    elif skill == "piercing starshot":
                        bonus = 1.0 if formula.get("target_poisoned_before_exchange") else 0.6
                    critical = max(1.0, number(formula["critical_multiplier"], "crit multiplier") - bonus)
                retaliation = old.retaliation if old else 0.0
                if skill != "back stab":
                    cost_multiplier = number(formula["retaliation_token_multiplier"], "retaliation multiplier")
                    if cost_multiplier > 0:
                        retaliation = max(retaliation, number(formula["self_damage_input"], "retaliation") / cost_multiplier)
                healing = number(formula.get("defender_cleric_passive_heal", 0), "target healing")
                if formula.get("target_poisoned_before_exchange"):
                    healing *= 2
                self.profiles[key] = DamageProfile(event_id, slash, rain, chance, critical, retaliation, healing)
            except (KeyError, TypeError, ValueError) as error:
                logger.warning("SMART calibration unavailable | match=%s event=%s | %s",
                               match_id, event.get("id"), error)

    def profile(self, context: CombatContext) -> DamageProfile | None:
        return self.profiles.get((context.match_id, context.actor, context.target))

    def estimate(self, context: CombatContext, skill: Skill, profile: DamageProfile) -> Estimate:
        focused = context.focus == 100
        raw = profile.slash * MULTIPLIERS[skill.name] * (1.35 if focused else 1)
        chance = profile.crit_chance
        critical = profile.crit_multiplier if profile.crit_multiplier is not None else 1.0
        if skill.name == "killer instinct":
            critical += 1.5 if context.poison_turns else 1.0
        elif skill.name == "deadeye release":
            chance += context.focus / 500
            critical += context.focus / 100
        elif skill.name == "piercing starshot":
            chance += 0.35
            critical += 1.0 if context.poison_turns else 0.6
        chance = min(1.0, chance)
        ignores_shield = skill.name in ("back stab", "piercing starshot")
        shield = 0 if ignores_shield else context.target_shield
        rain_tick = profile.rain * (1.5 if context.poison_turns else 1) if skill.name == "black sky volley" else 0
        healing = profile.healing * (0.5 if context.poison_turns else 1)

        def net(damage: float) -> float:
            direct = max(0, damage - shield)
            if direct >= context.target_hp:
                return direct
            # Reactive healing can occur before cast-turn rain finishes the target.
            rain = max(0, rain_tick - max(0, shield - damage))
            return max(0, direct - healing) + rain

        noncrit, crit = net(raw), net(raw * critical)
        expected = (1 - chance) * min(context.target_hp, noncrit) + chance * min(context.target_hp, crit)
        shield_damage = 0 if ignores_shield else (
            (1 - chance) * min(raw + rain_tick, shield) + chance * min(raw * critical + rain_tick, shield)
        )
        retaliation = 0 if focused else max(
            0, profile.retaliation * max(1, skill.cost) - context.shield
        )
        return Estimate(noncrit, crit, chance, expected, shield_damage, retaliation, rain_tick)

    def choose(self, context: CombatContext, skills: list[Skill]) -> Decision | None:
        supported = [skill for skill in skills if skill.name in MULTIPLIERS
                     and (skill.enabled or not skill.affordable(context))]
        for skill in skills:
            if skill.name not in MULTIPLIERS:
                logger.warning("SMART ignores unsupported skill: %s", skill.name)
        candidates = [skill for skill in supported if skill.enabled and skill.affordable(context)]
        if not candidates:
            logger.warning("SMART has no enabled affordable skill; waiting for a fresh selector")
            return None
        profile = self.profile(context)
        if profile is None:
            slash = next((skill for skill in candidates if skill.name == "slash"), None)
            if slash is None:
                logger.warning("SMART needs a Slash calibration but Slash is unavailable")
                return None
            logger.warning("SMART has no match/target damage sample; calibrating with Slash")
            return Decision(slash, "calibrate this opponent with Slash", None, 0)
        estimates = {skill: self.estimate(context, skill, profile) for skill in candidates}
        survivors = [skill for skill in candidates if estimates[skill].retaliation < context.hp]
        candidates = survivors or candidates
        finishers = [
            skill for skill in candidates
            if estimates[skill].noncrit >= context.target_hp
            or (context.focus == 100 and estimates[skill].finish_chance(context.target_hp) > 0)
        ]
        if finishers:
            skill = max(finishers, key=lambda item: (
                estimates[item].finish_chance(context.target_hp),
                -estimates[item].retaliation, -item.cost, estimates[item].expected,
            ))
            reason = ("estimated non-crit finish (if hit lands)" if
                      estimates[skill].noncrit >= context.target_hp else "best estimated crit-only finish chance")
            if profile.crit_multiplier is None:
                reason += "; base crit multiplier unobserved (using 1x lower bound)"
            return Decision(skill, reason, estimates[skill], estimates[skill].finish_chance(context.target_hp))
        scores = {skill: self.score(context, skill, estimates[skill], supported, profile) for skill in candidates}
        skill = max(candidates, key=lambda item: (scores[item], -estimates[item].retaliation, -item.cost))
        reason = self.nonlethal_reason()
        if profile.crit_multiplier is None:
            reason += "; base crit multiplier unobserved (using 1x lower bound)"
        return Decision(skill, reason, estimates[skill], scores[skill])

    def score(self, context: CombatContext, skill: Skill, estimate: Estimate,
              skills: list[Skill], profile: DamageProfile) -> float:
        raise NotImplementedError

    def nonlethal_reason(self) -> str:
        raise NotImplementedError


class SmartComboStrategy(SmartStrategy):
    name = "smart_combo"

    def _advance(self, context: CombatContext, skill: Skill, estimate: Estimate,
                 profile: DamageProfile) -> tuple[CombatContext, float]:
        poison = max(context.poison_turns, 1 if skill.name == "poison bloom" else 0)
        incoming = (0 if context.target_stunned else
                    self.incoming.get((context.match_id, context.target, context.actor), 0))
        hp = max(0, context.hp - estimate.retaliation - incoming)
        # One enemy turn elapses before the next decision; existing poison is counted once.
        # Conservatively credit delayed damage only when we expect to reach that decision.
        poison_damage = context.target_max_hp * 0.01 if poison and hp > 0 else 0
        shield = max(0, context.target_shield - estimate.shield_damage)
        rain_damage = 0.0
        for _ in range(2 if estimate.rain_tick and hp > 0 else 0):
            rain_damage += max(0, estimate.rain_tick - shield)
            shield = max(0, shield - estimate.rain_tick)
        poison_blocked = min(poison_damage, shield)
        poison_damage -= poison_blocked
        shield -= poison_blocked
        damage = min(context.target_hp, estimate.expected + rain_damage + poison_damage)
        next_context = replace(
            context, turn=context.turn + 2,
            hp=hp, shield=0,
            target_hp=max(0, context.target_hp - damage), target_shield=shield,
            tokens=context.tokens - skill.cost + (3 if skill.name == "slash" else 0),
            focus=25 if context.focus == 100 else min(100, context.focus - skill.resource_cost + 25),
            poison_turns=max(0, poison - 1), target_stunned=False,
        )
        return next_context, damage

    def _future(self, context: CombatContext, skills: list[Skill], profile: DamageProfile, depth: int) -> float:
        if depth == 0 or context.hp <= 0 or context.target_hp <= 0:
            return 0
        scores = []
        for skill in skills:
            if not skill.affordable(context):
                continue
            estimate = self.estimate(context, skill, profile)
            if estimate.retaliation >= context.hp:
                continue
            next_context, damage = self._advance(context, skill, estimate, profile)
            scores.append(damage + 0.9 * self._future(next_context, skills, profile, depth - 1))
        return max(scores, default=0)

    def score(self, context: CombatContext, skill: Skill, estimate: Estimate,
              skills: list[Skill], profile: DamageProfile) -> float:
        next_context, damage = self._advance(context, skill, estimate, profile)
        return damage + 0.9 * self._future(next_context, skills, profile, 2)

    def nonlethal_reason(self) -> str:
        return "best three-action poison/Focus/token plan (replanned next turn)"


class SmartSustainStrategy(SmartComboStrategy):
    name = "smart_sustain"

    def _cycle_score(self, context: CombatContext, skill: Skill, estimate: Estimate,
                     slash: Skill, profile: DamageProfile) -> float:
        _, damage = self._advance(context, skill, estimate, profile)
        funding_turns = max(
            math.ceil(skill.cost / 3),
            math.ceil(skill.resource_cost / 25) - 1,
            3 if skill.requires_full_resource or skill.name == "piercing starshot" else 0,
        )
        # Charge every cast for replenishing its resources, even with starting tokens.
        slash_damage = self.estimate(context, slash, profile).expected
        return (damage + funding_turns * slash_damage) / (1 + funding_turns)

    def score(self, context: CombatContext, skill: Skill, estimate: Estimate,
              skills: list[Skill], profile: DamageProfile) -> float:
        slash = next((item for item in skills if item.name == "slash" and item.enabled
                      and item.affordable(context)), None)
        if slash is None:
            return estimate.expected
        if skill.name != "slash":
            return self._cycle_score(context, skill, estimate, slash, profile)
        best = estimate.expected
        for target in skills:
            if target.affordable(context):
                continue
            projected = context
            wait = 0
            # Evaluate one saving path per skill, not combinations of future skills.
            max_wait = max(0, math.ceil((target.cost - context.tokens) / 3)) + 4
            while not target.affordable(projected) and wait < max_wait:
                slash_estimate = self.estimate(projected, slash, profile)
                projected, _ = self._advance(projected, slash, slash_estimate, profile)
                wait += 1
                if projected.hp <= 0 or projected.target_hp <= 0:
                    break
            if (not target.affordable(projected) or projected.hp <= 0 or projected.target_hp <= 0):
                continue
            target_estimate = self.estimate(projected, target, profile)
            if target_estimate.retaliation >= projected.hp:
                continue
            rate = self._cycle_score(projected, target, target_estimate, slash, profile)
            best = max(best, rate * 0.9 ** wait)
        return best

    def nonlethal_reason(self) -> str:
        return "best resource-funded damage per action (Slash saving paths; replanned next turn)"


class SmartDeadeyeStrategy(SmartStrategy):
    name = "smart_deadeye"

    def __init__(self):
        super().__init__()
        self.own_attacks: set[tuple[str, str]] = set()

    def observe(self, match_id: str, state: dict) -> None:
        for event in state.get("new_logs", []):
            details = event.get("details") or {}
            if details.get("kind") != "attack":
                continue
            actor = details.get("actor") or {}
            if actor.get("key"):
                self.own_attacks.add((match_id, actor["key"]))
        super().observe(match_id, state)

    def choose(self, context: CombatContext, skills: list[Skill]) -> Decision | None:
        if context.turn == 1 and (context.match_id, context.actor) not in self.own_attacks:
            deadeye = next((skill for skill in skills if skill.name == "deadeye release"
                            and skill.enabled and skill.affordable(context)), None)
            if deadeye is not None:
                return Decision(deadeye, "open with Deadeye Release; Slash next to calibrate", None, 0)
        return super().choose(context, skills)

    def score(self, context: CombatContext, skill: Skill, estimate: Estimate,
              skills: list[Skill], profile: DamageProfile) -> float:
        if context.focus < 100:
            preferred = "slash"
        elif context.tokens >= 15:
            preferred = "piercing starshot"
        else:
            preferred = "slash"

        affordable = {item.name for item in skills if item.enabled and item.affordable(context)}
        if preferred in affordable:
            return float(skill.name == preferred)
        if "slash" in affordable:
            return float(skill.name == "slash")
        return estimate.expected - estimate.retaliation

    def nonlethal_reason(self) -> str:
        return "building Focus with Slash for the next banked finisher"


class SmartVolleyStrategy(SmartDeadeyeStrategy):
    name = "smart_volley"
    volley_classes = {"archer", "grand mage"}

    def choose(self, context: CombatContext, skills: list[Skill]) -> Decision | None:
        if (context.turn == 1 and (context.match_id, context.actor) not in self.own_attacks
                and context.target_class.strip().casefold() in self.volley_classes):
            volley = next((skill for skill in skills if skill.name == "black sky volley"
                           and skill.enabled and skill.affordable(context)), None)
            if volley is not None:
                return Decision(volley, "open with Black Sky Volley against this class", None, 0)
        return super().choose(context, skills)


SMART_STRATEGIES = {
    SmartSustainStrategy.name: SmartSustainStrategy,
    SmartComboStrategy.name: SmartComboStrategy,
    SmartDeadeyeStrategy.name: SmartDeadeyeStrategy,
    SmartVolleyStrategy.name: SmartVolleyStrategy,
}
