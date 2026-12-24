import asyncio
import argparse
from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import logging
import random
import re
from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError, expect, Locator, Response, TimeoutError as PlaywrightTimeoutError
from typing import ClassVar
from enum import StrEnum
from urllib.parse import parse_qs, urlsplit

from bot import BotAutomation
from pvp_strategies import CombatContext, Skill, SMART_STRATEGIES, SmartStrategy


logger = logging.getLogger(__name__)
combat_logger = logging.getLogger(__name__ + ".combat")
LOG_DIRECTORY = Path(__file__).resolve().parent / "logs"
STAT_MODIFIER_EFFECTS = {"attack_up", "defense_up"}
EXCHANGE_MODIFIER_FIELDS = (
    "attack_live_bonus", "attack_skill_buff_pct", "attack_slot_buff_pct",
    "defense_live_bonus", "defense_skill_buff_pct", "defense_slot_buff_pct",
)
EXCHANGE_STAT_FIELDS = (
    ("actor", "attacking", ("attack_core_effective", "equipment_attack",
                            "attacker_defense_core_effective", "attacker_equipment_defense")),
    ("target", "defending", ("defender_attack_core_effective", "defender_equipment_attack",
                             "defense_core_effective", "equipment_defense")),
)


class PlainLogFormatter(logging.Formatter):
    def format(self, record):
        return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", super().format(record))


def configure_logging() -> logging.FileHandler:
    LOG_DIRECTORY.mkdir(parents=True, exist_ok=True)
    path = LOG_DIRECTORY / f"pvp-{datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}.log"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(PlainLogFormatter('%(asctime)s - %(levelname)s - %(message)s'))
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for existing in root.handlers:
        if isinstance(existing, logging.StreamHandler) and not isinstance(existing, logging.FileHandler):
            existing.setLevel(logging.INFO)
    root.addHandler(handler)
    combat_logger.setLevel(logging.DEBUG)
    logger.info("PvP log file: %s", path)
    return handler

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


