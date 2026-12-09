import asyncio
import argparse
from collections import defaultdict
import sys
import os
import logging
import random
import re
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright, expect, Locator, Playwright, TimeoutError as PlaywrightTimeoutError
from typing import ClassVar
from enum import StrEnum
# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

class ColorEnum(StrEnum):
    RESET   = "\033[0m"

    BLUE    = "\033[94m"
    GREEN   = "\033[92m"
    GOLD    = "\033[38;5;220m"
    RED     = "\033[91m"

    CYAN    = "\033[96m"
    MAGENTA = "\033[95m"
    YELLOW  = "\033[93m"
    ORANGE  = "\033[38;5;208m"
    PING    = "\033[38;5;201m"
    PURPLE  = "\033[38;5;135m"
    SALMON  = "\033[38;5;209m"


class PVPAutomation:


    STRATEGY_HANDLERS:ClassVar[dict[str, str]] = {
        "balanced_skills": "_strategy_balanced_skills",
        "custom": "_strategy_custom",
    }

    def __init__(self, headless=False, allow_party=False, autoplay=False, strategy="balanced_skills", allowed_buttons=None, not_allowed_buttons=None):
        self.headless = headless
        self.autoplay = autoplay
        self.strategy = strategy
        self.allow_party = allow_party
        self.allowed_buttons = set(allowed_buttons or [])
        self.not_allowed_buttons = set(not_allowed_buttons or [])
        self.normalized_allowed_buttons = {
            self._normalize_button_name(button) for button in self.allowed_buttons
        }
        self.normalized_not_allowed_buttons = {
            self._normalize_button_name(button) for button in self.not_allowed_buttons
        }
        self.browser = None
        self.page = None
        self.playwright: Playwright | None = None
        self.dashboard_url = "https://demonicscans.org/game_dash.php"
        self.pvp_url = "https://demonicscans.org/pvp.php"
        self.last_response_status = None
        self.next_state_dict = {
            'pvp_page_wait_for_tokens': 'pvp_page_find_match',
            'pvp_page_find_match': 'match_page_autoplay',
            'match_page_autoplay': 'match_in_progress',
            'match_fast_enemy': 'match_in_progress',
            'match_in_progress': 'match_finished',  # or match_finished based on result
            'match_finished': 'pvp_page'
        }

        self.state_dict = {
            'pvp_page_wait_for_tokens':self.wait_for_tokens,
            'pvp_page_find_match':self.find_and_click_match,
            'match_page_autoplay':self.click_autoplay,
            'match_fast_enemy':self.click_fastenemy,
            'match_in_progress':self.match_in_progress,
            'match_finished':self.back_to_pvp
        }

        handler_name = self.STRATEGY_HANDLERS.get(self.strategy, self.STRATEGY_HANDLERS["balanced_skills"])
        self.strategy_handler = getattr(self, handler_name)
        self.available_buttons=[]
        self.buttons_info=None
        self.win_loss_counter=defaultdict(int)
        self.skills_counter = defaultdict(int)

        self.solo_tokens = 0
        self.party_tokens = 0
        self.match_type=None # or "party"
        self._last_turn_header = None

    async def init_browser(self):
        """Initialize Playwright browser"""
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=self.headless)
        # no_viewport lets the page follow the window size instead of Playwright's fixed 1280x720
        self.page = await self.browser.new_page(no_viewport=True)

        # Track response status codes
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

    async def login(self, destination_url: str | None = None):
        """Navigate to dashboard first, then the requested battle mode."""
        if self.page is None:
            logger.error("Page not initialized, cannot login")
            return
        logger.info("Navigating to game dashboard...")
        await self.page.goto(self.dashboard_url)
        await self.page.wait_for_load_state("networkidle")
        await asyncio.sleep(2)
        logger.info("Dashboard loaded, checking if login required...")

        # If you need to log in, credentials should come from ENV
        username = os.getenv("GAME_USERNAME")
        password = os.getenv("GAME_PASSWORD")

        if username and password:
            try:
                # Try to find and fill login form (adjust selectors as needed)
                await self.page.fill('input[name="email"]', username, timeout=5000)
                await self.page.fill('input[name="password"]', password, timeout=5000)
                await self.page.click('input[name="submit"]')
                await self.page.wait_for_load_state("networkidle")
                logger.info("Login completed")
            except Exception as e:
                logger.info(f"Could not find login form (might already be logged in): {e}")
        else:
            logger.info("No credentials in ENV, assuming already logged in or session active")
        await asyncio.sleep(2)  # Wait a bit for any redirects or page loads
        # Default to PvP so existing callers keep their navigation flow.
        destination_url = destination_url or self.pvp_url
        logger.info("Navigating to battle page: %s", destination_url)
        await self.page.goto(destination_url)
        await self.page.wait_for_load_state("networkidle")
        await asyncio.sleep(1)  # Wait a bit for any redirects or page loads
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
        await asyncio.sleep(_wait) # Wait for status to change after reload

    async def get_page_state(self):
        """Determine current page state by checking what elements are available"""
        try:
            html = await self.get_page_html()
            if not html:
                logger.warning("Could not get page HTML, returning 'error_state'")
                return 'error_state'
            soup = BeautifulSoup(html, 'html.parser')

            has_find_match = soup.select_one('button.js-matchmake[data-ladder="solo"]')
            has_continue_match = soup.find('a', string="Continue Solo Match")
            if has_find_match or has_continue_match:
            # On pvp page, check tokens and find match button

                try:
                    solo_tokens, party_tokens = await self.check_tokens()
                except Exception as e:
                    logger.warning(f"Could not check tokens: {e}")
                    return 'pvp_page_wait_for_tokens'

                #Only update here because we know we are on pvp page, if we are on match page, we will not update tokens
                self.solo_tokens = solo_tokens
                self.party_tokens = party_tokens
                # check tokens
                if solo_tokens <= 0 and (party_tokens <= 0 or not self.allow_party):
                    return 'pvp_page_wait_for_tokens'
                else:
                    logging.info("Tokens available, ready to find match. Solo %d | Party %d", solo_tokens, party_tokens)
                    return 'pvp_page_find_match'

            # If not above case, then im on match page, check for autoplay button or back button

            autoplay_btn = soup.select_one('#autoPlayBtn')
            quick_enemy_btn = soup.select_one('#fastEnemyBtn')
            status_badge = soup.select_one('#matchStatusBadge')

            ### PARTY... only autoplay for now
            if self.allow_party and self.match_type=="party":
                if autoplay_btn and not autoplay_btn.text.lower().endswith("on"):
                    return 'match_page_autoplay'
                else:
                    logging.info("Autoplay is already ON for party match, skipping click")

            else:
                # here depends if we are in autoplay mode or bot mode, if bot mode, we will not click autoplay, but if autoplay is off, we will click it
                if not self.autoplay and quick_enemy_btn and not quick_enemy_btn.text.lower().endswith("on"):
                    return 'match_fast_enemy'

                # match page always autoplay button, if already on autoplay, skip it
                if self.autoplay and autoplay_btn and not autoplay_btn.text.lower().endswith("on"):
                    # May need to check autoplay text
                    return 'match_page_autoplay'
            #TODO: probably good to go back to in_progress_loop instead of comming here on every decision

            if status_badge:
                logging.debug(f"Match status badge text: {status_badge.text.strip()}")
                status = status_badge.text.strip().lower()

                if 'in progress' in status:
                    return 'match_in_progress'

                if 'victory' in status:
                    return 'match_finished'

            return 'unknown_state'

        except Exception as e:
            logger.error(f"Error determining page state: {e}")
            return 'error_state'

    async def safe_click(self, selector, max_attempts=3, verbose=False):
        """Click and reload on 5XX errors"""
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

    async def wait_for_tokens(self):
        """Check if tokens > 0, wait 5 minutes if not"""
        await asyncio.sleep(1*60)  # Wait a bit before checking
        logging.info("Waiting for tokens to be available...")
        await self.reload_page(_wait=2)

    async def check_tokens(self):
        """Read Solo and Party tokens; Party may be absent at season start."""
        html = await self.get_page_html()
        soup = BeautifulSoup(html, 'html.parser')

        # Find the info-pill that contains "Tokens:" and get its span
        info_pills = soup.find_all('div', class_='info-pill')
        token_list = []

        for pill in info_pills:
            if 'Tokens:' in pill.text:
                token_element = pill.find('span')
                if token_element is None:
                    raise ValueError("Token value span not found on page")
                try:
                    token_text = token_element.text.strip().split("/")[0].strip()  # Get the part before the slash
                    tokens = int(token_text)
                    token_list.append(tokens)
                except ValueError:
                    logger.error(f"Could not parse token value: {token_element.text}")
                    raise


        if not token_list:
            raise Exception("Token element not found on page")
        if len(token_list) == 1:
            logger.info("Party tokens not available, skipping Party matchmaking")
            token_list.append(0)
        elif len(token_list) != 2:
            raise Exception(f"Expected one or two token elements, found {len(token_list)}")
        return token_list

    async def find_and_click_match(self):
        """Click on 'Find Solo Match' button"""
        #find in self.page
        has_continue_solo_match = await self.page.query_selector('a:has-text("Continue Solo Match")')
        has_continue_party_match = await self.page.query_selector('a:has-text("Continue Party Match")')
        result=False
        if has_continue_solo_match and await has_continue_solo_match.is_visible():
            logger.info("Continue Solo Match button found, clicking it...")
            result = await self.safe_click('a:has-text("Continue Solo Match")', max_attempts=3)
            self.match_type="solo"
        # Need to add here a allow party martches
        elif has_continue_party_match and self.allow_party and await has_continue_party_match.is_visible():
            logger.info("Continue Party Match button found, clicking it...")
            result = await self.safe_click('a:has-text("Continue Party Match")', max_attempts=3)
            self.match_type="party"


        elif self.solo_tokens > 0:
            result = await self.safe_click('button.js-matchmake[data-ladder="solo"]', max_attempts=3)
            self.match_type="solo"
        elif self.party_tokens > 0 and self.allow_party:
            result = await self.safe_click('button.js-matchmake[data-ladder="party"]', max_attempts=3)
            self.match_type="party"

        if not result:
            logging.warning("No match buttons available to click, waiting for tokens...")
            return result

        try:
            await self.page.wait_for_load_state("networkidle")
            await asyncio.sleep(2)  # Give page time to load match
            return True
        except Exception as e:
            logger.error(f"Wait after match click failed: {e}")
            return False

    async def click_autoplay(self):
        """Click autoplay button on match page"""
        return await self.safe_click('#autoPlayBtn', max_attempts=3)

    async def click_fastenemy(self):
        """Click autoplay button on match page"""

        return await self.safe_click('#fastEnemyBtn', max_attempts=3)

    async def get_buttons_info(self):
        self.available_buttons = await self.get_available_skill_buttons()
        buttons_info = []
        for btn in self.available_buttons:
            button_info = await self._get_skill_button_info(btn)
            if self._button_allowed(button_info["skill_name"]):
                buttons_info.append(button_info)
        self.buttons_info = buttons_info  # Store for later use in bot_play

    async def back_to_pvp(self):
        """Click back button to return to PVP page"""

        has_continue_btn = await self.page.query_selector('#continueRewardsBtn')
        has_back_btn = await self.page.query_selector('a.back-btn')
        # need to check the visibility of the continue button, if visible, click it first
        if has_continue_btn and await has_continue_btn.is_visible():
            logger.info(f"{ColorEnum.GOLD}{'='*20} MATCH WON {'='*20}{ColorEnum.RESET}")
            self.win_loss_counter['wins'] += 1
            await self.safe_click('#continueRewardsBtn', max_attempts=3)
        else:
            logger.info(f"{ColorEnum.RED}{'='*20} MATCH LOST {'='*20}{ColorEnum.RESET}")
            self.win_loss_counter['loss'] += 1
        if has_back_btn and await has_back_btn.is_visible():
            return await self.safe_click('a.back-btn', max_attempts=3)
        else:
            logger.warning("Back button not found, reloading PVP page...")
            await self.page.goto(self.pvp_url)
            await self.page.wait_for_load_state("networkidle")
            await asyncio.sleep(2)  # Wait a bit for any redirects or page loads
            return True

    async def match_in_progress(self, max_wait_seconds=600):
        """Wait for match to finish by monitoring matchStatusBadge"""
        if self.autoplay or self.match_type == "party":
            logger.info("Waiting for match to finish...")
            return await asyncio.sleep(random.randint(5,10))

        return await self.bot_play()

    async def run_loop(self, max_iterations=None):
        """Main automation loop"""
        iteration = 0
        colors = [member.value for member in ColorEnum if member]
        colors = colors[5:]  # Skip the first 5 colors (RESET, BLUE, GREEN, GOLD, RED)
        try:
            await self.init_browser()
            await self.login()

            while max_iterations is None or iteration < max_iterations:
                iteration += 1
                logger.info(f"{ColorEnum.BLUE}{'='*50}{ColorEnum.RESET}")
                logger.info(f"{ColorEnum.BLUE}Starting iteration {iteration}{ColorEnum.RESET}")
                logger.info(f"{ColorEnum.BLUE}{'='*50}{ColorEnum.RESET}")

                # Determine current state
                last_state=None
                self.match_type=None
                self._last_turn_header = None
                while True:
                    state = await self.get_page_state()
                    if state!= last_state:
                        last_state=state
                        logger.info(f"Current state: {state} | PVP type: {self.match_type}")
                    action = self.state_dict.get(state, None)
                    if action is None:
                        logger.warning(f"No action defined for state: {state}, reloading page...")
                        await self.reload_page(_wait=5)
                        continue
                    _ = await action()
                    await self.page.wait_for_load_state("domcontentloaded")
                    await asyncio.sleep(1)  # Wait a bit for any redirects or page loads

                    next_state = self.next_state_dict.get(state, None)
                    if next_state is None:
                        logger.warning(f"No next state defined for state: {state}, breaking loop...")
                        break
                    if next_state == 'pvp_page':
                        break

                logger.info(f"{ColorEnum.GREEN}{'='*50}{ColorEnum.RESET}")
                logger.info(f"{ColorEnum.GREEN}Iteration {iteration} completed{ColorEnum.RESET} - {ColorEnum.GOLD}Wins: {self.win_loss_counter['wins']} - {ColorEnum.RED} Losses: {self.win_loss_counter['loss']}{ColorEnum.RESET}")

                # set each skill with its own color for better visibility
                skill_colors = {skill: colors[i % len(colors)] for i, skill in enumerate(self.skills_counter.keys())}
                msg = f"{ColorEnum.GREEN}Skills usage: {ColorEnum.RESET}" + ", ".join(f"{skill_colors[skill]}{skill}{ColorEnum.RESET}: {count}" for skill, count in self.skills_counter.items())
                logger.info(msg)
                logger.info(f"{ColorEnum.GREEN}{'='*50}{ColorEnum.RESET}")

        except Exception as e:
            logger.error(f"Fatal error: {e}", exc_info=True)

        finally:
            await self.close_browser()

    @staticmethod
    def _normalize_button_name(value):
        return " ".join((value or "").strip().lower().split())

    def _button_allowed(self, button_name):
        normalized_name = self._normalize_button_name(button_name)
        if normalized_name == "slash":
            return True
        if normalized_name in self.normalized_not_allowed_buttons:
            return False
        if not self.normalized_allowed_buttons:
            return True
        return normalized_name in self.normalized_allowed_buttons

    async def _get_skill_button_info(self, btn):
        text = (await btn.inner_text() or "").strip()
        skill_name = text.splitlines()[0].strip() if text else ""

        skill_id_attribute = 'data-skill-id'
        skill_id_raw = await btn.get_attribute(skill_id_attribute)
        if skill_id_raw is None:
            skill_id_attribute = 'data-skill'
            skill_id_raw = await btn.get_attribute(skill_id_attribute)

        skill_id = None
        if skill_id_raw is not None:
            try:
                skill_id = int(skill_id_raw)
            except ValueError:
                skill_id = skill_id_raw

        cost_raw = await btn.get_attribute('data-cost')
        resource_cost_raw = await btn.get_attribute('data-resource-cost')
        requires_full_resource_raw = await btn.get_attribute('data-requires-full-resource')

        cost = int(cost_raw) if cost_raw and cost_raw.isdigit() else 0
        resource_cost = int(resource_cost_raw) if resource_cost_raw and resource_cost_raw.isdigit() else 0
        requires_full_resource = requires_full_resource_raw == "1"

        return {
            "button": btn,
            "skill_name": skill_name,
            "skill_id": skill_id,
            "skill_id_attribute": skill_id_attribute,
            "cost": cost,
            "resource_cost": resource_cost,
            "requires_full_resource": requires_full_resource,
        }


    async def _strategy_balanced_skills(self, buttons_info, available_tokens, resource=0):
        if not hasattr(self, "_last_used_skill_index"):
            self._last_used_skill_index = -1

        if not buttons_info:
            return None

        btns = [
            info for info in buttons_info
            if self._normalize_button_name(info["skill_name"]) != "slash"
        ]
        candidates = []
        if btns:
            index = (self._last_used_skill_index + 1) % len(btns)
            candidates.append((index, btns[index]))
        candidates.extend(
            (None, info) for info in buttons_info
            if self._normalize_button_name(info["skill_name"]) == "slash"
        )

        for index, info in candidates:
            if info["cost"] > available_tokens:
                logger.info("Not enough tokens for '%s' (cost %s); keeping skill pending",
                            info["skill_name"], info["cost"])
                continue
            resource_cost = info.get("resource_cost", 0)
            needs_resource = resource_cost > 0 or info.get("requires_full_resource", False)
            if needs_resource and (resource is None or resource < resource_cost):
                logger.info("Not enough resources or resource count unavailable for '%s' (cost %s); keeping skill pending",
                            info["skill_name"], resource_cost)
                continue
            if not await info["button"].is_visible():
                logger.info("Skill '%s' is hidden; waiting for availability", info["skill_name"])
                continue
            if not await info["button"].is_enabled():
                logger.info("Skill '%s' is disabled; waiting for availability", info["skill_name"])
                continue
            if index is not None:
                self._last_used_skill_index = index
                self.skills_counter[info["skill_name"]] += 1
            return info

        logger.info("Pending skill and Slash fallback unavailable with %s tokens; waiting for page update",
                    available_tokens)
        return None

    async def _strategy_custom(self, buttons_info, available_tokens, resource=0):
        # Placeholder behavior until custom strategy rules are implemented.
        logger.info("Strategy 'custom' is a placeholder and currently redirects to 'balanced_skills'")
        return await self._strategy_balanced_skills(buttons_info, available_tokens, resource)

    async def get_resources(self):
        """Get tokens and the current resource count, or None if unreadable."""
        tokens_element = await self.page.query_selector('#myTokens')
        resource_element = await self.page.query_selector('#advancedResourceValue')

        available_tokens = 0
        if tokens_element:
            try:
                available_tokens = int((await tokens_element.text_content() or "0").strip())
            except ValueError:
                logger.warning("Could not parse token count from #myTokens")

        resource = None
        if resource_element is None:
            logger.warning("#advancedResourceValue not found; resource count is unavailable (not zero)")
        else:
            resource_text = (await resource_element.text_content() or "").strip()
            current_value = re.search(r"[0-9]+", resource_text.split("/", 1)[0])
            if current_value:
                resource = int(current_value.group())
            else:
                logger.warning("Could not parse resource count from #advancedResourceValue text %r; resource count is unavailable",
                               resource_text)

        return available_tokens, resource

    async def get_turn_side(self):
        """Get current turn side (player or enemy)"""
        turn_side_element = await self.page.query_selector('#turnMeta')
        side,slot= None, None
        turn_text = ""
        if turn_side_element:
            turn_text = " ".join((await turn_side_element.text_content() or "").split())
            parts = turn_text.lower().split()
            if parts:
                side = parts[0]
                slot = parts[-1] if len(parts) > 1 else None
        header = turn_text or "UNKNOWN (#turnMeta missing or empty)"
        if header.lower() != self._last_turn_header:
            logger.info("==================== TURN | %s ====================", header)
            self._last_turn_header = header.lower()
        return side, slot

    async def get_available_skill_buttons(self) -> list[Locator]:
        """Get all available skill buttons on the match page"""
        if self.page is None:
            raise RuntimeError("Page not initialized, cannot read skill buttons")
        selectors = await self.page.locator('button.skillCard').evaluate_all("""
            buttons => buttons.map(button => {
                const attribute = button.hasAttribute('data-skill-id')
                    ? 'data-skill-id' : 'data-skill';
                const id = button.getAttribute(attribute);
                return id === null ? null
                    : `button.skillCard[${attribute}=${JSON.stringify(id)}]`;
            })
        """)
        skill_buttons = []
        for selector in selectors:
            if selector is None:
                logger.warning("Skill button has no data-skill-id or data-skill; cannot track it across DOM updates")
                continue
            skill_buttons.append(self.page.locator(selector))
        return skill_buttons

    async def bot_play(self, verbose=False):
        """This will run live match! pressing the attack button when ready, and waiting for the match to finish"""

        turn, slot = await self.get_turn_side()
        if self._normalize_button_name(turn) != "allied":
            logger.info("Waiting for allied turn (turn=%s, slot=%s); not opening skills", turn, slot)
            await asyncio.sleep(0.5)
            return False
        skills_modal = await self.page.query_selector('#skillsModal')
        if skills_modal is not None and await skills_modal.is_visible():
            logger.info("Skills modal is already visible; selecting a skill without clicking Attack")
        else:
            attack_btn = await self.page.query_selector('#attackBtn')

            if attack_btn is None:
                logger.warning("Attack button not found (turn=%s, slot=%s); waiting for page update...", turn, slot)
                await asyncio.sleep(0.5)
                return False

            if not await attack_btn.is_visible():
                logger.info("Attack button is hidden (turn=%s, slot=%s); waiting for page update...", turn, slot)
                await asyncio.sleep(0.5)
                return False

            if not await attack_btn.is_enabled():
                logger.info("Attack button is disabled (turn=%s, slot=%s); waiting for page update...", turn, slot)
                await asyncio.sleep(0.5)
                return False

            logger.info("Attack button is visible and enabled (turn=%s, slot=%s), clicking it...", turn, slot)
            if not await self.safe_click('#attackBtn', max_attempts=3):
                logger.error("Failed to click attack button; skipping skill selection")
                return False
            await self.page.wait_for_load_state("domcontentloaded")

        slash_button = self.page.locator("#skillsModal button.skillCard").filter(
            has_text=re.compile(r"^\s*Slash\s*(?:\n|$)", re.IGNORECASE)
        ).first
        try:
            await expect(slash_button).to_be_visible(timeout=3000)
            await expect(slash_button).to_be_enabled(timeout=3000)
        except AssertionError:
            turn, slot = await self.get_turn_side()
            logger.warning("Skills selector did not become ready: Slash is not visible/enabled "
                           "(turn=%s, slot=%s); retrying next iteration", turn, slot)
            return False

        turn, slot = await self.get_turn_side()
        if self._normalize_button_name(turn) != "allied":
            logger.info("Turn changed after attack (turn=%s, slot=%s); not selecting a skill", turn, slot)
            await asyncio.sleep(0.5)
            return False

        try:
            await self.get_buttons_info()
            available_tokens, available_resources = await self.get_resources()

            resource_display = available_resources if available_resources is not None else "unavailable"
            logging.info(f"{ColorEnum.GREEN}Available tokens: {available_tokens}, Available resources: {resource_display}{ColorEnum.RESET}")
            selected_button = await self.strategy_handler(self.buttons_info, available_tokens, available_resources)
        except PlaywrightTimeoutError as e:
            logger.warning("Skills selector changed or became unavailable during selection; "
                           "keeping rotation pending and retrying next iteration: %s", e)
            self.available_buttons = []
            self.buttons_info = None
            return False

        turn, slot = await self.get_turn_side()
        if self._normalize_button_name(turn) != "allied":
            logger.info("Turn changed during skill selection (turn=%s, slot=%s); not clicking a skill", turn, slot)
            await asyncio.sleep(0.5)
            return False

        if selected_button is None:
            if not self.buttons_info:
                logger.warning("No allowed skill buttons found in skills modal; check page and button filters")
            else:
                logger.info("No usable skill selected; keeping rotation pending and retrying next iteration")
            await asyncio.sleep(0.5)
            return False

        # use button data-skill-id or data-skill attribute to click the button
        skill_id_attribute = selected_button.get("skill_id_attribute", "data-skill-id")
        if not await self.safe_click(f"button[{skill_id_attribute}='{selected_button['skill_id']}']", max_attempts=3):
            logger.error("Failed to click skill '%s'", selected_button['skill_name'])
            return False
        logger.info(f"Used skill '{selected_button['skill_name']}'")# with cost {selected_button['cost']} and resource cost {selected_button['resource_cost']}
        await self.page.wait_for_load_state("domcontentloaded")
        await asyncio.sleep(0.5)  # Wait a bit for any redirects or page loads
        return True

