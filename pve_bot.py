import argparse
import asyncio
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import logging
import math
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from playwright.async_api import Dialog, Locator, Page, Response, Route

from pvp_bot import PVPAutomation


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

BATTLE_URL = "https://demonicscans.org/battle.php?id={id}"
SLASH_COST = 200
LEGENDARY_SLASH = '.attack-btn[data-skill-id="-4"]'
HEAL_POTION = "#usePotionBtn"
DRAWER_OPEN = "#openBattleDrawerBtn"
LARGE_STAMINA_POTION = '#battleDrawer .potion-use-btn[data-name="Large Stamina Potion"]'
MAX_ATTACK_FAILURES = 3
NUMBER = r"(?:[0-9]{1,3}(?:[,\.\s\u00a0\u202f][0-9]{3})+|[0-9]+)"


def parse_number(text: str) -> int:
    text = text.strip()
    if not re.fullmatch(NUMBER, text):
        raise ValueError(f"Unreadable whole-number counter: {text!r}")
    return int(re.sub(r"[,\.\s\u00a0\u202f]", "", text))


def positive_damage(text: str) -> int:
    text = text.strip()
    shorthand = re.fullmatch(
        rf"(?P<number>{NUMBER}(?:\.[0-9]+)?)\s*(?P<suffix>[mMbB])",
        text,
    )
    if shorthand:
        raw_number = shorthand.group("number")
        digits = re.sub(r"[^0-9]", "", raw_number)
        decimal_point = raw_number.rfind(".")
        has_decimal = decimal_point >= 0 and len(raw_number) - decimal_point - 1 != 3
        if has_decimal:
            digits_before_decimal = len(re.sub(r"[^0-9]", "", raw_number[:decimal_point]))
            numeric_text = digits[:digits_before_decimal] + "." + digits[digits_before_decimal:]
        else:
            numeric_text = digits
        try:
            multiplier = Decimal(1_000_000 if shorthand.group("suffix").lower() == "m" else 1_000_000_000)
            exact_value = Decimal(numeric_text) * multiplier
        except InvalidOperation as error:
            raise argparse.ArgumentTypeError(f"Invalid target damage: {text!r}") from error
        if exact_value != exact_value.to_integral_value():
            raise argparse.ArgumentTypeError("Target damage must resolve to a whole number")
        value = int(exact_value)
    else:
        try:
            value = parse_number(text)
        except ValueError as error:
            raise argparse.ArgumentTypeError(
                f"{error}. Use M for millions or B for billions, e.g. 10M or 8B"
            ) from error
    if value <= 0:
        raise argparse.ArgumentTypeError("Target damage must be greater than zero")
    return value


def battle_id(text: str) -> int:
    if not re.fullmatch(r"[0-9]+", text.strip()) or int(text) <= 0:
        raise argparse.ArgumentTypeError(f"Battle id must be a positive whole number: {text!r}")
    return int(text)


def parse_action_response(text: str) -> tuple[bool, str]:
    """Mirror the page's lenient parsing: JSON may carry a BOM or trailing text."""
    trimmed = text.lstrip("\ufeff").strip()
    start = trimmed.find("{")
    if start >= 0:
        try:
            data, _ = json.JSONDecoder().raw_decode(trimmed[start:])
        except ValueError:
            data = None
        if isinstance(data, dict):
            message = str(data.get("message", "")).strip()
            return str(data.get("status", "")).strip() == "success", message
    # use_item.php answers with plain text; the page treats any "success" as success.
    return "success" in trimmed.lower(), trimmed[:200]


@dataclass(frozen=True)
class BattleState:
    damage: int
    hp: int
    stamina: int
    boss_hp: int


def read_battle_state(html: str) -> BattleState | None:
    soup = BeautifulSoup(html, "html.parser")

    def counter(selector: str, hp: bool = False) -> int:
        element = soup.select_one(selector)
        if element is None:
            raise ValueError(f"Missing battle counter {selector}; sign in and join the battle")
        text = element.get_text(" ", strip=True)
        if hp:
            match = re.search(rf"({NUMBER})\s*/\s*({NUMBER})", text)
            if match is None:
                raise ValueError(f"Unreadable HP counter {selector}: {text!r}")
            return parse_number(match.group(1))
        return parse_number(text)

    boss_hp = counter("#hpText", hp=True)
    if boss_hp == 0:
        return None
    return BattleState(
        damage=counter("#yourDamageValue"),
        hp=counter("#pHpText", hp=True),
        stamina=counter("#stamina_span"),
        boss_hp=boss_hp,
    )


