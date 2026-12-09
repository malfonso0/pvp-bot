import unittest
from unittest.mock import AsyncMock

from pvp_bot import PVPAutomation


class BrowserCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = PVPAutomation()
        self.page = self.bot.page = AsyncMock()
        self.browser = self.bot.browser = AsyncMock()
        self.playwright = self.bot.playwright = AsyncMock()

    async def test_closes_page_browser_and_driver_once(self):
        await self.bot.close_browser()
        await self.bot.close_browser()

        self.page.close.assert_awaited_once()
        self.browser.close.assert_awaited_once()
        self.playwright.stop.assert_awaited_once()
        self.assertIsNone(self.bot.page)
        self.assertIsNone(self.bot.browser)
        self.assertIsNone(self.bot.playwright)

    async def test_page_close_failure_still_closes_browser_and_driver(self):
        self.page.close.side_effect = RuntimeError("page close failed")

        with self.assertRaisesRegex(RuntimeError, "page close failed"):
            await self.bot.close_browser()

        self.browser.close.assert_awaited_once()
        self.playwright.stop.assert_awaited_once()

    async def test_browser_close_failure_still_stops_driver(self):
        self.browser.close.side_effect = RuntimeError("browser close failed")

        with self.assertRaisesRegex(RuntimeError, "browser close failed"):
            await self.bot.close_browser()

        self.playwright.stop.assert_awaited_once()

    async def test_driver_is_stopped_when_browser_launch_failed(self):
        self.bot.page = None
        self.bot.browser = None

        await self.bot.close_browser()

        self.playwright.stop.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
