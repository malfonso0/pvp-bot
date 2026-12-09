import unittest
from unittest.mock import AsyncMock, patch

from pvp_bot import PVPAutomation


SKILLS_HTML = """
<div id="turnMeta">Allied turn slot 1</div>
<div id="myTokens">14</div>
<div id="skillsModal">
  <button class="skillCard" data-skill-id="0" data-cost="0">Slash</button>
  <button class="skillCard" data-skill-id="1" data-cost="0"
          data-resource-cost="100">Piercing Starshot</button>
</div>
"""


class LiveSkillButtonTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = PVPAutomation(headless=True)
        await self.bot.init_browser()
        self.addAsyncCleanup(self.bot.close_browser)
        self.bot.page.set_default_timeout(200)
        await self.bot.page.set_content(SKILLS_HTML)

    async def test_resource_fallback_survives_skill_dom_replacement(self):
        await self.bot.get_buttons_info()
        await self.bot.page.evaluate("""
            const modal = document.querySelector('#skillsModal');
            modal.innerHTML = modal.innerHTML;
        """)

        selected = await self.bot.strategy_handler(self.bot.buttons_info, 14, None)

        self.assertEqual(selected["skill_name"], "Slash")
        self.assertEqual(self.bot._last_used_skill_index, -1)
        self.assertEqual(dict(self.bot.skills_counter), {})

    async def test_replacement_between_visibility_and_enabled_checks(self):
        await self.bot.get_buttons_info()
        slash = self.bot.buttons_info[0]["button"]
        is_visible = slash.is_visible

        async def replace_after_visibility():
            visible = await is_visible()
            await self.bot.page.evaluate("""
                const modal = document.querySelector('#skillsModal');
                modal.innerHTML = modal.innerHTML;
                modal.prepend(modal.lastElementChild);
                modal.querySelector('[data-skill-id="1"]').disabled = true;
            """)
            return visible

        with patch.object(slash, "is_visible", side_effect=replace_after_visibility):
            selected = await self.bot.strategy_handler(self.bot.buttons_info, 14, None)

        self.assertEqual(selected["skill_name"], "Slash")
        self.assertTrue(await selected["button"].is_enabled())

    async def test_disappearing_skill_retries_without_advancing_rotation(self):
        read_buttons = self.bot.get_buttons_info

        async def remove_after_read():
            await read_buttons()
            slash = self.bot.buttons_info[0]["button"]
            is_visible = slash.is_visible

            async def remove_after_visibility():
                visible = await is_visible()
                await self.bot.page.locator('#skillsModal button').evaluate_all(
                    "buttons => buttons.forEach(button => button.remove())"
                )
                return visible

            slash.is_visible = AsyncMock(side_effect=remove_after_visibility)

        self.bot.get_buttons_info = AsyncMock(side_effect=remove_after_read)
        self.bot.safe_click = AsyncMock()

        with self.assertLogs("pvp_bot", level="INFO") as logs:
            self.assertFalse(await self.bot.bot_play())

        self.assertIn("retrying next iteration", "\n".join(logs.output))
        self.bot.safe_click.assert_not_awaited()
        self.assertEqual(self.bot._last_used_skill_index, -1)
        self.assertEqual(dict(self.bot.skills_counter), {})

        self.bot.get_buttons_info = read_buttons
        self.bot.safe_click.return_value = True
        await self.bot.page.set_content(SKILLS_HTML)
        self.assertTrue(await self.bot.bot_play())
        self.bot.safe_click.assert_awaited_once_with(
            "button[data-skill-id='0']", max_attempts=3
        )

    async def test_legacy_skill_attribute_survives_dom_replacement(self):
        await self.bot.page.set_content(
            SKILLS_HTML.replace("data-skill-id", "data-skill")
        )
        await self.bot.get_buttons_info()
        await self.bot.page.evaluate("""
            const modal = document.querySelector('#skillsModal');
            modal.innerHTML = modal.innerHTML;
        """)

        selected = await self.bot.strategy_handler(self.bot.buttons_info, 14, None)

        self.assertEqual(selected["skill_id"], 0)
        self.assertEqual(selected["skill_name"], "Slash")

        self.bot.safe_click = AsyncMock(wraps=self.bot.safe_click)
        self.assertTrue(await self.bot.bot_play())
        self.bot.safe_click.assert_awaited_once_with(
            "button[data-skill='0']", max_attempts=3
        )


if __name__ == "__main__":
    unittest.main()
