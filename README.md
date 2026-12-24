# PVP Bot

Browser automation for Demonic Scans PvP using Playwright + BeautifulSoup.

## Code Organization

- [`bot.py`](bot.py): `BotAutomation` owns shared browser setup and cleanup,
  dashboard sign-in, HTTP error tracking, HTML reads, reloads, and retrying clicks.
- [`pvp_bot.py`](pvp_bot.py): `PVPAutomation(BotAutomation)` owns matchmaking,
  tokens, turn handling, and skill strategies. Sign-in defaults to the PvP page.
- [`pvp_strategies.py`](pvp_strategies.py): isolated smart-strategy classes and
  their shared, browser-independent damage model and combat context.
- [`pve_bot.py`](pve_bot.py): `PVEAutomation(BotAutomation)` owns boss battle
  counters, damage targets, attacks, and potions, without inheriting PvP state.
  Consuming actions retain their single-click confirmation flow, not shared
  click retries.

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
- `smart_sustain`: Finish-first, then maximize resource-funded damage per action,
  saving with Slash when a stronger skill's estimated cycle is more efficient.
- `smart_combo`: Finish-first, then compare three-own-action poison/Focus/token
  plans, discounting future damage by 10% per action and replanning every turn.
- `smart_deadeye`: Open with Deadeye Release, then use Slash to save for
  Piercing Starshot at 100 Focus and 15 or more tokens.
- `smart_volley`: Open with Black Sky Volley against Archers and Grand Mages;
  use the `smart_deadeye` opener against other classes.

The [Hunter skill reference](docs/hunter-skills.md) and
[CSV cost/effect table](docs/hunter-skills.csv) record the current listed skill
effects. They are source descriptions, not battle-verified damage guarantees.

### Experimental smart strategies (Solo Hunter/Archer)

```bash
python pvp_bot.py --strategy smart_sustain
python pvp_bot.py --strategy smart_combo
python pvp_bot.py --strategy smart_deadeye
python pvp_bot.py --strategy smart_volley
```

`balanced_skills` remains the default and its rotation is unchanged. All smart
strategies honor the existing allow/deny filters. Do not combine them with
`--autoplay`: the CLI rejects that combination because site autoplay bypasses
skill selection. With `--allow-party`, Party matches still use site autoplay;
these strategies control only Solo matches with the Focus resource.

After calibration, all smart strategies avoid predicted fatal retaliation when
a surviving option exists, then prefer an estimated non-critical finish.
Only at 100 Focus do they prioritize a critical-only finish, choosing the
highest estimated probability. Equivalent finishers prefer lower retaliation and token cost.
Poison damage on a later turn is **not** treated as an immediate finish.

`smart_deadeye` uses Deadeye Release on the first turn, then Slash to build
Focus. At 100 Focus it uses Piercing Starshot with 15 or more tokens and
Slash otherwise.
Like the other Smart strategies, it still takes a modeled immediate finisher
first. Its opening Deadeye is an intentional exception to first-turn Slash
calibration; because Deadeye's output includes its Focus-based crit bonuses,
the next Slash supplies the match-specific damage calibration.

`smart_volley` uses Black Sky Volley as its first action against Archer and
Grand Mage opponents, then follows the same Focus/token rotation and
finish-first decisions as `smart_deadeye`. Against other opponent classes, it
uses the `smart_deadeye` opener. This is an experimental matchup-specific
strategy; validate it over a comparable Solo sample before changing defaults.

`smart_sustain` replaces the retired greedy `smart_burst` (use the new CLI name).
Rather than maximize one hit and get stuck alternating Slash/Back Stab, it scores
each cast as a repeatable resource-funded cycle:
`(skill damage + funding Slashes' damage) / (1 + funding Slash count)`.
The funding count covers the skill's token cost at 3 tokens per Slash (rounded
up), or its Focus requirement if that needs more actions, even when starting
tokens are available. For currently unaffordable skills, it evaluates only the
path of saving with Slash until that skill is usable, discounting the resulting
cycle score by 10% per waiting action. It refuses saving paths that predict death.
It does not search combinations of future skills. Its logged score is an
efficiency heuristic, not a forecast of the exact next cycle's total damage.

