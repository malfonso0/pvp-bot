import unittest
from unittest.mock import AsyncMock

from pvp_bot import PVPAutomation


class SkillRotationTests(unittest.IsolatedAsyncioTestCase):
    def make_skill(self, name, cost=0, enabled=True, visible=True, resource_cost=0):
        return {
            "skill_name": name,
            "cost": cost,
            "resource_cost": resource_cost,
            "button": AsyncMock(
                is_enabled=AsyncMock(return_value=enabled),
                is_visible=AsyncMock(return_value=visible),
            ),
        }

    async def test_does_not_skip_disabled_hidden_or_unaffordable_skills(self):
        bot = PVPAutomation()
        skills = [
            self.make_skill("Slash"),
            self.make_skill("Disabled", enabled=False),
            self.make_skill("Hidden", visible=False),
            self.make_skill("Expensive", cost=15),
            self.make_skill("Affordable", cost=3),
        ]

        selected = await bot.strategy_handler(skills, available_tokens=5)

        self.assertIs(selected, skills[0])
        self.assertEqual(bot._last_used_skill_index, -1)
        self.assertEqual(dict(bot.skills_counter), {})
        skills[4]["button"].is_enabled.assert_not_awaited()

    async def test_rotation_wraps_and_rechecks_enabled_state_each_turn(self):
        bot = PVPAutomation()
        slash = self.make_skill("Slash")
        first = self.make_skill("First", enabled=False)
        second = self.make_skill("Second")
        skills = [slash, first, second]

        self.assertIs(await bot.strategy_handler(skills, 40), slash)
        first["button"].is_enabled.return_value = True
        self.assertIs(await bot.strategy_handler(skills, 40), first)
        self.assertIs(await bot.strategy_handler(skills, 40), second)

    async def test_falls_back_to_slash_without_advancing_rotation(self):
        bot = PVPAutomation()
        skills = [
            self.make_skill("Slash"),
            self.make_skill("Disabled", enabled=False),
            self.make_skill("Expensive", cost=15),
        ]

        self.assertIs(await bot.strategy_handler(skills, 2), skills[0])
        self.assertEqual(bot._last_used_skill_index, -1)
        skills[1]["button"].is_enabled.assert_awaited_once()

    async def test_waits_for_tokens_then_uses_pending_skill(self):
        bot = PVPAutomation()
        slash = self.make_skill("Slash")
        first = self.make_skill("First", cost=8)
        second = self.make_skill("Second")
        skills = [slash, first, second]

        for tokens in (2, 5):
            self.assertIs(await bot.strategy_handler(skills, tokens), slash)
            self.assertEqual(bot._last_used_skill_index, -1)
        self.assertIs(await bot.strategy_handler(skills, 8), first)
        self.assertIs(await bot.strategy_handler(skills, 8), second)

    async def test_waits_for_resources_then_uses_pending_skill(self):
        bot = PVPAutomation()
        slash = self.make_skill("Slash")
        first = self.make_skill("First", resource_cost=10)
        skills = [slash, first, self.make_skill("Second")]

        for resource in (None, 0, 9):
            self.assertIs(await bot.strategy_handler(skills, 40, resource), slash)
            self.assertEqual(bot._last_used_skill_index, -1)
        self.assertIs(await bot.strategy_handler(skills, 40, 10), first)

    async def test_full_resource_skill_waits_until_button_is_enabled(self):
        bot = PVPAutomation()
        slash = self.make_skill("Slash")
        first = self.make_skill("Full resource", enabled=False)
        first["requires_full_resource"] = True
        skills = [slash, first, self.make_skill("Second")]

        self.assertIs(await bot.strategy_handler(skills, 40, 50), slash)
        first["button"].is_enabled.return_value = True
        self.assertIs(await bot.strategy_handler(skills, 40, None), slash)
        self.assertIs(await bot.strategy_handler(skills, 40, 100), first)

    async def test_equal_non_slash_usage_over_multiple_cycles(self):
        bot = PVPAutomation()
        skills = [self.make_skill("Slash"), self.make_skill("First", cost=8),
                  self.make_skill("Second", resource_cost=10)]
        for _ in range(3):
            self.assertIs(await bot.strategy_handler(skills, 0, 0), skills[0])
            self.assertIs(await bot.strategy_handler(skills, 8, 0), skills[1])
            self.assertIs(await bot.strategy_handler(skills, 8, 0), skills[0])
            self.assertIs(await bot.strategy_handler(skills, 8, 10), skills[2])
        self.assertEqual(bot.skills_counter["First"], 3)
        self.assertEqual(bot.skills_counter["Second"], 3)
        self.assertNotIn("Slash", bot.skills_counter)

    async def test_does_not_select_disabled_slash(self):
        bot = PVPAutomation()
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            selected = await bot.strategy_handler(
                [self.make_skill("Slash", enabled=False)], 0
            )
        self.assertIsNone(selected)
        self.assertEqual(dict(bot.skills_counter), {})
        self.assertIn("Skill 'Slash' is disabled", "\n".join(logs.output))
        self.assertNotIn("using Slash", "\n".join(logs.output))

    async def test_unavailable_fallback_retries_pending_skill_without_advancing(self):
        bot = PVPAutomation()
        slash = self.make_skill("Slash", enabled=False)
        pending = self.make_skill("Pending", enabled=False)
        later = self.make_skill("Later")
        skills = [slash, pending, later]

        self.assertIsNone(await bot.strategy_handler(skills, 40))
        self.assertEqual(bot._last_used_skill_index, -1)
        self.assertEqual(dict(bot.skills_counter), {})
        slash["button"].is_enabled.return_value = True
        self.assertIs(await bot.strategy_handler(skills, 40), slash)
        self.assertEqual(bot._last_used_skill_index, -1)
        pending["button"].is_enabled.return_value = True
        self.assertIs(await bot.strategy_handler(skills, 40), pending)
        later["button"].is_enabled.assert_not_awaited()

    async def test_slash_need_not_be_first(self):
        bot = PVPAutomation()
        skill = self.make_skill("Skill", enabled=False)
        slash = self.make_skill("Slash")

        self.assertIs(await bot.strategy_handler([skill, slash], 0), slash)

    async def test_without_slash_still_selects_a_usable_skill(self):
        bot = PVPAutomation()
        skill = self.make_skill("Skill")

        self.assertIs(await bot.strategy_handler([skill], 0), skill)


if __name__ == "__main__":
    unittest.main()
