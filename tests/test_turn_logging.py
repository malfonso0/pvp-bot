import unittest
from unittest.mock import AsyncMock

from pvp_bot import PVPAutomation


class TurnLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_headers_follow_display_changes_not_poll_count(self):
        bot = PVPAutomation()
        indicator = AsyncMock()
        indicator.text_content.side_effect = [
            "Allied turn 12 slot 1",
            " Allied   turn 12 slot 1 ",
            "Enemy turn 13 slot 1",
            "Allied turn 14 slot 1",
        ]
        bot.page = AsyncMock()
        bot.page.query_selector.return_value = indicator

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            for expected in [("allied", "1"), ("allied", "1"),
                             ("enemy", "1"), ("allied", "1")]:
                self.assertEqual(await bot.get_turn_side(), expected)

        self.assertEqual(len(logs.output), 3)
        for line, text in zip(logs.output, [
            "Allied turn 12 slot 1", "Enemy turn 13 slot 1", "Allied turn 14 slot 1",
        ]):
            self.assertIn(f"TURN | {text}", line)

    async def test_missing_empty_and_single_word_turn_do_not_crash(self):
        bot = PVPAutomation()
        indicator = AsyncMock()
        indicator.text_content.side_effect = ["", "Allied"]
        bot.page = AsyncMock()
        bot.page.query_selector.side_effect = [None, indicator, indicator]

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            self.assertEqual(await bot.get_turn_side(), (None, None))
            self.assertEqual(await bot.get_turn_side(), (None, None))
            self.assertEqual(await bot.get_turn_side(), ("allied", None))

        self.assertEqual(len(logs.output), 2)
        self.assertIn("TURN | UNKNOWN", logs.output[0])


if __name__ == "__main__":
    unittest.main()
