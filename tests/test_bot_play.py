import unittest
from unittest.mock import AsyncMock, Mock, patch

from pvp_bot import PVPAutomation


class BotPlayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sleep = patch("pvp_bot.asyncio.sleep", new_callable=AsyncMock)
        sleep.start()
        self.addCleanup(sleep.stop)
        self.bot = PVPAutomation()
        expectation = patch("pvp_bot.expect")
        self.expect = expectation.start()
        self.addCleanup(expectation.stop)
        self.expect.return_value.to_be_visible = AsyncMock()
        self.expect.return_value.to_be_enabled = AsyncMock()
        self.bot.get_resources = AsyncMock(return_value=(14, 0))
        self.bot.get_turn_side = AsyncMock(return_value=("allied", "1"))
        self.attack = AsyncMock()
        self.attack.is_visible.return_value = True
        self.attack.is_enabled.return_value = True
        self.bot.page = AsyncMock()
        self.bot.page.locator = Mock()
        self.modal = AsyncMock()
        self.modal.is_visible.return_value = False
        self.elements = {"#attackBtn": self.attack, "#skillsModal": self.modal}
        self.bot.page.query_selector.side_effect = self.elements.get
        self.bot.buttons_info = [{"skill_name": "Poison Bloom", "skill_id": 4}]
        self.bot.get_buttons_info = AsyncMock()
        self.bot.safe_click = AsyncMock(return_value=True)
        self.bot.strategy_handler = AsyncMock(return_value=self.bot.buttons_info[0])

    async def test_waits_for_slash_readiness_before_reading_skills(self):
        async def read_skills():
            self.expect.return_value.to_be_visible.assert_awaited_once_with(timeout=3000)
            self.expect.return_value.to_be_enabled.assert_awaited_once_with(timeout=3000)

        self.bot.get_buttons_info.side_effect = read_skills

        self.assertTrue(await self.bot.bot_play())

    async def test_readiness_timeout_preserves_rotation_and_does_not_select(self):
        self.modal.is_visible.return_value = True
        self.bot._last_used_skill_index = 2
        self.expect.return_value.to_be_enabled.side_effect = AssertionError("disabled")

        with self.assertLogs("pvp_bot", level="WARNING") as logs:
            self.assertFalse(await self.bot.bot_play())

        self.assertIn("Skills selector did not become ready", "\n".join(logs.output))
        self.bot.strategy_handler.assert_not_awaited()
        self.bot.get_buttons_info.assert_not_awaited()
        self.bot.safe_click.assert_not_awaited()
        self.assertEqual(self.bot._last_used_skill_index, 2)

    async def test_missing_attack_button_is_reported_without_accessing_it(self):
        self.elements["#attackBtn"] = None

        with self.assertLogs("pvp_bot", level="WARNING") as logs:
            result = await self.bot.bot_play()

        self.assertFalse(result)
        self.assertIn("Attack button not found", "\n".join(logs.output))
        self.bot.safe_click.assert_not_awaited()

    async def test_open_skills_modal_is_reused_without_clicking_attack(self):
        self.modal.is_visible.return_value = True
        self.modal.get_attribute.return_value = "true"
        self.elements["#attackBtn"] = None

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            self.assertTrue(await self.bot.bot_play())

        self.bot.safe_click.assert_awaited_once_with(
            "button[data-skill-id='4']", max_attempts=3
        )
        self.bot.get_buttons_info.assert_awaited_once()
        self.assertIn("Skills modal is already visible", "\n".join(logs.output))

    async def test_enemy_turn_does_not_use_open_skills_modal(self):
        self.modal.is_visible.return_value = True
        self.bot.get_turn_side.return_value = ("enemy", "1")

        with self.assertLogs("pvp_bot", level="INFO"):
            self.assertFalse(await self.bot.bot_play())

        self.bot.safe_click.assert_not_awaited()
        self.bot.strategy_handler.assert_not_awaited()

    async def test_absent_skills_modal_opens_attack_normally(self):
        self.elements["#skillsModal"] = None

        self.assertTrue(await self.bot.bot_play())

        self.assertEqual(self.bot.safe_click.await_args_list[0].args, ("#attackBtn",))

    async def test_modal_left_open_after_no_usable_skills_is_reused_next_iteration(self):
        self.modal.is_visible.return_value = True
        self.bot.strategy_handler.side_effect = [None, self.bot.buttons_info[0]]

        with self.assertLogs("pvp_bot", level="INFO"):
            self.assertFalse(await self.bot.bot_play())
            self.assertTrue(await self.bot.bot_play())

        self.bot.safe_click.assert_awaited_once_with(
            "button[data-skill-id='4']", max_attempts=3
        )

    async def test_disabled_attack_button_logs_observed_turn(self):
        self.attack.is_enabled.return_value = False
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            result = await self.bot.bot_play()

        self.assertFalse(result)
        self.assertIn(
            "Attack button is disabled (turn=allied, slot=1)",
            "\n".join(logs.output),
        )
        self.bot.safe_click.assert_not_awaited()

    async def test_enemy_or_unknown_turn_never_clicks_even_if_attack_is_enabled(self):
        for turn in ("enemy", None, "", "unknown"):
            with self.subTest(turn=turn):
                self.bot.get_turn_side.return_value = (turn, "1")
                with self.assertLogs("pvp_bot", level="INFO"):
                    self.assertFalse(await self.bot.bot_play())

        self.bot.safe_click.assert_not_awaited()
        self.bot.get_buttons_info.assert_not_awaited()
        self.bot.strategy_handler.assert_not_awaited()

    async def test_turn_changes_after_attack_do_not_trigger_skill_selection(self):
        self.bot.get_turn_side.side_effect = [("allied", "1"), ("enemy", "1")]

        with self.assertLogs("pvp_bot", level="INFO"):
            self.assertFalse(await self.bot.bot_play())

        self.bot.safe_click.assert_awaited_once_with("#attackBtn", max_attempts=3)
        self.bot.get_buttons_info.assert_not_awaited()
        self.bot.strategy_handler.assert_not_awaited()

    async def test_turn_changes_during_selection_do_not_trigger_skill_click(self):
        self.bot.get_turn_side.side_effect = [
            ("allied", "1"), ("allied", "1"), ("enemy", "1"),
        ]

        with self.assertLogs("pvp_bot", level="INFO"):
            self.assertFalse(await self.bot.bot_play())

        self.bot.safe_click.assert_awaited_once_with("#attackBtn", max_attempts=3)
        self.bot.strategy_handler.assert_awaited_once()

    async def test_no_usable_skill_waits_without_reporting_skipped_turn(self):
        self.modal.is_visible.return_value = True
        self.bot.strategy_handler.return_value = None

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            self.assertFalse(await self.bot.bot_play())

        self.bot.safe_click.assert_not_awaited()
        output = "\n".join(logs.output)
        self.assertIn("retrying next iteration", output)
        self.assertNotIn("ERROR", output)
        self.assertNotIn("skipping turn", output)

    async def test_no_usable_skill_rechecks_turn_before_reporting_unavailability(self):
        self.modal.is_visible.return_value = True
        self.bot.strategy_handler.return_value = None
        self.bot.get_turn_side.side_effect = [
            ("allied", "1"), ("allied", "1"), ("enemy", "1"),
        ]

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            self.assertFalse(await self.bot.bot_play())

        self.assertIn("Turn changed during skill selection", "\n".join(logs.output))
        self.bot.safe_click.assert_not_awaited()

    async def test_hidden_attack_button_is_not_clicked(self):
        self.attack.is_visible.return_value = False

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            result = await self.bot.bot_play()

        self.assertFalse(result)
        self.assertIn("Attack button is hidden", "\n".join(logs.output))
        self.bot.safe_click.assert_not_awaited()

    async def test_enabled_attack_button_is_checked_once_and_clicked(self):
        with self.assertLogs("pvp_bot", level="INFO") as logs:
            result = await self.bot.bot_play()

        self.assertTrue(result)
        self.attack.is_enabled.assert_awaited_once()
        self.assertEqual(self.bot.safe_click.await_args_list[0].args, ("#attackBtn",))
        self.assertIn("Attack button is visible and enabled", "\n".join(logs.output))
        self.assertIn("Used skill 'Poison Bloom'", "\n".join(logs.output))
        self.bot.get_buttons_info.assert_awaited_once()
        self.bot.get_resources.assert_awaited_once()

    async def test_failed_attack_click_does_not_attempt_a_skill(self):
        self.bot.safe_click.return_value = False

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            result = await self.bot.bot_play()

        self.assertFalse(result)
        self.bot.safe_click.assert_awaited_once_with("#attackBtn", max_attempts=3)
        self.bot.strategy_handler.assert_not_awaited()
        self.assertNotIn("Used skill", "\n".join(logs.output))

    async def test_unknown_resource_is_not_logged_as_zero(self):
        self.bot.get_resources.return_value = (14, None)

        with self.assertLogs(level="INFO") as logs:
            self.assertTrue(await self.bot.bot_play())

        self.assertIn("Available resources: unavailable", "\n".join(logs.output))
        self.bot.strategy_handler.assert_awaited_once_with(self.bot.buttons_info, 14, None)

    async def test_refreshes_skills_after_attack_and_uses_slash_for_pending_disabled_skill(self):
        def skill(name, skill_id, enabled):
            return {
                "skill_name": name,
                "skill_id": skill_id,
                "cost": 0,
                "button": AsyncMock(
                    is_enabled=AsyncMock(return_value=enabled),
                    is_visible=AsyncMock(return_value=True),
                ),
            }

        fresh_skills = [
            skill("Slash", 0, True),
            skill("Disabled", 1, False),
            skill("Ready", 2, True),
        ]

        async def refresh():
            self.bot.safe_click.assert_awaited_once_with("#attackBtn", max_attempts=3)
            self.bot.buttons_info = fresh_skills

        self.bot.get_buttons_info.side_effect = refresh
        self.bot.strategy_handler = self.bot._strategy_balanced_skills

        self.assertTrue(await self.bot.bot_play())

        self.bot.safe_click.assert_any_await("button[data-skill-id='0']", max_attempts=3)
        self.assertEqual(self.bot.safe_click.await_count, 2)

    async def test_failed_skill_click_is_not_logged_as_used(self):
        self.bot.safe_click.side_effect = [True, False]

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            result = await self.bot.bot_play()

        self.assertFalse(result)
        self.assertIn("Failed to click skill 'Poison Bloom'", "\n".join(logs.output))
        self.assertNotIn("Used skill", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
