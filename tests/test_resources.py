import unittest
from unittest.mock import AsyncMock

from pvp_bot import PVPAutomation


class ResourceTests(unittest.IsolatedAsyncioTestCase):
    def make_bot(self, text):
        bot = PVPAutomation()
        tokens = AsyncMock(text_content=AsyncMock(return_value="14"))
        resource = None if text is None else AsyncMock(
            text_content=AsyncMock(return_value=text)
        )
        elements = {"#myTokens": tokens, "#advancedResourceValue": resource}
        bot.page = AsyncMock(query_selector=AsyncMock(side_effect=elements.get))
        return bot

    async def test_reads_current_value_not_current_and_max_concatenated(self):
        for text, expected in (
            ("8", 8),
            ("0", 0),
            ("8/100", 8),
            ("Mana: 8 / 100", 8),
            ("Resource: 42", 42),
        ):
            with self.subTest(text=text):
                self.assertEqual(await self.make_bot(text).get_resources(), (14, expected))

    async def test_missing_resource_is_unknown_not_zero_and_logs_selector(self):
        with self.assertLogs("pvp_bot", level="WARNING") as logs:
            result = await self.make_bot(None).get_resources()

        self.assertEqual(result, (14, None))
        self.assertIn("#advancedResourceValue not found", "\n".join(logs.output))

    async def test_unreadable_resource_is_unknown_and_logs_actual_text(self):
        for text in ("", "Mana: --"):
            with self.subTest(text=text):
                with self.assertLogs("pvp_bot", level="WARNING") as logs:
                    result = await self.make_bot(text).get_resources()
                self.assertEqual(result, (14, None))
                self.assertIn(repr(text), "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