async def main():
    """Main entry point"""
    # Get credentials from ENV (for future login if needed)
    # username = os.getenv("GAME_USERNAME")
    # password = os.getenv("GAME_PASSWORD")
    parser = argparse.ArgumentParser(description="Run the PVP automation bot")
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run browser in headless mode"
    )
    parser.add_argument("--allow-party", action="store_true",
                        help="Allow party matches if tokens are available"
    )
    parser.add_argument(
        "--autoplay",
        action="store_true",
        help="Use autoplay while match is in progress. By default, bot-play is used"
    )
    parser.add_argument(
        "--strategy",
        default="balanced_skills",
        choices=sorted(PVPAutomation.STRATEGY_HANDLERS.keys()),
        help="Button selection strategy for bot-play mode (default). balanced_skills tries to use all skills over time (helpful for achievements). custom is a placeholder that currently redirects to balanced_skills"
    )
    parser.add_argument(
        "--allowed-buttons",
        nargs="*",
        default=[],
        help="Allowed skill buttons (space or comma separated). Slash is always allowed"
    )
    parser.add_argument(
        "--not-allowed-buttons",
        nargs="*",
        default=[],
        help="Skill buttons to exclude (space or comma separated). Slash is always allowed"
    )
    args = parser.parse_args(sys.argv[1:])

    allowed_buttons = set()
    for value in args.allowed_buttons:
        allowed_buttons.update(part.strip() for part in value.split(',') if part.strip())
    not_allowed_buttons = set()
    for value in args.not_allowed_buttons:
        not_allowed_buttons.update(part.strip() for part in value.split(',') if part.strip())

    automation = PVPAutomation(
        headless=args.headless,
        allow_party=args.allow_party,
        autoplay=args.autoplay,
        strategy=args.strategy,
        allowed_buttons=allowed_buttons,
        not_allowed_buttons=not_allowed_buttons,
    )

    logger.info(
        "Configuration: autoplay=%s strategy=%s allowed_buttons=%s not_allowed_buttons=%s",
        args.autoplay,
        args.strategy,
        sorted(allowed_buttons) if allowed_buttons else "ALL (Slash always allowed)",
        sorted(not_allowed_buttons) if not_allowed_buttons else "NONE",
    )

    # Run for max 100 iterations, or indefinitely if None
    await automation.run_loop(max_iterations=None)


if __name__ == "__main__":
    asyncio.run(main())
