from copy import deepcopy
from dataclasses import replace
import json
import io
import unittest
from unittest.mock import AsyncMock, patch

from playwright.async_api import Error as PlaywrightError, Locator

from pvp_bot import PVPAutomation, main
from pvp_strategies import (
    CombatContext, DamageProfile, Skill, SmartSustainStrategy, SmartComboStrategy,
    SmartDeadeyeStrategy, SmartVolleyStrategy, SmartStrategy,
)


CONTEXT = CombatContext(
    match_id="12", turn=3, actor="ally:1", target="enemy:2", hp=1_000_000, shield=0,
    target_hp=1_000_000, target_max_hp=1_000_000, target_shield=0, tokens=15, focus=0,
    poison_turns=0, target_stunned=False,
)
PROFILE = DamageProfile(1, slash=4200, rain=8400, crit_chance=0.3, crit_multiplier=2,
                        retaliation=1000, healing=0)
SKILLS = [
    Skill("slash", 0), Skill("power slash", 9), Skill("back stab", 3),
    Skill("killer instinct", 5), Skill("poison bloom", 12), Skill("deadeye release", 8),
    Skill("black sky volley", 15), Skill("piercing starshot", 15, 100, True),
]


def required[T](value: T | None) -> T:
    assert value is not None, "Expected a calibrated decision, profile, or initialized browser"
    return value


def strategy(kind: type[SmartStrategy] = SmartSustainStrategy) -> SmartStrategy:
    result = kind()
    result.profiles[("12", "ally:1", "enemy:2")] = PROFILE
    return result


def snapshot():
    return {
        "match_id": "12", "target_key": "enemy:2", "busy": False,
        "state": {
            "ok": True, "match": {"turn_no": 3, "ended": False},
            "me": {
                "user_id": 1, "in_match": True, "alive": True, "tokens": 15,
                "advanced_resource_name": "Focus", "advanced_resource": 0,
                "skills": [
                    {"id": str(i), "name": skill.name.title(), "cost": skill.cost,
                     "resource_cost": skill.resource_cost, "requires_full_resource": int(skill.requires_full_resource)}
                    for i, skill in enumerate(SKILLS)
                ],
            },
            "viewer": {"side": "ally"}, "turn": {"key": "ally:1"},
            "teams": {
                "ally": {"players_by_num": {"1": {
                    "key": "ally:1", "user_id": 1, "username": "Hunter", "role": "Hunter",
                    "hp": 1_000_000, "hp_max": 1_000_000, "shield": 0, "alive": True, "effects": [],
                }}},
                "enemy": {"players_by_num": {"1": {
                    "key": "enemy:2", "user_id": 2, "username": "Opponent", "role": "Warrior",
                    "advanced_class_name": "Archer",
                    "hp": 9000, "hp_max": 1_000_000, "shield": 0, "alive": True, "effects": [],
                }}},
            },
            "new_logs": [],
        },
    }


