import argparse
import asyncio
import json
import unittest
from urllib.parse import parse_qs
from unittest.mock import AsyncMock, patch

from playwright.async_api import Response

from pve_bot import (
    BATTLE_URL, PVEAutomation, battle_id, build_parser, parse_action_response, positive_damage,
    read_battle_state,
)
from pvp_bot import PVPAutomation


# Mirrors the authenticated battle.php markup and scripts that the bot relies on.
def render(state):
    return f"""
<div id="gcw_container"><button id="gcw_close" title="Close">\u2715</button></div>
<span id="stamina_span">{state['stamina']:,}</span> / 7,700
<div id="hpText">{state['boss']:,} / 2,400,000,000,000 HP</div>
<div id="pHpText">{state['hp']:,} / 650,000 HP</div>
<span>DMG: <span id="yourDamageValue">{state['damage']:,}</span></span>
<button class="attack-btn" data-skill-id="-3">Ultimate Slash (100 STAMINA)</button>
<button class="attack-btn" data-skill-id="-4">Legendary Slash (200 STAMINA)</button>
<button class="btn" id="usePotionBtn">Use Heal Potion</button>
<button id="openBattleDrawerBtn">potions</button>
<aside id="battleDrawer" style="position:fixed;top:0;right:0;width:300px;transform:translateX(2000px)">
  <button id="closeBattleDrawerBtn" aria-label="Close">\u2715</button>
  <input type="number" value="5" id="puse_1">
  <button class="potion-use-btn" data-inv="1" data-item="30" data-name="Small Stamina Potion" data-max="9">Use</button>
  <input type="number" value="1" id="puse_2">
  <button class="potion-use-btn" data-inv="2" data-item="251" data-name="Large Stamina Potion"
          data-max="{state['potions']}">Use</button>
</aside>
<style>body.drawer-open #battleDrawer {{ transform:none !important; }}</style>
{'' if not state['popup'] else '''<div id="monsterRewardInfoModal" style="position:fixed;inset:0;background:#000a;z-index:5">
  Reward info <button class="battle-modal-close" onclick="this.parentElement.remove()">Close</button></div>'''}
<script>
document.getElementById('openBattleDrawerBtn').onclick = () => document.body.classList.add('drawer-open');
document.getElementById('closeBattleDrawerBtn').onclick = () => document.body.classList.remove('drawer-open');
document.getElementById('gcw_close').onclick = () => {{ window.chatClosed = true; }};
document.addEventListener('click', async e => {{
  const btn = e.target.closest('.potion-use-btn');
  if (!btn) return;
  const q = document.getElementById('puse_' + btn.dataset.inv).value;
  if (!confirm(`Use ${{q}}x ${{btn.dataset.name}}? This will consume the item(s).`)) return;
  const p = new URLSearchParams({{inv_id: btn.dataset.inv}});
  if (q > 1) p.set('qty', q);
  const raw = await (await fetch('use_item.php', {{method: 'POST', body: p.toString()}})).text();
  if (raw.toLowerCase().includes('success')) location.reload();
}});
document.getElementById('usePotionBtn').onclick = async () => {{
  const data = await (await fetch('user_heal_potion.php', {{method: 'POST'}})).json();
  if (data.status === 'success') setTimeout(() => location.reload(), 100);
}};
document.querySelectorAll('.attack-btn').forEach(b => b.onclick = async () => {{
  const p = new URLSearchParams({{skill_id: b.dataset.skillId}});
  const data = await (await fetch('damage.php', {{method: 'POST', body: p.toString()}})).json();
  if (data.status !== 'success') return;
  document.getElementById('yourDamageValue').textContent = data.total.toLocaleString('en-US');
  document.getElementById('stamina_span').textContent = data.stamina.toLocaleString('en-US');
}});
</script>
"""