`smart_combo` retains its three-action search maximizing discounted total damage;
unlike Sustain, it can compare sequences containing different skill casts.
Both can use Slash to gain 3 tokens and build Focus, apply Poison Bloom, or save
for a full-Focus Starshot. They share the damage/resource projection, which models
25 Focus gained per action, consumption at 100, the 1.35x full-Focus boost and
no retaliation, skill-specific crit bonuses, shield bypass, poison's 1%-max-HP
ticks/healing reduction, and newly cast Volley's remaining rain. Existing poison
is counted once, not added again on every refresh. Future plans stop at predicted
death; delayed damage is conservatively omitted if the next decision is unlikely
to be reached.

The model learns a clean Slash-equivalent baseline from observed attack formulas
for the **current match, attacker, and target**. It does not hardcode the roughly
4,200 damage seen in earlier matches or reuse another opponent's baseline.
Until a usable sample exists, it probes with Slash. Unobserved base critical
damage uses a conservative 1x lower bound, explicitly identified in decision
logs. Skill ratios combine the tree descriptions with the recorded Solo sample:
Slash 1x, Power Slash/Deadeye 12x, Back Stab 4x, Killer Instinct 6x, Poison Bloom
16x, Volley 20x direct, and Starshot 24x.

These are experimental estimates, **not guaranteed kills or optimal plans**:
evasion, changing equipment/passive bonuses, armor penetration, temporary buffs,
all healing sources, and the opponent's next skill are not fully modeled.
The latest observed turn multiplier is reused rather than guessing its schedule.
Future incoming damage uses the largest observed opposing hit (unknown until a
sample arrives). Previously active rain is omitted because sampled fighter
states do not expose it; new rain is approximated over the next exchange.
Random passive poison applications are not assumed. Later real battles should
validate these assumptions before tuning or replacing the default.

`SMART` log lines identify the strategy, target HP/shield, tokens, Focus, poison,
chosen skill, noncrit/crit estimates, expected net damage, retaliation, score,
and reason. Compare them with the following `COMBAT`/`BATTLE EVENT` results for
A/B testing. Missing/inconsistent battle state causes a logged wait, not a blind
attack. Before clicking, smart mode rechecks turn, target, HP, resources, button
availability and costs; a failed click is not retried within that decision.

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

- The default `python pvp_bot.py` command now writes both terminal output and a
  unique UTF-8 `logs/pvp-<timestamp>-<pid>.log` file under the project directory.
  The absolute filename is printed at startup. Files have no terminal color
  codes, are gitignored, and are not automatically deleted.
- `COMBAT` lines record the game's damage, retaliation, crits, poison/rain ticks,
  buffs/debuffs, and other battle messages once per match/event ID. Both state
  polling and action responses are observed, including autoplay and Party
  matches; the logger makes no extra battle requests and does not click anything.
- File-only `BATTLE EVENT` JSON records retain the full event details/formulas,
  including HP/shields before and after, effective costs, and side-effect data
  when the server supplies them. `BATTLE STATE` JSON snapshots retain turn,
  fighter resources, HP, and active effects for later cost/damage analysis.
- `MATCH OBSERVED` and `FIGHTER` lines print each fighter's available level,
  current/max HP, ATK, and DEF on first observation. Current match snapshots
  expose HP but not level/ATK/DEF; missing values are explicitly `unavailable`.
  `EXCHANGE STATS` prints one aligned table per match with each fighter's
  effective core/equipment attack and defense while attacking and while
  defending; some players have different values in each role. Exchanges with
  attack/defense buffs or debuffs (for example a skill's -20% ATK/DEF, reported
  as `*_skill_buff_pct`/`*_live_bonus` or `attack_up`/`defense_up` effects in the
  current or previous state) are skipped, so the table shows baseline values.
  It prints once both roles are seen for every fighter, or at match end with
  the roles observed so far. Missing values are `unavailable`; later
  per-exchange values remain in file-only `BATTLE EVENT` records.
- Observation can begin mid-match, and the site's initial response may contain
  only recent history. These are first-observed stats, not guaranteed starting
  HP. Existing running processes must be restarted to enable this logging;
  previously unseen events cannot be reconstructed from a skill-click message.