class PVEAutomation(PVPAutomation):
    def __init__(
        self,
        target_damage: int,
        *,
        headless: bool = False,
        interval: float = 1.2,
        timeout_ms: int = 15000,
    ):
        if target_damage <= 0:
            raise ValueError("Target damage must be greater than zero")
        if not math.isfinite(interval) or interval < 1:
            raise ValueError("Attack interval must be at least one second")
        super().__init__(headless=headless)
        self.target_damage = target_damage
        self.interval = interval
        self.timeout_ms = timeout_ms
        self.attack_failures = 0

    @property
    def battle_page(self) -> Page:
        if self.page is None:
            raise RuntimeError("Browser page is not initialized")
        return self.page

    async def read_state(self) -> BattleState | None:
        html = await self.get_page_html()
        if html is None:
            raise RuntimeError("Could not read battle page")
        return read_battle_state(html)

    async def dismiss_popups(self) -> None:
        # Match the visible label, not the accessible name: the chat and drawer "✕"
        # buttons are always rendered (and aria-labelled "Close") but are not popups.
        buttons = self.battle_page.locator(
            "button:not(#gcw_container *, #qsDrawer *, #battleDrawer *, #sideDrawer *):visible"
        ).filter(has_text=re.compile(r"^\s*(?:close|\u00d7)\s*$", re.I))
        for _ in range(10):
            if await buttons.count() == 0:
                return
            await buttons.first.click(timeout=self.timeout_ms)
            logger.info("Closed information popup")
        if await buttons.count():
            raise RuntimeError("Information popups could not be dismissed")

    def _endpoint_matcher(self, endpoint: str):
        def matches(response: Response) -> bool:
            return (
                response.request.method == "POST"
                and urlparse(response.url).hostname == "demonicscans.org"
                and urlparse(response.url).path.endswith("/" + endpoint)
            )
        return matches

    async def click_and_read(self, button: Locator, endpoint: str) -> tuple[bool, str]:
        await button.wait_for(state="visible", timeout=self.timeout_ms)
        # Never retry a consuming click: a timeout may still mean it reached the server.
        async with self.battle_page.expect_response(
            self._endpoint_matcher(endpoint), timeout=self.timeout_ms
        ) as pending:
            await button.click(timeout=self.timeout_ms, no_wait_after=True)
        response = await pending.value
        ok, message = parse_action_response(await response.text())
        return response.ok and ok, message or f"HTTP {response.status}"

    async def click_then_reload(self, button: Locator, endpoint: str, what: str) -> None:
        """Heal and stamina potions reload the battle page after a successful use."""
        page = self.battle_page
        body_read = asyncio.Event()

        async def hold_reload(route: Route) -> None:
            if route.request.is_navigation_request() and route.request.frame == page.main_frame:
                # A committed reload can discard the potion's response body in Chromium.
                await body_read.wait()
            await route.fallback()

        await page.route("**/*", hold_reload)
        try:
            async with page.expect_event("load", timeout=self.timeout_ms):
                try:
                    ok, message = await self.click_and_read(button, endpoint)
                finally:
                    body_read.set()
                if not ok:
                    raise RuntimeError(f"{what} failed: {message}")
        finally:
            body_read.set()
            await page.unroute("**/*", hold_reload)
        logger.info("%s: %s", what, message)

    async def heal(self) -> None:
        await self.click_then_reload(
            self.battle_page.locator(HEAL_POTION), "user_heal_potion.php", "Heal potion"
        )

    async def large_stamina_potion(self) -> None:
        page = self.battle_page
        use_button = page.locator(LARGE_STAMINA_POTION)
        if await use_button.count() != 1:
            raise RuntimeError("No Large Stamina Potion found in Battle Consumables")
        if int(await use_button.get_attribute("data-max") or 0) <= 0:
            raise RuntimeError("Out of Large Stamina Potions")
        # The drawer is only translated off-screen when closed, so "visible" is not enough.
        if not await page.locator("body.drawer-open").count():
            await page.locator(DRAWER_OPEN).click(timeout=self.timeout_ms)
            await page.locator("body.drawer-open").wait_for(timeout=self.timeout_ms)

        inv_id = await use_button.get_attribute("data-inv")
        quantity = page.locator(f"#puse_{inv_id}")
        await quantity.fill("1")
        if await quantity.input_value() != "1":
            raise RuntimeError("Could not set Large Stamina Potion quantity to 1")

        async def confirm(dialog: Dialog) -> None:
            # The page asks "Use 1x Large Stamina Potion? ..."; refuse anything else.
            if re.match(r"^Use 1x Large Stamina Potion\?", dialog.message):
                await dialog.accept()
            else:
                logger.error("Unexpected confirmation, cancelling: %s", dialog.message)
                await dialog.dismiss()

        page.once("dialog", confirm)
        await self.click_then_reload(use_button, "use_item.php", "Used 1 Large Stamina Potion")

    async def legendary_slash(self) -> bool:
        page = self.battle_page
        await page.locator(LEGENDARY_SLASH).wait_for(state="visible", timeout=self.timeout_ms)
        matcher = self._endpoint_matcher("damage.php")
        async with page.expect_response(matcher, timeout=self.timeout_ms) as pending:
            await page.locator(LEGENDARY_SLASH).click(timeout=self.timeout_ms)
        response = await pending.value
        ok, message = parse_action_response(await response.text())
        if not ok and message == "Invalid request.":
            # The page resends this exact request once by itself.
            response = await page.wait_for_event("response", matcher, timeout=self.timeout_ms)
            ok, message = parse_action_response(await response.text())
        if response.ok and ok:
            self.attack_failures = 0
            logger.info("Used Legendary Slash (200 stamina)")
            return True
        self.attack_failures += 1
        logger.warning("Legendary Slash failed (%s/%s): %s",
                       self.attack_failures, MAX_ATTACK_FAILURES, message)
        if self.attack_failures >= MAX_ATTACK_FAILURES:
            raise RuntimeError(f"Legendary Slash keeps failing: {message}")
        return False

    async def wait_for_update(self, before: BattleState, action: str) -> None:
        deadline = asyncio.get_running_loop().time() + self.timeout_ms / 1000
        while asyncio.get_running_loop().time() < deadline:
            await self.dismiss_popups()
            state = await self.read_state()
            if state is None:
                return
            if action == "heal" and state.hp > before.hp:
                return
            if action == "stamina" and state.stamina > before.stamina:
                return
            if action == "attack" and (
                state.damage > before.damage or state.stamina < before.stamina
            ):
                return
            await asyncio.sleep(0.2)
        raise RuntimeError(f"No confirmed {action} counter update; stopping without retry")

    async def step(self) -> bool:
        await self.dismiss_popups()
        state = await self.read_state()
        if state is None:
            logger.info("Boss is dead; stopping")
            return False
        logger.info(
            "DMG: %s / %s | HP: %s | Stamina: %s",
            f"{state.damage:,}", f"{self.target_damage:,}", f"{state.hp:,}", f"{state.stamina:,}",
        )
        if state.damage >= self.target_damage:
            logger.info("Target damage reached; stopping")
            return False
        if state.hp == 0:
            await self.heal()
            await self.wait_for_update(state, "heal")
        elif state.stamina < SLASH_COST:
            await self.large_stamina_potion()
            await self.wait_for_update(state, "stamina")
        elif await self.legendary_slash():
            await self.wait_for_update(state, "attack")
        else:
            await asyncio.sleep(self.interval)
        return True

    async def run(self) -> None:
        while await self.step():
            await asyncio.sleep(self.interval)


