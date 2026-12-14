import unittest
from unittest.mock import AsyncMock, Mock, patch

from bot import BotAutomation


class BrowserCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = BotAutomation()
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


class BrowserOperationTests(unittest.IsolatedAsyncioTestCase):
    async def test_initializes_browser_and_tracks_http_errors(self):
        bot = BotAutomation(headless=True)
        page = AsyncMock()
        page.on = Mock()
        browser = AsyncMock()
        browser.new_page.return_value = page
        playwright = AsyncMock()
        playwright.chromium.launch.return_value = browser
        with patch("bot.async_playwright") as factory:
            factory.return_value.start = AsyncMock(return_value=playwright)
            await bot.init_browser()
        self.addAsyncCleanup(bot.close_browser)

        playwright.chromium.launch.assert_awaited_once_with(headless=True)
        browser.new_page.assert_awaited_once_with(no_viewport=True)
        event, on_response = page.on.call_args.args
        self.assertEqual(event, "response")
        await on_response(Mock(status=200, url="https://example.test/ok"))
        self.assertIsNone(bot.last_response_status)
        with self.assertLogs("bot", level="WARNING"):
            await on_response(Mock(status=503, url="https://example.test/error"))
        self.assertEqual(bot.last_response_status, 503)

    async def test_reads_html_and_reloads_with_requested_wait(self):
        bot = BotAutomation()
        bot.page = AsyncMock()
        bot.page.content.return_value = "<html>battle</html>"

        self.assertEqual(await bot.get_page_html(), "<html>battle</html>")
        with patch("bot.asyncio.sleep", new_callable=AsyncMock) as sleep:
            await bot.reload_page(_wait=3)

        bot.page.reload.assert_awaited_once()
        bot.page.wait_for_load_state.assert_awaited_once_with("domcontentloaded", timeout=5000)
        sleep.assert_awaited_once_with(3)

    async def test_click_recovers_from_server_error_and_clears_status(self):
        bot = BotAutomation()
        bot.page = AsyncMock()

        async def click(*args, **kwargs):
            if bot.page.click.await_count == 1:
                bot.last_response_status = 503
                raise RuntimeError("server error")

        bot.page.click.side_effect = click
        with patch("bot.asyncio.sleep", new_callable=AsyncMock):
            with self.assertLogs("bot", level="WARNING"):
                self.assertTrue(await bot.safe_click("#attack"))

        self.assertEqual(bot.page.click.await_count, 2)
        bot.page.reload.assert_awaited_once()
        self.assertIsNone(bot.last_response_status)

    async def test_click_stops_after_maximum_attempts(self):
        bot = BotAutomation()
        bot.page = AsyncMock()
        bot.page.click.side_effect = RuntimeError("click failed")

        with patch("bot.asyncio.sleep", new_callable=AsyncMock):
            with self.assertLogs("bot", level="ERROR"):
                self.assertFalse(await bot.safe_click("#attack", max_attempts=2))

        self.assertEqual(bot.page.click.await_count, 2)


if __name__ == "__main__":
    unittest.main()