class PVPAutomation(BotAutomation):


    STRATEGY_HANDLERS:ClassVar[dict[str, str]] = {
        "balanced_skills": "_strategy_balanced_skills",
        "custom": "_strategy_custom",
        **{name: "_strategy_smart" for name in SMART_STRATEGIES},
    }

    def __init__(self, headless=False, allow_party=False, autoplay=False, strategy="balanced_skills", allowed_buttons=None, not_allowed_buttons=None):
        super().__init__(headless=headless)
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
        self.pvp_url = "https://demonicscans.org/pvp.php"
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
        self._battle_response_tasks: set[asyncio.Task[None]] = set()
        self._battle_log_lock = asyncio.Lock()
        self._seen_battle_logs: dict[str, set[int]] = {}
        self._logged_match_fighters: dict[str, set[str]] = {}
        self._logged_exchange_stats: set[str] = set()
        self._exchange_stats: dict[str, dict[tuple[str, str], tuple[str, list[str]]]] = {}
        self._exchange_stats_log_id: dict[str, int] = {}
        self._stat_modified_fighters: dict[str, set[str]] = {}
        strategy_class = SMART_STRATEGIES.get(self.strategy)
        self.smart_strategy: SmartStrategy | None = strategy_class() if strategy_class else None
        self._smart_context: CombatContext | None = None

    async def init_browser(self):
        await super().init_browser()
        if self.page is None:
            raise RuntimeError("Page not initialized, cannot observe battle logs")
        self.page.on("response", self._queue_battle_response)

    def _queue_battle_response(self, response: Response) -> None:
        url = urlsplit(response.url)
        if (url.netloc != urlsplit(self.pvp_url).netloc
                or url.path not in ("/pvp_battle_state.php", "/pvp_battle_action.php")):
            return
        task = asyncio.create_task(self._record_battle_response(response))
        self._battle_response_tasks.add(task)
        task.add_done_callback(self._battle_response_done)

    def _battle_response_done(self, task: asyncio.Task[None]) -> None:
        self._battle_response_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Battle log capture failed", exc_info=error)

    async def close_browser(self):
        try:
            if self.page is not None:
                self.page.remove_listener("response", self._queue_battle_response)
            if self._battle_response_tasks:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*self._battle_response_tasks), timeout=5
                    )
                except TimeoutError:
                    logger.warning("Timed out draining battle logs; final responses may be incomplete")
        finally:
            await super().close_browser()

    async def _record_battle_response(self, response: Response) -> None:
        url = urlsplit(response.url)
        params = parse_qs(url.query)
        if url.path == "/pvp_battle_action.php":
            params = parse_qs(response.request.post_data or "")
        match_id = params.get("match_id", [""])[0]
        if not match_id:
            logger.warning("Battle log response has no match_id: %s", url.path)
            return
        async with self._battle_log_lock:
            if not response.ok:
                logger.warning("Battle log response failed: match=%s HTTP %s", match_id, response.status)
                return
            try:
                state = await response.json()
            except (PlaywrightError, ValueError) as error:
                logger.warning("Could not read battle log response: match=%s: %s", match_id, error)
                return
            self._record_battle_state(match_id, state)

    def _record_battle_state(self, match_id: str, state: dict) -> None:
        if not isinstance(state, dict) or state.get("ok") is not True:
            logger.warning("Battle log response was not a successful state: match=%s", match_id)
            return
        match = state.get("match")
        teams = state.get("teams")
        events = state.get("new_logs")
        if not isinstance(match, dict) or not isinstance(teams, dict) or not isinstance(events, list):
            logger.warning("Battle log response has invalid match/teams/new_logs: match=%s", match_id)
            return
        if self.smart_strategy is not None:
            self.smart_strategy.observe(match_id, state)
        if match_id not in self._logged_match_fighters:
            logger.info("MATCH OBSERVED | match=%s turn=%s ended=%s",
                        match_id, match.get("turn_no", "unavailable"), match.get("ended", "unavailable"))
            self._logged_match_fighters[match_id] = set()
        viewer_side = (state.get("viewer") or {}).get("side")
        for side, team in teams.items():
            for slot, fighter in team.get("players_by_num", {}).items():
                key = fighter.get("key") or f"{side}:{slot}"
                if key in self._logged_match_fighters[match_id]:
                    continue
                relation = "unknown" if viewer_side is None else (
                    "your team" if side == viewer_side else "opponent"
                )
                values = {
                    field: fighter.get(field) if fighter.get(field) is not None else "unavailable"
                    for field in ("level", "hp", "hp_max", "attack", "defense")
                }
                logger.info(
                    "FIGHTER | match=%s side=%s slot=%s (%s) %s class=%s | "
                    "level=%s HP=%s/%s ATK=%s DEF=%s",
                    match_id, side, slot, relation, fighter.get("username", key),
                    fighter.get("role", "unavailable"), values["level"], values["hp"],
                    values["hp_max"], values["attack"], values["defense"],
                )
                self._logged_match_fighters[match_id].add(key)
        combat_logger.debug("BATTLE STATE | match=%s | %s", match_id, json.dumps({
            "match": match, "turn": state.get("turn"), "teams": teams,
        }, ensure_ascii=True))
        # Effects in the previous state cover debuffs that expire before the response reports them.
        modified = {
            identity
            for side, team in teams.items()
            for slot, fighter in team.get("players_by_num", {}).items()
            if any(effect.get("key") in STAT_MODIFIER_EFFECTS for effect in fighter.get("effects") or [])
            for identity in (fighter.get("key") or f"{side}:{slot}", fighter.get("username"))
            if identity
        }
        excluded = modified | self._stat_modified_fighters.get(match_id, set())
        self._stat_modified_fighters[match_id] = modified
        seen = self._seen_battle_logs.setdefault(match_id, set())
        for event in events:
            if not isinstance(event, dict) or type(event.get("id")) is not int:
                logger.warning("Battle event has no integer id: match=%s", match_id)
                continue
            event_id = event["id"]
            if event_id in seen:
                continue
            content = event.get("content")
            if not isinstance(content, str):
                logger.warning("Battle event has no text content: match=%s log=%s", match_id, event_id)
                continue
            text = " ".join(BeautifulSoup(f"<div>{content}</div>", "html.parser").get_text(" ", strip=True).split())
            logger.info("COMBAT | match=%s log=%s time=%s | %s",
                        match_id, event_id, event.get("datetime", "unavailable"), text)
            combat_logger.debug("BATTLE EVENT | match=%s log=%s | %s",
                                match_id, event_id, json.dumps(event, ensure_ascii=True))
            self._collect_exchange_stats(match_id, event, excluded)
            seen.add(event_id)
        if match.get("ended") is True:
            self._log_exchange_stats(match_id)

    def _collect_exchange_stats(self, match_id: str, event: dict, excluded: set[str]) -> None:
        if match_id in self._logged_exchange_stats:
            return
        details = event.get("details") or {}
        if details.get("kind") != "attack":
            return
        formula = details.get("formula") or {}
        if any(formula.get(field) for field in EXCHANGE_MODIFIER_FIELDS):
            return
        fighters = {role: details.get(role) or {} for role in ("actor", "target")}
        if any({fighter.get("key"), fighter.get("name")} & excluded for fighter in fighters.values()):
            return
        if not any(formula.get(field) is not None for _, _, names in EXCHANGE_STAT_FIELDS for field in names):
            return
        collected = self._exchange_stats.setdefault(match_id, {})
        for source, role, names in EXCHANGE_STAT_FIELDS:
            fighter = fighters[source]
            name = " ".join(str(fighter.get("name") or source).split())
            collected.setdefault((str(fighter.get("key") or name), role), (name, [
                str(formula[field]) if formula.get(field) is not None else "unavailable"
                for field in names
            ]))
        self._exchange_stats_log_id[match_id] = event["id"]
        fighter_keys = {key for key, _ in collected}
        if all((key, role) in collected for key in fighter_keys for role in ("attacking", "defending")):
            self._log_exchange_stats(match_id)

    def _log_exchange_stats(self, match_id: str) -> None:
        collected = self._exchange_stats.get(match_id)
        if match_id in self._logged_exchange_stats or not collected:
            return
        order = list(dict.fromkeys(key for key, _ in collected))
        rows = [["Fighter", "Role", "core_ATK", "equipment_ATK", "core_DEF", "equipment_DEF"]]
        for key in order:
            for role in ("attacking", "defending"):
                if (key, role) in collected:
                    name, values = collected[(key, role)]
                    rows.append([name, role, *values])
        widths = [max(len(cell) for cell in column) for column in zip(*rows)]
        lines = [" | ".join(cell.ljust(width) for cell, width in zip(row, widths)) for row in rows]
        lines.insert(1, "-+-".join("-" * width for width in widths))
        logger.info(
            "EXCHANGE STATS | match=%s log=%s | without attack/defense buffs or debuffs\n%s",
            match_id, self._exchange_stats_log_id[match_id], "\n".join(lines),
        )
        self._logged_exchange_stats.add(match_id)
        self._exchange_stats.pop(match_id, None)

    async def login(self, destination_url: str | None = None):
        """Sign in and default to the PvP page."""
        await super().login(destination_url or self.pvp_url)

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

    async def _read_smart_snapshot(self) -> dict | None:
        if self.page is None:
            logger.warning("SMART cannot read battle context: page is unavailable")
            return None
        try:
            snapshot = await self.page.evaluate("""() => {
                if (typeof stateData === 'undefined' || !stateData ||
                    typeof selectedTargetKey === 'undefined' ||
                    typeof battleActionPending === 'undefined') return null;
                return {
                    match_id: new URL(location.href).searchParams.get('match_id'),
                    target_key: selectedTargetKey, busy: battleActionPending, state: stateData
                };
            }""")
        except PlaywrightError as error:
            logger.warning("SMART could not read battle context: %s", error)
            return None
        if not isinstance(snapshot, dict):
            logger.warning("SMART live battle context is unavailable; not choosing a blind attack")
            return None
        return snapshot

    async def _strategy_smart(self, buttons_info, available_tokens, resource=0):
        self._smart_context = None
        if self.smart_strategy is None:
            raise RuntimeError("Smart strategy was not initialized")
        snapshot = await self._read_smart_snapshot()
        if snapshot is None:
            return None
        try:
            context = CombatContext.from_snapshot(snapshot)
        except (KeyError, TypeError, ValueError) as error:
            logger.warning("SMART cannot use current battle context: %s", error)
            return None
        if context.tokens != available_tokens or context.focus != resource:
            logger.warning("SMART resources changed or are unavailable; waiting for a consistent snapshot")
            return None
        self.smart_strategy.observe(context.match_id, snapshot["state"])
        api_entries = snapshot["state"]["me"].get("skills")
        if not isinstance(api_entries, list) or any(not isinstance(skill, dict) or "id" not in skill
                                                    for skill in api_entries):
            logger.warning("SMART live skill definitions are unavailable; waiting for a fresh selector")
            return None
        api_skills = {str(skill["id"]): skill for skill in api_entries}
        choices = {}
        for info in buttons_info:
            if not await info["button"].is_visible():
                continue
            api_skill = api_skills.get(str(info["skill_id"]))
            if (api_skill is None or api_skill.get("cost") != info["cost"]
                    or not isinstance(api_skill.get("name"), str)
                    or self._normalize_button_name(api_skill.get("name")) != self._normalize_button_name(info["skill_name"])):
                logger.warning("SMART skill cost/identity is unavailable or changed: %s", info["skill_name"])
                continue
            try:
                skill = Skill(
                    self._normalize_button_name(info["skill_name"]), api_skill["cost"],
                    api_skill.get("resource_cost", 0), bool(api_skill.get("requires_full_resource", 0)),
                    await info["button"].is_enabled(),
                )
            except (TypeError, ValueError) as error:
                logger.warning("SMART invalid skill metadata for %s: %s", info["skill_name"], error)
                continue
            # Unaffordable buttons may become usable in a projected future turn.
            if skill.enabled or not skill.affordable(context):
                choices[skill] = info
        decision = self.smart_strategy.choose(context, list(choices))
        if decision is None:
            return None
        estimate = decision.estimate
        logger.info(
            "SMART | strategy=%s match=%s turn=%s target=%s HP=%.0f shield=%.0f "
            "tokens=%s Focus=%s poison_turns=%s | %s | noncrit=%s crit=%s "
            "crit_chance=%s expected=%s retaliation=%s score=%.2f | %s",
            self.strategy, context.match_id, context.turn, context.target, context.target_hp,
            context.target_shield, context.tokens, context.focus, context.poison_turns,
            decision.skill.name,
            round(estimate.noncrit) if estimate else "uncalibrated",
            round(estimate.critical) if estimate else "uncalibrated",
            round(estimate.crit_chance, 3) if estimate else "uncalibrated",
            round(estimate.expected) if estimate else "uncalibrated",
            round(estimate.retaliation) if estimate else "uncalibrated",
            decision.score, decision.reason,
        )
        self._smart_context = context
        return choices[decision.skill]

    async def _smart_selection_still_current(self) -> bool:
        snapshot = await self._read_smart_snapshot()
        if snapshot is None:
            return False
        try:
            current = CombatContext.from_snapshot(snapshot)
        except (KeyError, TypeError, ValueError) as error:
            logger.warning("SMART context invalid before click: %s", error)
            return False
        if current != self._smart_context:
            logger.info("SMART target/HP/turn/resources changed before click; replanning next iteration")
            return False
        return True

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
        if self.smart_strategy is not None:
            if not await self._smart_selection_still_current():
                return False
            button = selected_button["button"]
            try:
                if not await button.is_visible() or not await button.is_enabled():
                    logger.info("SMART selected skill is no longer usable; replanning next iteration")
                    return False
                current_info = await self._get_skill_button_info(button)
                if any(current_info[field] != selected_button[field]
                       for field in ("cost", "resource_cost", "requires_full_resource")):
                    logger.info("SMART skill costs changed before click; replanning next iteration")
                    return False
                await button.click(timeout=5000)
            except PlaywrightError as error:
                logger.warning("SMART skill click failed; not retrying a stale decision: %s", error)
                return False
            if self._normalize_button_name(selected_button["skill_name"]) != "slash":
                self.skills_counter[selected_button["skill_name"]] += 1
        elif not await self.safe_click(f"button[{skill_id_attribute}='{selected_button['skill_id']}']", max_attempts=3):
            logger.error("Failed to click skill '%s'", selected_button['skill_name'])
            return False
        logger.info(f"Used skill '{selected_button['skill_name']}'")# with cost {selected_button['cost']} and resource cost {selected_button['resource_cost']}
        await self.page.wait_for_load_state("domcontentloaded")
        await asyncio.sleep(0.5)  # Wait a bit for any redirects or page loads
        return True

async def main():
    """Main entry point"""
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
        help="balanced_skills rotates equally (default); smart_sustain prioritizes finishes and resource-funded damage; smart_combo searches a three-action poison/Focus plan; smart_deadeye opens with Deadeye; smart_volley opens with Volley against Archers/Grand Mages; custom redirects to balanced_skills"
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
    if args.strategy in SMART_STRATEGIES and args.autoplay:
        parser.error("smart strategies require bot-play; omit --autoplay")
    file_handler = configure_logging()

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
    if args.strategy in SMART_STRATEGIES and args.allow_party:
        logger.warning("Smart strategies control Solo only; Party matches still use the game's autoplay")

    # Run for max 100 iterations, or indefinitely if None
    try:
        await automation.run_loop(max_iterations=None)
    finally:
        logging.getLogger().removeHandler(file_handler)
        file_handler.close()


if __name__ == "__main__":
    asyncio.run(main())