- A `==================== TURN | ... ====================` header shows the full `#turnMeta` text whenever it changes, including during readiness/selection rechecks. Repeated polls in the same displayed turn do not repeat the header. Headers reset each match; they reflect observed page changes, not an invented turn number (transitions between polls can be missed).
- After opening or reusing the modal, bot-play waits for Slash to become visible and enabled before reading skills/resources. This handles delayed selector updates without advancing the rotation; a readiness timeout logs the observed turn and retries next iteration.
- Skill buttons use live locators keyed by `data-skill-id` (or `data-skill`), so replacing or reordering the modal's DOM does not leave stale element handles. If a skill disappears during selection, a timeout is logged and selection retries next iteration without advancing the rotation.
- If the pending skill and Slash are unavailable, bot-play keeps the rotation unchanged and retries on the next loop; this does not deliberately skip the turn. Hidden and disabled buttons are logged separately.
- If `#skillsModal` is already visible, bot-play reuses it instead of clicking Attack again. Visibility is checked directly, since the modal can intercept clicks even with `aria-hidden="true"`.
- Bot-play requires an `allied` turn before opening skills, rechecks after opening the selector, and checks again before clicking a skill. Enemy or unknown turns wait without clicking.
- Attack-button logs distinguish missing, hidden, disabled, and visible/enabled states, with the observed turn and slot. These are snapshots; the page may change before the next check or click.
- A failed attack click stops skill selection for that iteration. `Used skill` is logged only after a successful skill-button click, not as confirmation that the server applied the skill.
- Resources are read from `#advancedResourceValue`, using the current value for displays such as `8/100`. A missing or unreadable counter is logged as `unavailable`, with a warning identifying the selector or unparseable text, rather than silently reporting zero.

## PvE Boss Bot

Run the separate boss bot with one or more battle IDs and a required **total
damage target per boss**:

```powershell
python pve_bot.py --battle-id=583580382 --target-damage=1,920,000,000,000 --headless
python pve_bot.py --battle-id=583580382,583580383,583580384 --target-damage=10M --headless
```

Use the number after `id=` in the battle URL
(`https://demonicscans.org/battle.php?id=583580382`). For multiple bosses,
separate IDs with commas. The bot visits them in order in one browser session,
moving on when your damage reaches the target or the boss is dead.
Target damage accepts comma/period/space-grouped whole numbers, or `M`/`B`
shorthand (case-insensitive), such as `10M`, `8B`, or `1.5M`.

- Reuses `BotAutomation`'s browser setup, dashboard sign-in (`GAME_USERNAME` /
  `GAME_PASSWORD`), HTML reads, reload helper, and browser/Playwright cleanup.
  As with PvP, environment variables must already be set; the script does not
  automatically load `.env`. Without a successful automatic login, sign in and
  join the battle in the visible browser within two minutes. `--headless` needs
  working environment credentials and an already accessible battle.
- Reads your `DMG` from `#yourDamageValue`, not leaderboard or monster damage.
  Stops at or above the target, including damage you already dealt. The last
  attack can overshoot the target.
- Closes visible information popups (their `Close` / `×` button) before each
  action. The always-present chat and drawer `✕` buttons are left alone.
- If dead, uses `#usePotionBtn` (`user_heal_potion.php`) and waits for the page
  reload to show higher HP.
- Otherwise, if stamina is below 200, opens the Battle Consumables drawer
  (`#openBattleDrawerBtn`), sets the **Large Stamina Potion** quantity to 1,
  accepts only the `Use 1x Large Stamina Potion?` confirmation, and waits for the
  `use_item.php` success and reload to show higher stamina. It never falls back
  to Small/Full/Adventurer potions and stops when Large potions run out.
- At 200 stamina or more, uses Legendary Slash (`.attack-btn[data-skill-id="-4"]`).
- Stops the entire run if a counter is unreadable, a heal/potion fails, a
  consuming action cannot be confirmed, or Legendary Slash fails 3 times in a
  row. It does not retry consuming clicks, auto-join battles, or claim loot.
  Stop manually with Ctrl+C.
- Waits at least one second between confirmed actions (`--interval`, default 1.2).
- Potion responses are read safely: only the `use_item.php` /
  `user_heal_potion.php` requests are intercepted. The bot fetches the response,
  reads it, and then passes it to the page. The page reload and all other
  traffic are never paused, which avoids Chromium's
  `Network.getResponseBody: No resource with given identifier found` race.
- After confirmed potion success, waits up to 3 seconds for the page's
  automatic reload to start, or reopens the battle URL itself. It does not wait
  for slow ads/scripts to finish loading; it polls the HP/stamina counters
  until they increase, treating missing counters on a partially loaded page as
  "not ready yet" until the action timeout. Potion clicks are never retried.
  Unreadable or missing responses stop the bot.
- Logs each potion stage: drawer, quantity, confirmation, click, request,
  response, reload or reopen, and counter verification.

From VS Code, use the **PvE Boss Bot** launch configuration, which loads `.env`
(edit its `--battle-id` and `--target-damage` arguments first).

## PvP Selectors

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
