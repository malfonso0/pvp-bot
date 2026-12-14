import asyncio
import logging
import os

from playwright.async_api import Browser, Page, Playwright, async_playwright


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class BotAutomation:
    """Shared browser lifecycle, sign-in, and page operations for battle bots."""

    def __init__(self, headless: bool = False):
        self.headless = headless
        self.browser: Browser | None = None
        self.page: Page | None = None
        self.playwright: Playwright | None = None
        self.dashboard_url = "https://demonicscans.org/game_dash.php"
        self.last_response_status: int | None = None

    async def init_browser(self):
        """Initialize Playwright browser"""
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=self.headless)
        # Follow the window size instead of Playwright's fixed 1280x720 viewport.
        self.page = await self.browser.new_page(no_viewport=True)

        async def on_response(response):
            if response.status >= 400:
                logger.warning(f"HTTP {response.status}: {response.url}")
                self.last_response_status = response.status

        self.page.on("response", on_response)
        logger.info("Browser initialized")

    async def close_browser(self):
        """Close browser"""
        try:
            if self.page:
                await self.page.close()
                self.page = None
        finally:
            try:
                if self.browser:
                    await self.browser.close()
                    self.browser = None
                    logger.info("Browser closed")
            finally:
                if self.playwright:
                    await self.playwright.stop()
                    self.playwright = None

    async def login(self, destination_url: str):
        """Navigate to dashboard first, then the requested battle mode."""
        if self.page is None:
            logger.error("Page not initialized, cannot login")
            return
        logger.info("Navigating to game dashboard...")
        await self.page.goto(self.dashboard_url)
        await self.page.wait_for_load_state("networkidle")
        await asyncio.sleep(2)
        logger.info("Dashboard loaded, checking if login required...")

        username = os.getenv("GAME_USERNAME")
        password = os.getenv("GAME_PASSWORD")

        if username and password:
            try:
                await self.page.fill('input[name="email"]', username, timeout=5000)
                await self.page.fill('input[name="password"]', password, timeout=5000)
                await self.page.click('input[name="submit"]')
                await self.page.wait_for_load_state("networkidle")
                logger.info("Login completed")
            except Exception as e:
                logger.info(f"Could not find login form (might already be logged in): {e}")
        else:
            logger.info("No credentials in ENV, assuming already logged in or session active")
        await asyncio.sleep(2)
        logger.info("Navigating to battle page: %s", destination_url)
        await self.page.goto(destination_url)
        await self.page.wait_for_load_state("networkidle")
        await asyncio.sleep(1)
        logger.info("Navigated to battle page")

    async def get_page_html(self):
        """Get current page HTML"""
        if not self.page:
            logger.warning("Page not initialized, cannot reload")
            return
        return await self.page.content()

    async def reload_page(self, _wait=2):
        if not self.page:
            logger.warning("Page not initialized, cannot reload")
            return
        await self.page.reload()
        await self.page.wait_for_load_state("domcontentloaded", timeout=5000)
        await asyncio.sleep(_wait)

    async def safe_click(self, selector, max_attempts=3, verbose=False):
        """Click with reload-and-retry recovery; not for consuming PvE actions."""
        if self.page is None:
            logger.error("Page not initialized, cannot click")
            return False
        for attempt in range(max_attempts):
            try:
                self.last_response_status = None
                await self.page.click(selector, timeout=5000)
                await self.page.wait_for_load_state("domcontentloaded", timeout=10000)
                if verbose:
                    logger.info(f"Click successful: {selector}")
                return True

            except Exception as e:
                logger.warning(f"Click failed: {e}")
                if self.last_response_status and self.last_response_status >= 500:
                    logger.warning(f"Got HTTP {self.last_response_status}, reloading...")
                    try:
                        await self.reload_page(_wait=2)
                    except Exception as reload_error:
                        logger.warning(f"Reload failed: {reload_error}")
                else:
                    logger.warning(f"Click failed for {selector}, attempt {attempt + 1}/{max_attempts}")
                    logging.info("self.last_response_status: %s", self.last_response_status)
                    try:
                        await self.reload_page(_wait=2)
                    except Exception as reload_error:
                        logger.warning(f"Reload failed: {reload_error}")

                if attempt < max_attempts - 1:
                    await asyncio.sleep(2)
                    continue

        logger.error(f"Failed to click {selector} after {max_attempts} attempts")
        return False
