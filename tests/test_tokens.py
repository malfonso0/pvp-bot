import unittest
from unittest.mock import AsyncMock

from pvp_bot import PVPAutomation


class TokenTests(unittest.IsolatedAsyncioTestCase):
    def make_bot(self, values, allow_party=False):
        bot = PVPAutomation(allow_party=allow_party)
        html = '<button class="js-matchmake" data-ladder="solo"></button>'
        for value in values:
            html += f'<div class="info-pill">Tokens: <span>{value}</span></div>'
        bot.get_page_html = AsyncMock(return_value=html)
        return bot

    async def test_solo_only_continues_with_or_without_party_enabled(self):
        for allow_party in (False, True):
            with self.subTest(allow_party=allow_party):
                bot = self.make_bot(["3/5"], allow_party)
                self.assertEqual(await bot.check_tokens(), [3, 0])
                self.assertEqual(await bot.get_page_state(), "pvp_page_find_match")
                self.assertEqual((bot.solo_tokens, bot.party_tokens), (3, 0))

    async def test_solo_only_without_tokens_waits(self):
        bot = self.make_bot(["0/5"], allow_party=True)
        self.assertEqual(await bot.get_page_state(), "pvp_page_wait_for_tokens")

    async def test_two_token_displays_preserve_party_behavior(self):
        for allow_party, state in (
            (False, "pvp_page_wait_for_tokens"),
            (True, "pvp_page_find_match"),
        ):
            with self.subTest(allow_party=allow_party):
                bot = self.make_bot(["0/5", "2/5"], allow_party)
                self.assertEqual(await bot.check_tokens(), [0, 2])
                self.assertEqual(await bot.get_page_state(), state)

    async def test_missing_or_extra_tokens_raise(self):
        for values in ([], ["1/5", "2/5", "3/5"]):
            with self.subTest(values=values):
                with self.assertRaisesRegex(Exception, "Token element not found|Expected one or two"):
                    await self.make_bot(values).check_tokens()

    async def test_invalid_values_are_not_treated_as_missing_party(self):
        for values in (["invalid", "2/5"], ["2/5", "invalid"]):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    await self.make_bot(values).check_tokens()

    async def test_missing_value_span_raises(self):
        bot = self.make_bot([])
        bot.get_page_html.return_value = '<div class="info-pill">Tokens:</div>'
        with self.assertRaisesRegex(ValueError, "Token value span"):
            await bot.check_tokens()


if __name__ == "__main__":
    unittest.main()
