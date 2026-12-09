# PVP Bot

Browser automation for Demonic Scans PvP using Playwright + BeautifulSoup.

## About The Game

This bot is built for the PvP mode at:

- Dashboard: https://demonicscans.org/game_dash.php
- PvP page: https://demonicscans.org/pvp.php

The current game flow this bot expects:

- You enter Solo PvP matchmaking.
- A token is consumed when you start a match.
- The match can be set to Auto Play.
- Match status is shown in a badge (`#matchStatusBadge`) and eventually contains `victory` when done.
- If you win, a rewards continue button (`#continueRewardsBtn`) may appear before returning to PvP.

## What The Bot Does (Latest)

The bot now runs as a state-driven loop:

1. Open browser and navigate dashboard -> PvP.
2. Detect current page state from live HTML.
3. If on PvP:
    - Read `Tokens` from `div.info-pill`.
    - If Party tokens are absent (such as at season start), skip Party matchmaking and continue using Solo tokens, even with `--allow-party`.
    - If tokens are `0`, wait 60 seconds and check again.
    - If tokens are available, click solo matchmaking.
4. If on match page:
   - By default (bot-play mode), enable fast enemy with `#fastEnemyBtn` (if not already on).
   - With `--autoplay`, enable autoplay with `#autoPlayBtn`
    - Poll match status until it is no longer `in progress`.
5. After match end:
    - If reward continue button is visible, click it.
    - Click `a.back-btn` to return to PvP.
6. Repeat forever (unless you set a max iteration count in code).

It also includes:

- Automatic retries for clicks.
- Basic recovery for server errors (reload on HTTP 5xx).
- Logging for each state transition and iteration.

## Requirements

- Python 3.12+
- Chromium for Playwright

## Setup

Install project dependencies:

```bash
pip install -e .
playwright install chromium
```

Optional login credentials (if session is not already active):

```powershell
$env:GAME_USERNAME = "your_email_or_username"
$env:GAME_PASSWORD = "your_password"
```

If these are not set, the bot assumes your session is already logged in.

## Run

Run visible browser (default):

```bash
python pvp_bot.py
```

Run headless:

```bash
python pvp_bot.py --headless
```

Run active bot play during match progress (default behavior):

```bash
python pvp_bot.py
```

Run autoplay mode instead of bot play:

```bash
python pvp_bot.py --autoplay
```

Run bot play with explicit strategy and allowed buttons (Slash is always allowed):

```bash
python pvp_bot.py --strategy balanced_skills --allowed-buttons "Back Stab" "Power Slash"
```

Exclude a specific skill while leaving all other skills available:

```bash
python pvp_bot.py --not-allowed-buttons "PowerPlay"
```

Strategy notes:

- `balanced_skills`: Rotates through allowed non-Slash skills in order for equal usage. Keeps the next skill pending and uses Slash until its token/resource costs are met and its button is visible and enabled. Slash does not advance the rotation. Full-resource requirements rely on the game's enabled state; unknown resources keep resource-dependent skills pending. Button metadata and resources are refreshed each turn.
- `custom`: Placeholder strategy for future rules. Currently redirects to `balanced_skills`.

Allowed buttons notes:

- Accepts space-separated values and comma-separated values.
- Example equivalent inputs:
   - `--allowed-buttons "Back Stab" "Power Slash"`
   - `--allowed-buttons "Back Stab,Power Slash"`
- `--not-allowed-buttons` excludes matching skills while leaving other buttons available by default. It also accepts space-separated and comma-separated values.
- Filters match the full skill name (the first line of the button), ignoring case and whitespace, not costs or other button details. Use `Black Sky Volley` to exclude that skill; `Sky Volley` does not match it.
- If both allow and deny options are set, a button must be on the allow list and not on the deny list.
- `Slash` is always allowed as a fallback, but is excluded from the balanced rotation and skill-usage counters.

Bot-play logging:

- A `==================== TURN | ... ====================` header shows the full `#turnMeta` text whenever it changes, including during readiness/selection rechecks. Repeated polls in the same displayed turn do not repeat the header. Headers reset each match; they reflect observed page changes, not an invented turn number (transitions between polls can be missed).
- After opening or reusing the modal, bot-play waits for Slash to become visible and enabled before reading skills/resources. This handles delayed selector updates without advancing the rotation; a readiness timeout logs the observed turn and retries next iteration.
- Skill buttons use live locators keyed by `data-skill-id` (or `data-skill`), so replacing or reordering the modal's DOM does not leave stale element handles. If a skill disappears during selection, a timeout is logged and selection retries next iteration without advancing the rotation.
- If the pending skill and Slash are unavailable, bot-play keeps the rotation unchanged and retries on the next loop; this does not deliberately skip the turn. Hidden and disabled buttons are logged separately.
- If `#skillsModal` is already visible, bot-play reuses it instead of clicking Attack again. Visibility is checked directly, since the modal can intercept clicks even with `aria-hidden="true"`.
- Bot-play requires an `allied` turn before opening skills, rechecks after opening the selector, and checks again before clicking a skill. Enemy or unknown turns wait without clicking.
- Attack-button logs distinguish missing, hidden, disabled, and visible/enabled states, with the observed turn and slot. These are snapshots; the page may change before the next check or click.
- A failed attack click stops skill selection for that iteration. `Used skill` is logged only after a successful skill-button click, not as confirmation that the server applied the skill.
- Resources are read from `#advancedResourceValue`, using the current value for displays such as `8/100`. A missing or unreadable counter is logged as `unavailable`, with a warning identifying the selector or unparseable text, rather than silently reporting zero.

## Selectors Used

Current selectors in code:

- Tokens container: `div.info-pill` containing text `Tokens`
- Solo queue button: `button.js-matchmake[data-ladder="solo"]`
- Continue active match link: `a:has-text("Continue Solo Match")`
- Autoplay button: `#autoPlayBtn`
- Fast enemy button: `#fastEnemyBtn`
- Attack button (bot play): `#attackBtn`
- Skill buttons (bot play): `button.skillCard`
- Match status: `#matchStatusBadge`
- Reward continue button: `#continueRewardsBtn`
- Return button: `a.back-btn`

If the game UI changes, update selectors in `pvp_bot.py`.

## Troubleshooting

- Bot cannot find match button:
   Check `button.js-matchmake[data-ladder="solo"]` and `Continue Solo Match` text.
- Bot never detects match end:
   Confirm `#matchStatusBadge` exists and contains expected status text.
- Token read fails:
   Verify token display is still inside an `info-pill` block with `Tokens` label.
- Login does not submit:
   Check login selectors in `login()` (`input[name="email"]`, `input[name="password"]`, `input[name="submit"]`).
- `ElementHandle.is_enabled: Element is not attached to the DOM`:
   Update to the live skill-locator implementation; it re-resolves buttons after modal updates. Browser shutdown also stops the Playwright driver to avoid unclosed subprocess/pipe errors on Windows.

## Notes

- Use `headless=False` while tuning selectors so you can watch behavior.
- This script is intended for personal automation. Use responsibly and at your own risk.

## Future Implementations

- [x] Automated play using skills to help complete new skill achievements (implemented by default with strategy selection).
- [ ] Party PvP autoplay.
- [ ] Party PvP automated play.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for full project history.