async def prepare_battle(bot: PVEAutomation, battle_url: str, manual_login: bool) -> None:
    page = bot.battle_page
    if not manual_login:
        return
    logger.info("Sign in and join this boss battle in the browser if needed (two-minute timeout)")
    deadline = asyncio.get_running_loop().time() + 120
    while asyncio.get_running_loop().time() < deadline:
        if await page.locator("#yourDamageValue").count():
            return
        hp = page.locator("#hpText")
        if await hp.count() and re.search(r"(?:^|\s)0\s*/", await hp.inner_text()):
            return
        if urlparse(page.url).path == "/game_dash.php" and await page.locator("#stamina_span").count():
            await page.goto(battle_url, wait_until="domcontentloaded")
        await asyncio.sleep(0.5)
    raise RuntimeError("Sign-in/battle join timed out; no gameplay actions were taken")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Automate a Demonic Scans boss battle")
    parser.add_argument("--target-damage", required=True, type=positive_damage,
                        help="Stop at this total DMG, including damage already dealt")
    parser.add_argument("--battle-id", required=True, type=battle_id,
                        help="Boss battle id: the number after battle.php?id=")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--interval", type=float, default=1.2,
                        help="Seconds between confirmed actions (minimum 1)")
    return parser


async def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    battle_url = BATTLE_URL.format(id=args.battle_id)
    if not math.isfinite(args.interval) or args.interval < 1:
        parser.error("--interval must be at least one second")
    automation = PVEAutomation(
        args.target_damage,
        headless=args.headless,
        interval=args.interval,
    )
    try:
        await automation.init_browser()
        await automation.login(destination_url=battle_url)
        await prepare_battle(automation, battle_url, manual_login=not args.headless)
        await automation.run()
    finally:
        await automation.close_browser()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Stopped by user")
    except Exception:
        logger.exception("PvE bot stopped")
        raise SystemExit(1)
