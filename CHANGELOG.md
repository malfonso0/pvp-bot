# Changelog

All notable changes to this project will be documented in this file.

The format is based on Keep a Changelog.

## [Unreleased]

- PvE `--battle-id` now accepts comma-separated IDs to fight bosses in order with the same damage target per boss.
- Fixed PvE potion reloads racing response-body reads and stopping the bot with Chromium's `Network.getResponseBody` error; consuming clicks are still not retried.
- PvE boss target damage accepts `M` (million) and `B` (billion) shorthand, including decimal values such as `1.5M`.
- Added `pve_bot.py` for target-damage boss battles (`--battle-id`, `--target-damage`): Legendary Slash, heal potion on death, exactly one Large Stamina Potion from the Battle Consumables drawer when stamina is below 200, popup dismissal, and confirmed-action stopping. Added a `PvE Boss Bot` VS Code launch configuration.
- Reused PvP browser/login/page helpers for PvE; login now accepts an optional destination while preserving the default PvP flow.
- Fixed stale skill-button handles during modal DOM replacement by using skill-ID-based live locators, with logged retries if buttons disappear during selection.
- Stop the Playwright driver during browser cleanup to prevent unclosed subprocess/pipe errors on Windows.
- Changed match-mode CLI behavior to use `--autoplay` for autoplay mode; bot-play is now the default when the flag is not provided.
- Updated examples and debug launch configuration to reflect the new default bot-play + optional `--autoplay` flow.
- Added bot-play runtime mode controls with strategy and skill filtering flags: `--strategy` and `--allowed-buttons`.
- Added skill-selection pipeline for live matches, including skill metadata parsing and allowed-button filtering (with `Slash` always allowed).
- Added balanced skill strategy tracking/rotation and a `custom` placeholder strategy that currently delegates to balanced behavior.
- Added match state handling for fast-enemy mode (`#fastEnemyBtn`) and active turn-based attack flow (`#attackBtn`, `button.skillCard`).
- Added VS Code debug launch defaults for bot-play usage (`envFile` and bot-play args in `.vscode/launch.json`).
- Updated README CLI examples to use `--allowed-buttons`.
- Clarified match behavior differences between `--bot-play` (fast enemy) and non-bot mode (autoplay).
- Expanded README selector docs with bot-play selectors (`#fastEnemyBtn`, `#attackBtn`, `button.skillCard`).
- Marked skill-based automated play achievements support as implemented in roadmap section.

## [2026-06-30]

### Added
- Switched CLI headless mode input from positional `true` to `--headless` flag.
- Game-specific documentation for Demonic Scans PvP flow.
- Selector reference section for current automation targets.
- Troubleshooting guidance for login, tokens, matchmaking, and match-status detection.

### Changed

- Rewrote README to match current `pvp_bot.py` behavior.
- Updated setup instructions to use project-based install (`pip install -e .`) and Playwright browser install.
- Documented the current state-machine loop used by automation.
