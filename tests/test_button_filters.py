import unittest
from unittest.mock import AsyncMock

from pvp_bot import PVPAutomation


class ButtonFilterTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def make_button(text, skill_id, cost=0):
        attributes = {"data-skill-id": str(skill_id), "data-cost": str(cost)}
        return AsyncMock(
            inner_text=AsyncMock(return_value=text),
            get_attribute=AsyncMock(side_effect=attributes.get),
            is_enabled=AsyncMock(return_value=True),
            is_visible=AsyncMock(return_value=True),
        )

    def test_deny_list_excludes_only_matching_button(self):
        bot = PVPAutomation(not_allowed_buttons={"PowerPlay"})

        self.assertFalse(bot._button_allowed("PowerPlay"))
        self.assertTrue(bot._button_allowed("Back Stab"))

    def test_button_filtering_is_case_and_whitespace_insensitive(self):
        bot = PVPAutomation(not_allowed_buttons={" powerplay "})

        self.assertFalse(bot._button_allowed("  POWERPLAY  "))

    def test_deny_list_does_not_disable_slash_fallback(self):
        bot = PVPAutomation(not_allowed_buttons={"Slash"})

        self.assertTrue(bot._button_allowed("Slash"))

    def test_deny_list_takes_precedence_over_allow_list(self):
        bot = PVPAutomation(
            allowed_buttons={"PowerPlay", "Back Stab"},
            not_allowed_buttons={"PowerPlay"},
        )

        self.assertFalse(bot._button_allowed("PowerPlay"))
        self.assertTrue(bot._button_allowed("Back Stab"))

    async def test_deny_list_filters_skill_names_with_additional_button_text(self):
        bot = PVPAutomation(
            not_allowed_buttons={"Back Stab", "Power Slash", "Killer Instinct", "Sky Volley"}
        )
        buttons = [
            self.make_button("Slash\n0 tokens", 0),
            self.make_button("Power Slash\n9 tokens", 1, cost=9),
            self.make_button("Back Stab\n3 tokens", 2, cost=3),
            self.make_button("Killer Instinct\n5 tokens", 3, cost=5),
            self.make_button("Poison Bloom\n12 tokens", 4, cost=12),
            self.make_button("Black Sky Volley\n15 tokens", 5, cost=15),
        ]
        bot.get_available_skill_buttons = AsyncMock(return_value=buttons)

        await bot.get_buttons_info()

        self.assertEqual(
            [info["skill_name"] for info in bot.buttons_info],
            ["Slash", "Poison Bloom", "Black Sky Volley"],
        )
        selected = await bot.strategy_handler(bot.buttons_info, available_tokens=40)
        self.assertEqual(selected["skill_name"], "Poison Bloom")

    async def test_allow_and_deny_lists_use_parsed_skill_names(self):
        bot = PVPAutomation(
            allowed_buttons={" power slash ", "Back Stab"},
            not_allowed_buttons={" BACK STAB "},
        )
        bot.get_available_skill_buttons = AsyncMock(return_value=[
            self.make_button("Slash\n0 tokens", 0),
            self.make_button("  POWER   SLASH  \n9 tokens", 1, cost=9),
            self.make_button("Back Stab\n3 tokens", 2, cost=3),
            self.make_button("Poison Bloom\n12 tokens", 3, cost=12),
        ])

        await bot.get_buttons_info()

        self.assertEqual(
            [info["skill_name"] for info in bot.buttons_info],
            ["Slash", "POWER   SLASH"],
        )

    async def test_deny_list_preserves_slash_with_additional_button_text(self):
        bot = PVPAutomation(not_allowed_buttons={"Slash", "Power Slash"})
        slash = self.make_button("Slash\n0 tokens", 0)
        bot.get_available_skill_buttons = AsyncMock(return_value=[
            slash,
            self.make_button("Power Slash\n9 tokens", 1, cost=9),
        ])

        await bot.get_buttons_info()

        self.assertEqual(len(bot.buttons_info), 1)
        self.assertIs(bot.buttons_info[0]["button"], slash)
        selected = await bot.strategy_handler(bot.buttons_info, available_tokens=40)
        self.assertEqual(selected["skill_name"], "Slash")

    async def test_balanced_strategy_uses_slash_when_it_is_the_only_button(self):
        bot = PVPAutomation(not_allowed_buttons={"PowerPlay", "Back Stab"})
        slash = {"skill_name": "Slash", "cost": 0, "button": self.make_button("Slash", 0)}
        bot._last_used_skill_index = -1

        selected = await bot._strategy_balanced_skills([slash], available_tokens=0)

        self.assertIs(selected, slash)
        self.assertEqual(dict(bot.skills_counter), {})


if __name__ == "__main__":
    unittest.main()