class SmartDecisionTests(unittest.TestCase):
    def test_both_take_a_finisher_before_any_setup(self):
        for kind in (SmartSustainStrategy, SmartComboStrategy):
            for hp, expected in ((4000, "slash"), (9000, "back stab")):
                with self.subTest(strategy=kind.name, hp=hp):
                    decision = required(strategy(kind).choose(replace(CONTEXT, target_hp=hp, focus=75), SKILLS))
                    self.assertEqual(decision.skill.name, expected)
                    self.assertIn("non-crit finish", decision.reason)

    def test_shields_and_full_focus_change_the_finisher(self):
        context = replace(CONTEXT, target_hp=100_000, target_shield=100_000, focus=100, poison_turns=2)
        for kind in (SmartSustainStrategy, SmartComboStrategy):
            decision = required(strategy(kind).choose(context, SKILLS))
            self.assertEqual(decision.skill.name, "piercing starshot")
            self.assertEqual(required(decision.estimate).noncrit, 136080)
            self.assertEqual(required(decision.estimate).retaliation, 0)

    def test_cast_turn_rain_is_a_finish_but_future_poison_is_not(self):
        context = replace(CONTEXT, target_hp=90_000, poison_turns=2)
        for kind in (SmartSustainStrategy, SmartComboStrategy):
            decision = required(strategy(kind).choose(context, SKILLS))
            self.assertEqual(decision.skill.name, "black sky volley")
            self.assertIn("non-crit finish", decision.reason)
            # A large max HP does not turn a later poison tick into a guaranteed immediate kill.
            bloom = [Skill("slash", 0), Skill("poison bloom", 12)]
            decision = required(strategy(kind).choose(
                replace(context, target_hp=100_000, target_max_hp=100_000_000, focus=100), bloom
            ))
            self.assertIn("crit-only", decision.reason)

    def test_both_can_save_tokens_and_focus_instead_of_spamming_stab(self):
        context = replace(CONTEXT, tokens=12, focus=75, poison_turns=2)
        skills = [replace(skill, enabled=skill.affordable(context)) for skill in SKILLS]
        sustain = required(strategy().choose(context, skills))
        combo = required(strategy(SmartComboStrategy).choose(context, skills))
        self.assertEqual(sustain.skill.name, "slash")
        self.assertEqual(combo.skill.name, "slash")
        self.assertIn("three-action", combo.reason)

    def test_sustain_charges_for_funding_even_with_starting_tokens(self):
        model = strategy()
        assert isinstance(model, SmartSustainStrategy)
        context = replace(CONTEXT, tokens=40)
        slash, stab = Skill("slash", 0), Skill("back stab", 3)
        estimate = model.estimate(context, stab, PROFILE)
        # A repeatable Back Stab cycle costs one Slash action plus one cast.
        score = model.score(context, stab, estimate, [slash, stab], PROFILE)
        self.assertEqual(score, (estimate.expected + model.estimate(context, slash, PROFILE).expected) / 2)

    def test_sustain_breaks_the_depleted_token_loop_over_many_actions(self):
        start = replace(CONTEXT, tokens=40, hp=10_000_000,
                        target_hp=10_000_000, target_max_hp=10_000_000)

        def simulate(greedy):
            model = strategy()
            assert isinstance(model, SmartSustainStrategy)
            context, total, choices = start, 0, []
            for _ in range(48):
                skills = [replace(skill, enabled=skill.affordable(context)) for skill in SKILLS]
                if greedy:
                    skill = max((s for s in skills if s.enabled),
                                key=lambda s: model.estimate(context, s, PROFILE).expected)
                else:
                    skill = required(model.choose(context, skills)).skill
                estimate = model.estimate(context, skill, PROFILE)
                choices.append(skill.name)
                context, damage = model._advance(context, skill, estimate, PROFILE)
                total += damage
            return total, choices

        sustained_damage, sustained_choices = simulate(False)
        greedy_damage, greedy_choices = simulate(True)
        self.assertTrue(all(name in ("slash", "back stab") for name in greedy_choices[8:]))
        for offset in range(8, 48, 8):
            self.assertTrue(any(name not in ("slash", "back stab")
                                for name in sustained_choices[offset:offset + 8]))
        self.assertGreater(sustained_damage, greedy_damage)

    def test_sustain_respects_filters_and_cannot_save_through_predicted_death(self):
        model = strategy()
        context = replace(CONTEXT, tokens=3, focus=50)
        skills = [Skill("slash", 0), Skill("back stab", 3)]
        self.assertEqual(required(model.choose(context, skills)).skill.name, "back stab")
        model.incoming[("12", "enemy:2", "ally:1")] = 4000
        skills.append(Skill("deadeye release", 8, enabled=False))
        self.assertEqual(required(model.choose(replace(context, hp=6000), skills)).skill.name, "back stab")

    def test_poison_setup_and_existing_poison_are_not_double_counted(self):
        combo = strategy(SmartComboStrategy)
        assert isinstance(combo, SmartComboStrategy)
        context = replace(CONTEXT, tokens=20, focus=25, target_hp=10_000_000, target_max_hp=10_000_000)
        self.assertEqual(required(combo.choose(context, SKILLS)).skill.name, "poison bloom")
        poisoned = replace(context, poison_turns=3)
        bloom = Skill("poison bloom", 12)
        estimate = combo.estimate(poisoned, bloom, PROFILE)
        next_context, damage = combo._advance(poisoned, bloom, estimate, PROFILE)
        self.assertEqual(damage, estimate.expected + 100_000)
        self.assertEqual(next_context.poison_turns, 2)
        self.assertNotEqual(required(combo.choose(poisoned, SKILLS)).skill.name, "poison bloom")

    def test_projection_consumes_focus_once_and_does_not_reuse_shields(self):
        combo = strategy(SmartComboStrategy)
        assert isinstance(combo, SmartComboStrategy)
        context = replace(CONTEXT, focus=100, shield=5000)
        deadeye = combo.estimate(context, Skill("deadeye release", 8), PROFILE)
        self.assertEqual(deadeye.crit_chance, 0.5)
        self.assertEqual(deadeye.critical, PROFILE.slash * 12 * 1.35 * 3)
        starshot = Skill("piercing starshot", 15, 100, True)
        estimate = combo.estimate(context, starshot, PROFILE)
        after, _ = combo._advance(context, starshot, estimate, PROFILE)
        self.assertEqual((after.focus, after.tokens, after.shield), (25, 0, 0))
        slash = Skill("slash", 0)
        after2, _ = combo._advance(after, slash, combo.estimate(after, slash, PROFILE), PROFILE)
        self.assertEqual((after2.focus, after2.tokens), (50, 3))

    def test_projection_does_not_credit_delayed_damage_after_predicted_death(self):
        combo = strategy(SmartComboStrategy)
        assert isinstance(combo, SmartComboStrategy)
        context = replace(CONTEXT, hp=20_000, poison_turns=2)
        combo.incoming[("12", "enemy:2", "ally:1")] = 30_000
        volley = Skill("black sky volley", 15)
        estimate = combo.estimate(context, volley, PROFILE)
        after, damage = combo._advance(context, volley, estimate, PROFILE)
        self.assertEqual(after.hp, 0)
        self.assertEqual(damage, estimate.expected)

    def test_healing_between_direct_hit_and_rain_prevents_false_finish(self):
        model = strategy()
        context = replace(CONTEXT, target_hp=90_000)
        estimate = model.estimate(context, Skill("black sky volley", 15), replace(PROFILE, healing=10_000))
        self.assertLess(estimate.noncrit, context.target_hp)
        self.assertEqual(estimate.finish_chance(context.target_hp), PROFILE.crit_chance)

    def test_disabled_expensive_and_unknown_skills_cannot_be_selected(self):
        context = replace(CONTEXT, tokens=3, focus=0)
        skills = [Skill("slash", 0), Skill("back stab", 3, enabled=False),
                  Skill("piercing starshot", 0), Skill("power slash", 9), Skill("unknown attack", 0)]
        for kind in (SmartSustainStrategy, SmartComboStrategy):
            with self.assertLogs("pvp_strategies", level="WARNING"):
                decision = required(strategy(kind).choose(context, skills))
            self.assertEqual(decision.skill.name, "slash")
        with self.assertLogs("pvp_strategies", level="WARNING"):
            self.assertIsNone(strategy().choose(CONTEXT, [Skill("slash", 0, enabled=False)]))

    def test_no_match_or_target_sample_probes_slash_instead_of_reusing_4200(self):
        for context in (replace(CONTEXT, match_id="13"), replace(CONTEXT, target="enemy:3")):
            with self.assertLogs("pvp_strategies", level="WARNING"):
                decision = required(strategy().choose(context, SKILLS))
            self.assertEqual(decision.skill.name, "slash")
            self.assertIsNone(decision.estimate)

    def test_deadeye_opener_builds_focus_and_banks_the_next_finisher(self):
        model = SmartDeadeyeStrategy()
        start = replace(CONTEXT, turn=1, tokens=40, focus=0)
        opening = required(model.choose(start, SKILLS))
        self.assertEqual(opening.skill.name, "deadeye release")
        self.assertIsNone(opening.estimate)

        model.observe("12", {"new_logs": [{
            "id": 1, "details": {
                "kind": "attack", "actor": {"key": CONTEXT.actor},
                "target": {"key": CONTEXT.target}, "skill": {"name": "Deadeye Release"},
                "formula": {"target_damage_dealt": 50_000},
            },
        }]})
        calibration = required(model.choose(replace(CONTEXT, turn=3, tokens=32, focus=25), SKILLS))
        self.assertEqual(calibration.skill.name, "slash")
        self.assertIsNone(calibration.estimate)

        model.profiles[("12", CONTEXT.actor, CONTEXT.target)] = PROFILE
        for focus, tokens, expected in (
            (50, 32, "slash"), (75, 35, "slash"), (100, 15, "piercing starshot"),
            (100, 14, "slash"), (100, 8, "slash"), (100, 7, "slash"),
        ):
            context = replace(CONTEXT, focus=focus, tokens=tokens)
            self.assertEqual(required(model.choose(context, SKILLS)).skill.name, expected)

    def test_deadeye_strategy_keeps_finishes_and_disabled_skill_guards(self):
        model = strategy(SmartDeadeyeStrategy)
        finish = required(model.choose(replace(CONTEXT, focus=75, target_hp=4_000), SKILLS))
        self.assertEqual(finish.skill.name, "slash")
        unavailable = [replace(skill, enabled=skill.name != "piercing starshot") for skill in SKILLS]
        decision = required(model.choose(replace(CONTEXT, focus=100, tokens=20), unavailable))
        self.assertEqual(decision.skill.name, "slash")
        bot = PVPAutomation(strategy="smart_deadeye")
        self.assertIsInstance(bot.smart_strategy, SmartDeadeyeStrategy)
        self.assertEqual(PVPAutomation().strategy, "balanced_skills")

    def test_volley_opener_is_class_targeted_and_falls_back_safely(self):
        model = SmartVolleyStrategy()
        start = replace(CONTEXT, turn=1, tokens=40)
        self.assertEqual(required(model.choose(start, SKILLS)).skill.name, "deadeye release")
        self.assertEqual(
            CombatContext.from_snapshot(snapshot()).target_class, "Archer"
        )
        for target_class in ("Archer", "Grand Mage", " gRaNd MaGe "):
            with self.subTest(target_class=target_class):
                decision = required(model.choose(replace(start, target_class=target_class), SKILLS))
                self.assertEqual(decision.skill.name, "black sky volley")
                self.assertIsNone(decision.estimate)

        unavailable = [replace(skill, enabled=skill.name != "black sky volley") for skill in SKILLS]
        decision = required(model.choose(replace(start, target_class="Archer"), unavailable))
        self.assertEqual(decision.skill.name, "deadeye release")
        model.own_attacks.add(("12", CONTEXT.actor))
        decision = required(model.choose(replace(start, target_class="Archer"), SKILLS))
        self.assertEqual(decision.skill.name, "slash")

    def test_volley_opener_keeps_finish_and_normal_deadeye_rotation(self):
        model = strategy(SmartVolleyStrategy)
        finish = required(model.choose(
            replace(CONTEXT, turn=3, target_class="Archer", target_hp=4_000), SKILLS
        ))
        self.assertEqual(finish.skill.name, "slash")

        model.profiles[("12", CONTEXT.actor, CONTEXT.target)] = PROFILE
        context = replace(CONTEXT, target_class="Archer", focus=100, tokens=15)
        self.assertEqual(required(model.choose(context, SKILLS)).skill.name, "piercing starshot")

        bot = PVPAutomation(strategy="smart_volley")
        self.assertIsInstance(bot.smart_strategy, SmartVolleyStrategy)

    def test_known_fatal_retaliation_does_not_beat_a_surviving_finish(self):
        context = replace(CONTEXT, hp=4000, target_hp=10_000)
        for kind in (SmartSustainStrategy, SmartComboStrategy):
            for stunned in (False, True):
                decision = required(strategy(kind).choose(replace(context, target_stunned=stunned), SKILLS))
                self.assertEqual(decision.skill.name, "back stab")
                self.assertLess(required(decision.estimate).retaliation, context.hp)

    def test_crit_finisher_uses_probability_not_mean_damage_as_a_guarantee(self):
        context = replace(CONTEXT, target_hp=95_000, focus=100)
        choices = [Skill("slash", 0), Skill("power slash", 9), Skill("poison bloom", 12)]
        for kind in (SmartSustainStrategy, SmartComboStrategy, SmartDeadeyeStrategy, SmartVolleyStrategy):
            decision = required(strategy(kind).choose(context, choices))
            self.assertEqual(decision.skill.name, "power slash")
            self.assertIn("crit-only", decision.reason)
            self.assertLess(required(decision.estimate).noncrit, context.target_hp)
            self.assertEqual(decision.score, 0.3)
            unfocused = required(strategy(kind).choose(replace(context, focus=0), choices))
            self.assertNotIn("crit-only finish chance", unfocused.reason)

    def test_calibration_uses_formula_not_crit_focus_evasion_or_shielded_output(self):
        model = SmartSustainStrategy()
        event = {
            "id": 5, "details": {
                "kind": "attack", "actor": {"key": CONTEXT.actor}, "target": {"key": CONTEXT.target},
                "skill": {"name": "Slash"},
                "formula": {
                    "target_damage_dealt": 0, "exchange_target_damage_base": 8000,
                    "global_damage_multiplier": 0.5, "turn_bonus_multiplier": 1.2,
                    "outgoing_multiplier": 1, "actor_exchange_damage_multiplier": 1,
                    "target_damage_taken_multiplier": 1, "critical_chance": 0.3,
                    "critical_triggered": True, "critical_multiplier": 2,
                    "retaliation_token_multiplier": 1, "self_damage_input": 1000,
                },
            },
        }
        model.observe("12", {"new_logs": [event]})
        self.assertEqual(required(model.profile(CONTEXT)).slash, 4800)
        older = deepcopy(event)
        older["id"] = 4
        older["details"]["formula"]["exchange_target_damage_base"] = 999999
        model.observe("12", {"new_logs": [older, event]})
        self.assertEqual(required(model.profile(CONTEXT)).slash, 4800)
        for event_id, name, multiplier, chance in (
            (6, "Killer Instinct", 3.5, 0.3),
            (7, "Piercing Starshot", 3.0, 0.65),
            (8, "Deadeye Release", 3.0, 0.5),
        ):
            boosted = deepcopy(event)
            boosted["id"] = event_id
            boosted["details"]["skill"]["name"] = name
            boosted["details"]["formula"].update(
                critical_multiplier=multiplier, critical_chance=chance,
                target_poisoned_before_exchange=True,
            )
            model.observe("12", {"new_logs": [boosted]})
            profile = required(model.profile(CONTEXT))
            self.assertEqual(profile.crit_chance, 0.3)
            self.assertEqual(profile.crit_multiplier, 2)
        self.assertIsNone(SmartComboStrategy().profile(CONTEXT))

    def test_context_requires_actual_selected_target_turn_and_focus(self):
        good = snapshot()
        self.assertEqual(CombatContext.from_snapshot(good).target_hp, 9000)
        for change in ("target", "turn", "focus", "busy", "match", "hp", "fractional"):
            bad = deepcopy(good)
            if change == "target":
                bad["target_key"] = "enemy:3"
            elif change == "turn":
                bad["state"]["turn"]["key"] = "enemy:2"
            elif change == "focus":
                bad["state"]["me"]["advanced_resource"] = None
            elif change == "busy":
                bad["busy"] = True
            elif change == "match":
                bad["match_id"] = None
            elif change == "fractional":
                bad["state"]["me"]["tokens"] = 3.5
            else:
                bad["state"]["teams"]["enemy"]["players_by_num"]["1"]["hp"] = float("nan")
            with self.subTest(change=change), self.assertRaises(ValueError):
                CombatContext.from_snapshot(bad)


class SmartBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = PVPAutomation(headless=True, strategy="smart_combo")
        await self.bot.init_browser()
        self.addAsyncCleanup(self.bot.close_browser)
        self.page = required(self.bot.page)
        data = snapshot()
        buttons = "".join(
            f'<button class="skillCard" data-skill-id="{i}" data-cost="{skill.cost}"'
            f' data-resource-cost="{skill.resource_cost}" data-requires-full-resource="{int(skill.requires_full_resource)}">'
            f'{skill.name.title()}</button>'
            for i, skill in enumerate(SKILLS)
        )
        html = (
            '<div id="turnMeta">Allied turn slot 1</div><div id="myTokens">15</div>'
            '<div id="advancedResourceValue">0/100</div><div id="skillsModal">'
            + buttons + '</div><script>'
            + f'let stateData = {json.dumps(data["state"])};'
            + 'let selectedTargetKey = "enemy:2"; let battleActionPending = false;'
            + 'const clicked = []; document.querySelectorAll("button").forEach(b =>'
            + 'b.onclick = () => clicked.push(b.dataset.skillId));</script>'
        )

        async def route(request_route):
            await request_route.fulfill(content_type="text/html", body=html)

        await self.page.route("**/*", route)
        await self.page.goto("https://demonicscans.org/pvp_battle.php?match_id=12")
        required(self.bot.smart_strategy).profiles[("12", "ally:1", "enemy:2")] = PROFILE

    async def test_real_selector_finishes_once_and_honors_filters(self):
        with patch("pvp_bot.asyncio.sleep", new_callable=AsyncMock):
            self.assertTrue(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), ["2"])
        self.assertEqual(self.bot.skills_counter["Back Stab"], 1)
        self.bot.normalized_not_allowed_buttons = {"back stab", "power slash"}
        with patch("pvp_bot.asyncio.sleep", new_callable=AsyncMock):
            self.assertTrue(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), ["2", "3"])

    async def test_sustain_uses_slash_to_save_at_three_tokens_in_real_selector(self):
        self.bot.strategy = "smart_sustain"
        self.bot.smart_strategy = strategy()
        await self.page.evaluate("""() => {
            stateData.me.tokens = 3;
            stateData.me.advanced_resource = 50;
            stateData.teams.enemy.players_by_num['1'].hp = 1000000;
            document.querySelector('#myTokens').textContent = '3';
            document.querySelector('#advancedResourceValue').textContent = '50/100';
            document.querySelectorAll('button').forEach(b =>
                b.disabled = Number(b.dataset.cost) > 3 || Number(b.dataset.resourceCost) > 50);
        }""")
        with patch("pvp_bot.asyncio.sleep", new_callable=AsyncMock):
            self.assertTrue(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), ["0"])
        self.assertEqual(dict(self.bot.skills_counter), {})

    async def test_target_hp_change_before_click_cancels_the_decision(self):
        original = self.bot._smart_selection_still_current

        async def change_then_recheck():
            await self.page.evaluate("stateData.teams.enemy.players_by_num['1'].hp = 1000000")
            return await original()

        self.bot._smart_selection_still_current = change_then_recheck
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            self.assertFalse(await self.bot.bot_play())
        self.assertIn("replanning next iteration", "\n".join(logs.output))
        self.assertEqual(await self.page.evaluate("clicked"), [])
        self.assertEqual(dict(self.bot.skills_counter), {})

    async def test_missing_or_inconsistent_live_state_waits_without_spending(self):
        await self.page.evaluate("stateData.me.tokens = 14")
        with self.assertLogs("pvp_bot", level="WARNING"):
            self.assertFalse(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), [])
        await self.page.evaluate("stateData = null")
        with self.assertLogs("pvp_bot", level="WARNING"):
            self.assertFalse(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), [])

    async def test_missing_skill_definitions_wait_without_a_blind_click(self):
        await self.page.evaluate("stateData.me.skills.forEach(s => s.name = 123)")
        with self.assertLogs("pvp_bot", level="WARNING"):
            self.assertFalse(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), [])
        await self.page.evaluate("delete stateData.me.skills")
        with self.assertLogs("pvp_bot", level="WARNING"):
            self.assertFalse(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), [])

    async def test_changed_button_cost_and_failed_click_do_not_spend_or_count(self):
        original = self.bot._smart_selection_still_current

        async def change_cost_then_recheck():
            await self.page.locator('[data-skill-id="2"]').evaluate("b => b.dataset.cost = '5'")
            return await original()

        self.bot._smart_selection_still_current = change_cost_then_recheck
        with self.assertLogs("pvp_bot", level="INFO"):
            self.assertFalse(await self.bot.bot_play())
        self.assertEqual(await self.page.evaluate("clicked"), [])
        self.bot._smart_selection_still_current = original
        await self.page.locator('[data-skill-id="2"]').evaluate("b => b.dataset.cost = '3'")
        with patch.object(Locator, "click", new_callable=AsyncMock, side_effect=PlaywrightError("not ready")) as click:
            with self.assertLogs("pvp_bot", level="WARNING"):
                self.assertFalse(await self.bot.bot_play())
        click.assert_awaited_once()
        self.assertEqual(dict(self.bot.skills_counter), {})


class SmartCliTests(unittest.IsolatedAsyncioTestCase):
    async def test_autoplay_cannot_silently_bypass_smart_selection(self):
        for name in ("smart_sustain", "smart_combo", "smart_deadeye", "smart_volley"):
            with patch("sys.argv", ["pvp_bot.py", "--strategy", name, "--autoplay"]):
                with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    with self.assertRaises(SystemExit) as raised:
                        await main()
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("omit --autoplay", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
