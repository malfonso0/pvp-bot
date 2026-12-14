import asyncio
from copy import deepcopy
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from pvp_bot import PVPAutomation, combat_logger, main


def battle_state():
    return {
        "ok": True,
        "match": {"turn_no": 3, "ended": False},
        "viewer": {"side": "enemy"},
        "turn": {"side": "enemy"},
        "teams": {
            "ally": {"players_by_num": {"1": {
                "key": "ally:2", "username": "Opponent", "role": "Warrior",
                "hp": 800, "hp_max": 1000, "tokens": 4, "effects": [],
            }}},
            "enemy": {"players_by_num": {"1": {
                "key": "enemy:1", "username": "Hunter", "role": "Hunter",
                "hp": 950, "hp_max": 1200, "tokens": 3,
                "advanced_resource_name": "Focus", "advanced_resource": 25,
                "effects": [],
            }}},
        },
        "new_logs": [{
            "id": 10, "datetime": "2026-12-14 10:00:00",
            "content": "<b>Hunter</b> used Slash on Opponent - dealt 200 damage (opponent damage: 50).",
            "details": {
                "kind": "attack",
                "actor": {"key": "enemy:1", "name": "Hunter", "hp_before": 1000, "hp_after": 950},
                "target": {"key": "ally:2", "name": "Opponent", "hp_before": 1000, "hp_after": 800},
                "skill": {"id": 0, "name": "Slash", "cost": 0},
                "formula": {
                    "target_damage_dealt": 200, "self_damage_dealt": 50,
                    "attack_core_effective": 300, "equipment_attack": 40,
                    "attacker_defense_core_effective": 100, "attacker_equipment_defense": 20,
                    "defender_attack_core_effective": 150, "defender_equipment_attack": 30,
                    "defense_core_effective": 200, "equipment_defense": 50,
                    "critical_triggered": False, "post_hit_effect": "poison",
                },
            },
        }, {
            "id": 11, "datetime": "2026-12-14 10:00:00",
            "content": "Hunter poisons Opponent for 3 full turns.",
            "details": {"kind": "passive", "formula": {"effect": "poison", "duration_full_turns": 3}},
        }],
    }


FIGHTERS = {"Hunter": "enemy:1", "Opponent": "ally:2"}
ROLE_STATS = {
    ("Hunter", "attacking"): (300, 40, 100, 20),
    ("Hunter", "defending"): (310, 45, 110, 25),
    ("Opponent", "attacking"): (160, 35, 210, 55),
    ("Opponent", "defending"): (150, 30, 200, 50),
}
BASELINE_ROWS = [
    ["Hunter", "attacking", "300", "40", "100", "20"],
    ["Hunter", "defending", "310", "45", "110", "25"],
    ["Opponent", "attacking", "160", "35", "210", "55"],
    ["Opponent", "defending", "150", "30", "200", "50"],
]


def attack_state(event_id, actor, target, effects=None, **formula):
    state = battle_state()
    for side in state["teams"].values():
        for fighter in side["players_by_num"].values():
            fighter["effects"] = (effects or {}).get(fighter["username"], [])
    attacker, defender = ROLE_STATS[(actor, "attacking")], ROLE_STATS[(target, "defending")]
    state["new_logs"] = [{
        "id": event_id, "content": f"{actor} used Slash on {target}.",
        "details": {
            "kind": "attack",
            "actor": {"key": FIGHTERS[actor], "name": actor},
            "target": {"key": FIGHTERS[target], "name": target},
            "formula": {
                **dict(zip(("attack_core_effective", "equipment_attack",
                            "attacker_defense_core_effective", "attacker_equipment_defense"), attacker)),
                **dict(zip(("defender_attack_core_effective", "defender_equipment_attack",
                            "defense_core_effective", "equipment_defense"), defender)),
                **formula,
            },
        },
    }]
    return state


def exchange_tables(logs):
    return [record.getMessage() for record in logs.records if "EXCHANGE STATS |" in record.getMessage()]


def table_rows(table):
    return [[cell.strip() for cell in line.split("|")] for line in table.splitlines()[1:]]


class CombatLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_main_saves_default_log_with_full_details_and_no_color_codes(self):
        state = battle_state()
        root = logging.getLogger()
        old_level = root.level
        old_handler_levels = [(handler, handler.level) for handler in root.handlers]
        old_combat_level = combat_logger.level
        self.addCleanup(combat_logger.setLevel, old_combat_level)
        self.addCleanup(root.setLevel, old_level)
        for handler, level in old_handler_levels:
            self.addCleanup(handler.setLevel, level)

        async def run(bot, max_iterations):
            logging.getLogger("pvp_bot").info("\x1b[92mfile output\x1b[0m")
            bot._record_battle_state("12", state)

        with tempfile.TemporaryDirectory() as directory:
            with patch("pvp_bot.LOG_DIRECTORY", Path(directory)):
                with patch("pvp_bot.sys.argv", ["pvp_bot.py"]):
                    with patch.object(PVPAutomation, "run_loop", new=run):
                        await main()
            files = list(Path(directory).glob("pvp-*.log"))
            self.assertEqual(len(files), 1)
            text = files[0].read_text(encoding="utf-8")
            self.assertIn(f"PvP log file: {files[0]}", text)
            self.assertIn("Configuration: autoplay=False strategy=balanced_skills", text)
            self.assertNotIn("\x1b[", text)
            self.assertIn("dealt 200 damage (opponent damage: 50)", text)
            self.assertIn("Hunter poisons Opponent", text)
            events = [
                json.loads(line.split(" | ", 2)[2])
                for line in text.splitlines() if "BATTLE EVENT |" in line
            ]
            self.assertEqual(events, state["new_logs"])
            self.assertIn('"advanced_resource": 25', text)

    async def test_deduplicates_by_match_and_event_id_without_losing_older_unseen_events(self):
        bot = PVPAutomation()
        state = battle_state()
        newer = deepcopy(state)
        newer["new_logs"] = [{"id": 12, "content": "Opponent suffers 10 poison damage.", "details": None}]
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            bot._record_battle_state("12", newer)
            bot._record_battle_state("12", state)
            bot._record_battle_state("12", state)
            bot._record_battle_state("13", state)
        messages = [line for line in logs.output if "COMBAT |" in line]
        self.assertEqual(len(messages), 5)
        self.assertEqual(sum("match=12 log=11 " in line for line in messages), 1)
        self.assertEqual(sum("match=13 log=11 " in line for line in messages), 1)
        self.assertIn("10 poison damage", messages[0])
        self.assertNotIn("<b>", "\n".join(messages))

    async def test_reports_available_and_missing_stats_with_correct_opponent_side(self):
        bot = PVPAutomation()
        state = battle_state()
        opponent = state["teams"]["ally"]["players_by_num"]["1"]
        opponent.update({"hp": 0, "level": 200, "attack": 0, "defense": 500})
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            bot._record_battle_state("12", state)
            bot._record_battle_state("12", state)
            bot._record_battle_state("12", attack_state(12, "Opponent", "Hunter"))
        output = "\n".join(logs.output)
        self.assertEqual(sum("MATCH OBSERVED |" in line for line in logs.output), 1)
        self.assertEqual(sum("FIGHTER |" in line for line in logs.output), 2)
        self.assertIn("(opponent) Opponent class=Warrior | level=200 HP=0/1000 ATK=0 DEF=500", output)
        self.assertIn("(your team) Hunter class=Hunter | level=unavailable HP=950/1200 ATK=unavailable DEF=unavailable", output)
        tables = exchange_tables(logs)
        self.assertEqual(len(tables), 1)
        rows = table_rows(tables[0])
        self.assertEqual(rows[0], ["Fighter", "Role", "core_ATK", "equipment_ATK", "core_DEF", "equipment_DEF"])
        self.assertEqual(rows[2:], BASELINE_ROWS)
        self.assertEqual(len({len(line) for line in tables[0].splitlines()[1:]}), 1)

    async def test_exchange_table_skips_stat_modifiers_and_prints_once_per_match(self):
        bot = PVPAutomation()
        debuff = {"Hunter": [{"key": "attack_up", "kind": "buff", "turns": 1, "value": "-20%"}]}
        with self.assertLogs("pvp_bot", level="DEBUG") as logs:
            bot._record_battle_state("12", attack_state(10, "Hunter", "Opponent"))
            bot._record_battle_state("12", attack_state(
                11, "Opponent", "Hunter", attack_core_effective=128,
                attack_skill_buff_pct=-0.2, attack_live_bonus=-32,
            ))
            bot._record_battle_state("12", attack_state(
                12, "Opponent", "Hunter", effects=debuff, defender_attack_core_effective=248,
            ))
            bot._record_battle_state("12", attack_state(13, "Opponent", "Hunter", defender_attack_core_effective=248))
            self.assertEqual(exchange_tables(logs), [])
            bot._record_battle_state("12", attack_state(14, "Opponent", "Hunter"))
            bot._record_battle_state("12", attack_state(15, "Opponent", "Hunter", attack_core_effective=999))
            bot._record_battle_state("13", attack_state(10, "Hunter", "Opponent", attack_core_effective=301))
            bot._record_battle_state("13", attack_state(11, "Opponent", "Hunter"))
        messages = [record.getMessage() for record in logs.records]
        tables = exchange_tables(logs)
        self.assertEqual(len(tables), 2)
        self.assertIn("match=12 log=14", tables[0])
        self.assertIn("without attack/defense buffs or debuffs", tables[0])
        self.assertEqual(table_rows(tables[0])[2:], BASELINE_ROWS)
        self.assertIn("match=13 log=11", tables[1])
        self.assertEqual(table_rows(tables[1])[2], ["Hunter", "attacking", "301", "40", "100", "20"])
        self.assertEqual(sum("COMBAT |" in message for message in messages), 8)
        self.assertTrue(any(
            "BATTLE EVENT | match=12 log=15" in message and '"attack_core_effective": 999' in message
            for message in messages
        ))

    async def test_exchange_table_prints_partial_roles_when_match_ends(self):
        bot = PVPAutomation()
        missing = attack_state(10, "Hunter", "Opponent")
        missing["new_logs"][0]["details"]["formula"] = {}
        state = attack_state(11, "Hunter", "Opponent", attack_core_effective=0, equipment_attack=None)
        state["new_logs"][0]["details"]["actor"]["name"] = "A very long fighter name"
        del state["new_logs"][0]["details"]["formula"]["equipment_defense"]
        ended = attack_state(12, "Hunter", "Opponent")
        ended["new_logs"] = []
        ended["match"]["ended"] = True
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            bot._record_battle_state("12", missing)
            bot._record_battle_state("12", state)
            self.assertEqual(exchange_tables(logs), [])
            bot._record_battle_state("12", ended)
            bot._record_battle_state("12", ended)
        tables = exchange_tables(logs)
        self.assertEqual(len(tables), 1)
        self.assertIn("log=11", tables[0])
        self.assertEqual(table_rows(tables[0])[2:], [
            ["A very long fighter name", "attacking", "0", "unavailable", "100", "20"],
            ["Opponent", "defending", "150", "30", "200", "unavailable"],
        ])
        self.assertEqual(len({len(line) for line in tables[0].splitlines()[1:]}), 1)

    async def test_failed_or_unreadable_responses_are_reported(self):
        bot = PVPAutomation()
        response = Mock(
            url="https://demonicscans.org/pvp_battle_state.php?match_id=12",
            ok=True, json=AsyncMock(side_effect=ValueError("Invalid JSON")),
        )
        with self.assertLogs("pvp_bot", level="WARNING") as logs:
            await bot._record_battle_response(response)
            response.ok = False
            response.status = 503
            await bot._record_battle_response(response)
            bot._record_battle_state("12", {"ok": False})
        self.assertIn("Could not read battle log response", logs.output[0])
        self.assertIn("HTTP 503", logs.output[1])
        self.assertIn("not a successful state", logs.output[2])
        self.assertEqual(bot._seen_battle_logs, {})

    async def test_shutdown_drains_pending_events_before_closing_browser(self):
        bot = PVPAutomation()
        bot.page = Mock()
        observed = []

        async def pending():
            await asyncio.sleep(0)
            observed.append("event saved")

        task = asyncio.create_task(pending())
        bot._battle_response_tasks.add(task)

        async def close(_bot):
            self.assertEqual(observed, ["event saved"])

        with patch("bot.BotAutomation.close_browser", new=close):
            await bot.close_browser()
        self.assertTrue(task.done())


class LiveCombatCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_observes_poll_and_action_responses_without_extra_requests(self):
        bot = PVPAutomation(headless=True)
        await bot.init_browser()
        self.addAsyncCleanup(bot.close_browser)
        page = bot.page
        self.assertIsNotNone(page)
        if page is None:
            self.fail("Browser page was not created")
        requests = []
        state = battle_state()
        action_state = deepcopy(state)
        action_state["new_logs"] = [{
            "id": 12, "content": "Opponent suffers 10 poison damage.",
            "details": {"kind": "status", "formula": {"effect": "poison_tick", "dealt": 10}},
        }]

        async def route(request_route):
            request = request_route.request
            requests.append((request.method, request.url))
            if "pvp_battle_state.php" in request.url:
                await request_route.fulfill(json=state)
            elif "pvp_battle_action.php" in request.url:
                await request_route.fulfill(json=action_state)
            else:
                await request_route.fulfill(content_type="text/html", body="<body>Offline test</body>")

        await page.route("**/*", route)
        await page.goto("https://demonicscans.org/pvp_battle.php?match_id=12")
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            await page.evaluate("""async () => {
                await (await fetch('pvp_battle_state.php?match_id=12&since_log_id=0')).json();
                await (await fetch('pvp_battle_action.php', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                    body: 'match_id=12&csrf_token=not-for-logging&action=use_skill'
                })).json();
                await (await fetch('pvp_battle_state.php?match_id=12&since_log_id=0')).json();
            }""")
            if bot._battle_response_tasks:
                await asyncio.gather(*bot._battle_response_tasks)
        output = "\n".join(logs.output)
        self.assertEqual(sum("COMBAT |" in line for line in logs.output), 3)
        self.assertIn("poisons Opponent", output)
        self.assertIn("10 poison damage", output)
        self.assertNotIn("not-for-logging", output)
        self.assertEqual(len(requests), 4)


if __name__ == "__main__":
    unittest.main()