class PVEParsingTests(unittest.TestCase):
    def test_reads_personal_damage_not_leaderboard_or_boss_hp(self):
        html = render(dict(stamina=200, boss=10**12, hp=100, damage=1000, potions=1, popup=False))
        state = read_battle_state(html + "<div>Leaderboard: 99,000,000 DMG</div>")
        self.assertEqual((state.damage, state.hp, state.stamina), (1000, 100, 200))

    def test_whole_number_targets_and_invalid_input(self):
        for text in ("1920000000000", "1,920,000,000,000", "1.920.000.000.000", "1 920 000 000 000"):
            self.assertEqual(positive_damage(text), 1920000000000)
        for text, expected in (
            ("10M", 10_000_000),
            ("10m", 10_000_000),
            ("8B", 8_000_000_000),
            ("8b", 8_000_000_000),
            ("1.5M", 1_500_000),
            ("1,500M", 1_500_000_000),
        ):
            with self.subTest(text=text):
                self.assertEqual(positive_damage(text), expected)
        for text in ("0", "-1", "abc", "1.5", "1,23"):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                positive_damage(text)
        for text in ("0M", "2T", "1.0000001M", "1,5M"):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                positive_damage(text)

    def test_missing_or_unreadable_counters_fail_instead_of_spending(self):
        html = render(dict(stamina=200, boss=10**12, hp=100, damage=1000, potions=1, popup=False))
        for broken in (
            html.replace('id="yourDamageValue"', 'id="otherDamage"'),
            html.replace(">200</span>", ">unknown</span>"),
            html.replace("100 / 650,000 HP", "unknown HP"),
        ):
            with self.assertRaises(ValueError):
                read_battle_state(broken)

    def test_battle_id_cli_builds_battle_url(self):
        args = build_parser().parse_args(
            ["--battle-id=583580382", "--target-damage=1,000", "--headless"])
        self.assertEqual(BATTLE_URL.format(id=args.battle_id),
                         "https://demonicscans.org/battle.php?id=583580382")
        self.assertEqual((args.target_damage, args.headless), (1000, True))
        for text in ("0", "abc", "583580382&x=1", "-5"):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                battle_id(text)

    def test_dead_boss_does_not_require_player_controls(self):
        self.assertIsNone(read_battle_state('<div id="hpText">0 / 100 HP</div>'))

    def test_action_responses_match_page_parsing(self):
        self.assertEqual(parse_action_response('\ufeff{"status":"success","message":"Hit"}\n<br>'),
                         (True, "Hit"))
        self.assertEqual(parse_action_response('{"status":"error","message":"Invalid request."}'),
                         (False, "Invalid request."))
        self.assertTrue(parse_action_response("Item consumed successfully! (+5000 stamina)")[0])
        self.assertFalse(parse_action_response("Not enough items.")[0])


class PVEBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = dict(stamina=200, boss=10**12, hp=100, damage=1000, potions=3, popup=True)
        self.posts = []
        self.fail = set()
        self.bot = PVEAutomation(1500, headless=True, timeout_ms=3000)
        await self.bot.init_browser()
        self.addAsyncCleanup(self.bot.close_browser)
        self.page = self.bot.battle_page

        async def route(route):
            request = route.request
            if request.method != "POST":
                await route.fulfill(content_type="text/html", body=render(self.state))
                return
            endpoint = request.url.rsplit("/", 1)[-1]
            form = {k: v[0] for k, v in parse_qs(request.post_data or "").items()}
            self.posts.append((endpoint, form))
            failed = endpoint in self.fail
            if endpoint == "use_item.php":
                if not failed:
                    self.state["stamina"] += 5000 * int(form.get("qty", 1))
                    self.state["potions"] -= int(form.get("qty", 1))
                await route.fulfill(body="Not enough items." if failed else "Item consumed successfully!")
                return
            if not failed and endpoint == "user_heal_potion.php":
                self.state["hp"] = 100
            elif not failed and endpoint == "damage.php":
                self.state["stamina"] -= 200
                self.state["damage"] += 500
            body = {"status": "error" if failed else "success", "message": "test",
                    "total": self.state["damage"], "stamina": self.state["stamina"]}
            await route.fulfill(content_type="application/json", body=json.dumps(body))

        await self.page.route("https://demonicscans.org/**", route)
        await self.page.goto("https://demonicscans.org/battle.php?id=583580382")

    async def reload(self):
        self.state["popup"] = False
        await self.page.reload()

    async def test_closes_popup_but_not_chat_or_drawer_then_attacks_to_target(self):
        await self.bot.run()
        self.assertEqual(self.posts, [("damage.php", {"skill_id": "-4"})])
        self.assertEqual(await self.page.locator("#monsterRewardInfoModal").count(), 0)
        self.assertIsNone(await self.page.evaluate("window.chatClosed"))

    async def test_target_already_reached_never_heals_or_refills(self):
        self.state.update(damage=1500, hp=0, stamina=0)
        await self.reload()
        self.assertFalse(await self.bot.step())
        self.assertEqual(self.posts, [])

    async def test_dead_player_heals_before_refilling_or_attacking(self):
        self.state.update(hp=0, stamina=0)
        await self.reload()
        self.assertTrue(await self.bot.step())
        self.assertEqual([p[0] for p in self.posts], ["user_heal_potion.php"])
        self.assertEqual((await self.bot.read_state()).hp, 100)

    async def test_below_cost_uses_exactly_one_large_potion_then_attacks(self):
        self.state["stamina"] = 199
        await self.reload()
        await self.page.locator("#puse_2").fill("4")
        self.assertTrue(await self.bot.step())
        self.assertEqual(self.posts, [("use_item.php", {"inv_id": "2"})])
        self.assertEqual(self.state["potions"], 2)
        self.assertTrue(await self.bot.step())
        self.assertEqual([p[0] for p in self.posts], ["use_item.php", "damage.php"])

    async def test_failed_potion_stops_without_retry(self):
        self.state["stamina"] = 0
        self.fail.add("use_item.php")
        await self.reload()
        with self.assertRaisesRegex(RuntimeError, "Not enough items"):
            await self.bot.run()
        self.assertEqual([p[0] for p in self.posts], ["use_item.php"])

    async def test_potion_reload_waits_until_response_body_is_read(self):
        original_text = Response.text
        for endpoint, state in (
            ("use_item.php", dict(hp=100, stamina=0)),
            ("user_heal_potion.php", dict(hp=0, stamina=200)),
        ):
            with self.subTest(endpoint=endpoint):
                self.state.update(state)
                await self.reload()
                reload_requested = asyncio.Event()
                reload_committed = asyncio.Event()

                def on_request(request):
                    if request.is_navigation_request():
                        reload_requested.set()

                def on_navigated(frame):
                    if frame == self.page.main_frame:
                        reload_committed.set()

                async def delayed_text(response):
                    if response.url.endswith("/" + endpoint):
                        await asyncio.wait_for(reload_requested.wait(), timeout=2)
                        # Let the automatic reload overtake Python's body read.
                        await asyncio.sleep(0.2)
                        self.assertFalse(
                            reload_committed.is_set(),
                            "Potion reload committed before its response body was read",
                        )
                    return await original_text(response)

                self.page.on("request", on_request)
                self.page.on("framenavigated", on_navigated)
                try:
                    with patch.object(Response, "text", delayed_text):
                        self.assertTrue(await self.bot.step())
                finally:
                    self.page.remove_listener("request", on_request)
                    self.page.remove_listener("framenavigated", on_navigated)
                self.assertEqual(self.posts[-1][0], endpoint)
                self.assertEqual(len(self.posts), 1 if endpoint == "use_item.php" else 2)

    async def test_response_read_failure_stops_without_retry_or_blocking_reload(self):
        self.state["stamina"] = 0
        await self.reload()
        reload_requested = asyncio.Event()

        def on_request(request):
            if request.is_navigation_request():
                reload_requested.set()

        async def unreadable_text(response):
            await asyncio.wait_for(reload_requested.wait(), timeout=2)
            raise RuntimeError("Response body unavailable")

        self.page.on("request", on_request)
        try:
            with patch.object(Response, "text", unreadable_text):
                with self.assertRaisesRegex(RuntimeError, "Response body unavailable"):
                    await self.bot.step()
        finally:
            self.page.remove_listener("request", on_request)
        await self.page.wait_for_load_state("load", timeout=3000)
        await self.page.reload(timeout=3000)
        self.assertEqual(self.posts, [("use_item.php", {"inv_id": "2"})])

    async def test_out_of_large_potions_stops_without_using_others(self):
        self.state.update(stamina=0, potions=0)
        await self.reload()
        with self.assertRaisesRegex(RuntimeError, "Out of Large Stamina Potions"):
            await self.bot.step()
        self.assertEqual(self.posts, [])

    async def test_repeated_attack_failures_stop_the_bot(self):
        self.fail.add("damage.php")
        self.bot.interval = 0
        with self.assertRaisesRegex(RuntimeError, "keeps failing"):
            await self.bot.run()
        self.assertEqual([p[0] for p in self.posts], ["damage.php"] * 3)

    async def test_boss_death_stops_even_without_damage_counter(self):
        await self.page.locator("#hpText").evaluate("(e) => e.textContent = '0 / 100 HP'")
        await self.page.locator("#yourDamageValue").evaluate("(e) => e.remove()")
        self.assertFalse(await self.bot.step())
        self.assertEqual(self.posts, [])


class SharedLoginTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_signin_and_navigation_for_pvp_and_pve(self):
        for bot, destination in (
            (PVPAutomation(), None),
            (PVEAutomation(1000), "https://demonicscans.org/battle.php?id=583580382"),
        ):
            with self.subTest(bot=type(bot).__name__):
                bot.page = AsyncMock()
                with patch.dict("os.environ", {"GAME_USERNAME": "test", "GAME_PASSWORD": "test"}):
                    with patch("pvp_bot.asyncio.sleep", new_callable=AsyncMock):
                        await bot.login(destination_url=destination)
                self.assertEqual(
                    [call.args[0] for call in bot.page.goto.await_args_list],
                    [bot.dashboard_url, destination or bot.pvp_url],
                )
                bot.page.fill.assert_any_await('input[name="email"]', "test", timeout=5000)
                bot.page.fill.assert_any_await('input[name="password"]', "test", timeout=5000)
                bot.page.click.assert_awaited_once_with('input[name="submit"]')


if __name__ == "__main__":
    unittest.main()
