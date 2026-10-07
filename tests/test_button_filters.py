import unittest

from pvp_bot import PVPAutomation


class ButtonFilterTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_balanced_strategy_uses_slash_when_it_is_the_only_button(self):
        bot = PVPAutomation(not_allowed_buttons={"PowerPlay", "Back Stab"})
        slash = {"skill_name": "Slash"}
        bot._last_used_skill_index = -1

        selected = await bot._strategy_balanced_skills([slash], available_tokens=0)

        self.assertIs(selected, slash)
        self.assertEqual(bot.skills_counter["Slash"], 1)


if __name__ == "__main__":
    unittest.main()
