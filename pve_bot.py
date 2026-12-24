import argparse
import asyncio
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import logging
import math
import re
from typing import Awaitable, Callable
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from playwright.async_api import Dialog, Error as PlaywrightError, Frame, Locator, Page, Response, Route

from bot import BotAutomation


logger = logging.getLogger(__name__)

BATTLE_URL = "https://demonicscans.org/battle.php?id={id}"
SLASH_COST = 200
LEGENDARY_SLASH = '.attack-btn[data-skill-id="-4"]'
HEAL_POTION = "#usePotionBtn"
DRAWER_OPEN = "#openBattleDrawerBtn"
LARGE_STAMINA_POTION = '#battleDrawer .potion-use-btn[data-name="Large Stamina Potion"]'
ACTION_ENDPOINTS = ("use_item.php", "user_heal_potion.php")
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


def battle_ids(text: str) -> list[int]:
    return [battle_id(part) for part in text.split(",")]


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


class PVEAutomation(BotAutomation):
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
        self.reload_wait = 3.0
        self._action_waiters: dict[str, asyncio.Future[tuple[bool, str]]] = {}
        self._action_routes_page: Page | None = None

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

    def _install_action_routes(self) -> list[tuple[re.Pattern[str], Callable[[Route], Awaitable[None]]]]:
        routes = []
        for endpoint in ACTION_ENDPOINTS:
            pattern = re.compile(
                rf"^https://demonicscans\.org/(?:[^?#]*/)?{re.escape(endpoint)}(?:[?#].*)?$"
            )

            routes.append((pattern, self._action_handler(endpoint)))
        return routes

    def _action_handler(self, endpoint: str) -> Callable[[Route], Awaitable[None]]:
        # Single-parameter handler: Playwright passes (route, request) to two-parameter ones.
        async def handler(route: Route) -> None:
            await self._capture_action(endpoint, route)
        return handler

    async def _ensure_action_routes(self) -> None:
        # Only the potion endpoints are intercepted, and only once per page, so the
        # page's reload and other traffic are never paused by the bot.
        page = self.battle_page
        if self._action_routes_page is page:
            return
        for pattern, handler in self._install_action_routes():
            await page.route(pattern, handler)
        self._action_routes_page = page

    async def _capture_action(self, endpoint: str, route: Route) -> None:
        waiter = self._action_waiters.get(endpoint)
        if route.request.method != "POST" or waiter is None or waiter.done():
            await route.fallback()
            return
        logger.info("%s request sent; fetching its response before the page sees it", endpoint)
        seconds = self.timeout_ms / 1000
        try:
            response = await asyncio.wait_for(route.fetch(timeout=self.timeout_ms), seconds)
            raw = await asyncio.wait_for(response.body(), seconds)
            body = raw.decode("utf-8", errors="replace")
        except Exception as error:
            logger.error("%s response could not be read: %r", endpoint, error)
            if not waiter.done():
                waiter.set_exception(RuntimeError(
                    f"{endpoint} response could not be read ({error!r}); "
                    "potion may have been used; stopping without retry"
                ))
            try:
                await route.abort()
            except Exception as abort_error:
                logger.warning("Could not abort %s request: %r", endpoint, abort_error)
            return
        ok, message = parse_action_response(body)
        logger.info("%s responded HTTP %s: success=%s, message=%s",
                    endpoint, response.status, response.ok and ok, message)
        if not waiter.done():
            waiter.set_result((response.ok and ok, message or f"HTTP {response.status}"))
        # The fetched body is already decoded, so drop transfer/encoding headers.
        headers = {
            name: value for name, value in response.headers.items()
            if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        }
        try:
            await route.fulfill(status=response.status, headers=headers, body=raw)
        except Exception as error:
            logger.warning("Could not pass %s response back to the page: %r", endpoint, error)

    async def click_and_read(self, button: Locator, endpoint: str) -> tuple[bool, str]:
        await self._ensure_action_routes()
        logger.info("Waiting for %s button to be visible", endpoint)
        await button.wait_for(state="visible", timeout=self.timeout_ms)
        waiter: asyncio.Future[tuple[bool, str]] = asyncio.get_running_loop().create_future()
        self._action_waiters[endpoint] = waiter
        wait_seconds = 2 * self.timeout_ms / 1000 + 1
        try:
            # Never retry a consuming click: a timeout may still mean it reached the server.
            logger.info("Clicking %s once", endpoint)
            await button.click(timeout=self.timeout_ms, no_wait_after=True)
            logger.info("Clicked; waiting up to %.0f s for the %s response", wait_seconds, endpoint)
            try:
                return await asyncio.wait_for(waiter, wait_seconds)
            except TimeoutError as error:
                raise RuntimeError(
                    f"No {endpoint} response within {wait_seconds:.0f} s; "
                    "potion may have been used; stopping without retry"
                ) from error
        finally:
            self._action_waiters.pop(endpoint, None)

    async def click_then_reload(self, button: Locator, endpoint: str, what: str) -> None:
        """Confirm potion success, then make sure the battle page starts reloading.

        Only the navigation commit is awaited: slow ads/scripts can delay load events
        indefinitely, and wait_for_update confirms the counters afterwards anyway.
        """
        page = self.battle_page
        committed = asyncio.Event()

        def on_navigated(frame: Frame) -> None:
            if frame == page.main_frame:
                committed.set()

        page.on("framenavigated", on_navigated)
        try:
            ok, message = await self.click_and_read(button, endpoint)
            if not ok:
                raise RuntimeError(f"{what} failed: {message}")
            logger.info("%s: %s", what, message)
            logger.info("%s: waiting up to %.1f s for the page's automatic reload",
                        what, self.reload_wait)
            try:
                await asyncio.wait_for(committed.wait(), self.reload_wait)
                logger.info("%s: automatic reload started", what)
            except TimeoutError:
                logger.warning("%s: no automatic reload; reopening %s", what, page.url)
                await page.goto(page.url, wait_until="commit", timeout=self.timeout_ms)
                logger.info("%s: page reopened", what)
        finally:
            page.remove_listener("framenavigated", on_navigated)

    async def heal(self) -> None:
        await self.click_then_reload(
            self.battle_page.locator(HEAL_POTION), "user_heal_potion.php", "Heal potion"
        )

    async def large_stamina_potion(self) -> None:
        page = self.battle_page
        logger.info("Preparing to use exactly 1 Large Stamina Potion")
        use_button = page.locator(LARGE_STAMINA_POTION)
        if await use_button.count() != 1:
            raise RuntimeError("No Large Stamina Potion found in Battle Consumables")
        if int(await use_button.get_attribute("data-max") or 0) <= 0:
            raise RuntimeError("Out of Large Stamina Potions")
        # The drawer is only translated off-screen when closed, so "visible" is not enough.
        if not await page.locator("body.drawer-open").count():
            logger.info("Opening Battle Consumables drawer")
            await page.locator(DRAWER_OPEN).click(timeout=self.timeout_ms)
            await page.locator("body.drawer-open").wait_for(timeout=self.timeout_ms)
        logger.info("Battle Consumables drawer is open")

        inv_id = await use_button.get_attribute("data-inv")
        quantity = page.locator(f"#puse_{inv_id}")
        await quantity.fill("1")
        if await quantity.input_value() != "1":
            raise RuntimeError("Could not set Large Stamina Potion quantity to 1")
        logger.info("Large Stamina Potion quantity set to 1")

        async def confirm(dialog: Dialog) -> None:
            # The page asks "Use 1x Large Stamina Potion? ..."; refuse anything else.
            if re.match(r"^Use 1x Large Stamina Potion\?", dialog.message):
                logger.info("Accepting Large Stamina Potion confirmation")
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
        logger.info("Waiting up to %s ms for %s counter update (HP=%s, stamina=%s, damage=%s)",
                    self.timeout_ms, action, before.hp, before.stamina, before.damage)
        deadline = asyncio.get_running_loop().time() + self.timeout_ms / 1000
        last_unready = ""
        while asyncio.get_running_loop().time() < deadline:
            try:
                await self.dismiss_popups()
                state = await self.read_state()
            except (PlaywrightError, ValueError) as error:
                if self.battle_page.is_closed():
                    raise
                # After a potion reload the page may be mid-navigation or partially parsed.
                reason = str(error).splitlines()[0]
                if reason != last_unready:
                    logger.info("Battle page not ready yet (%s); retrying", reason)
                    last_unready = reason
                await asyncio.sleep(0.2)
                continue
            if state is None:
                return
            if action == "heal" and state.hp > before.hp:
                logger.info("Heal confirmed: HP %s -> %s", before.hp, state.hp)
                return
            if action == "stamina" and state.stamina > before.stamina:
                logger.info("Stamina refill confirmed: %s -> %s", before.stamina, state.stamina)
                return
            if action == "attack" and (
                state.damage > before.damage or state.stamina < before.stamina
            ):
                return
            await asyncio.sleep(0.2)
        detail = f" (last: {last_unready})" if last_unready else ""
        raise RuntimeError(f"No confirmed {action} counter update{detail}; stopping without retry")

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
        self.attack_failures = 0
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
    parser = argparse.ArgumentParser(description="Automate Demonic Scans boss battles")
    parser.add_argument("--target-damage", required=True, type=positive_damage,
                        help="Stop at this total DMG per boss, including damage already dealt")
    parser.add_argument("--battle-id", required=True, type=battle_ids, dest="battle_ids",
                        metavar="ID[,ID...]", help="One or more comma-separated battle IDs, fought in order")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--interval", type=float, default=1.2,
                        help="Seconds between confirmed actions (minimum 1)")
    return parser


async def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval < 1:
        parser.error("--interval must be at least one second")
    automation = PVEAutomation(
        args.target_damage,
        headless=args.headless,
        interval=args.interval,
    )
    try:
        await automation.init_browser()
        for index, boss_id in enumerate(args.battle_ids, start=1):
            battle_url = BATTLE_URL.format(id=boss_id)
            logger.info("Battle %s/%s: %s", index, len(args.battle_ids), battle_url)
            if index == 1:
                await automation.login(destination_url=battle_url)
            else:
                await automation.battle_page.goto(battle_url, wait_until="domcontentloaded")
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
