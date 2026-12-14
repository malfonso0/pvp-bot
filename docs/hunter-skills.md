# Hunter skill cost and effect reference

Collected on **2026-12-14** from the authenticated
[skill tree](https://demonicscans.org/class_skill_tree.php),
[PvP lobby](https://demonicscans.org/pvp.php), and the skill definitions returned
by an existing match's state endpoint. No new battles, attacks, upgrades, or
strategy changes were requested by the collector.

The tree contains **8/8 owned nodes**, all at their displayed maximum level.
Its base class is **Hunter**, but its advanced nodes identify themselves as
**Archer**, with **Focus** as their resource. Slash and Power Slash are additional
basic attacks available in the PvP skill list.

## PvP table

These are **listed effects, not measured damage**. "Unknown" means the inspected
sources did not specify the value; it does not mean zero. The
[CSV table](hunter-skills.csv) preserves full effect text, displayed tree costs,
IDs, sources, and unresolved fields for later analysis.

| Skill | PvP token cost / gain | Focus requirement or cost | Listed damage and side effects |
| --- | --- | --- | --- |
| Slash | Costs 0; gains 3 | No explicit cost exposed | Basic attack; baseline for subsequent damage comparisons. No damage multiplier exposed in inspected metadata. |
| Power Slash | Costs 9; gain unknown | No explicit cost exposed | Attack. Damage multiplier and additional effects remain unknown. |
| Back Stab (2/2) | Costs 3; gain unknown | No explicit cost exposed | 4x normal PvP exchange damage. Ignores 32% defense, doubled against poisoned targets (64%). Ignores shields, taunt, and protected backline targeting. |
| Killer Instinct (2/2) | Costs 5; gain unknown | No explicit cost exposed | 6x normal PvP exchange damage. If it crits, gains +100% crit damage, or +150% against a poisoned target. |
| Poisoner's Instinct (2/2) | No active cost specified | Not specified | On-hit passive: 10% poison chance for 3 full turns. Poison deals 1% of target max HP on their turn and reduces healing received by 50%. Poison pets/equipment can increase application chance. Not in the active-skill list. |
| Perfect Focus (1/1) | No direct token cost | All skills grant 25 Focus; at 100, next skill consumes Focus | That next skill deals +35% final damage and receives no retaliation. Exact gain/consume ordering is unverified. |
| Poison Bloom (1/1) | Costs 12; gain unknown | Explicit cost 0; full Focus not required | 16x normal PvP damage to target; poisons the entire enemy team for 1 turn. |
| Deadeye Release (1/1) | Costs 8; gain unknown | Explicit cost 0; full Focus not required | 12x normal PvP damage. Gains Focus / 5 as crit rate and Focus% as crit damage for this attack. |
| Black Sky Volley (1/1) | Costs 15; gain unknown | Explicit cost 0; full Focus not required | 20x normal PvP damage; arrow rain hits every enemy for 3 turns including cast turn. Each tick deals 1x normal PvP damage, increased by 50% against poisoned targets. |
| Piercing Starshot (1/1) | Costs 15; gain unknown | Requires and consumes 100 Focus | 24x normal damage in solo or 20x in party. Ignores shields. +35% crit rate, +60% crit damage; another +40% crit damage against poisoned targets. |
| Hunter class passive | Not specified | Not specified | Exact core-node text: "-30% Defense + 20% crit damage". |

## Cost interpretation and source caveats

- **PvP tokens are not matchmaking-entry tokens.** These costs are the in-battle
  attack currency. Slash's listed gain is 3 of those tokens.
- **Do not substitute MP/ST for PvP token costs.** The tree's `20 MP` costs for
  Back Stab and Killer Instinct are **PvE costs**, not PvP costs; their PvP
  token costs are 3 and 5, respectively. Their separate ST and stamina-damage
  figures are also retained in the CSV without assuming they apply to PvP.
  Poisoner's Instinct shows `0 MP - 0 ST - +3000000 stamina dmg`.
- Back Stab's Effect 1 combines PvP and PvE text. The rendered PvE clause is
  `Deals 4000000 and penetrates defense by @effect_rate@.` The page replaces
  only the first occurrence of that placeholder; its raw rate is `0.32`.
  The CSV preserves the unresolved rendered text rather than silently fixing it.
- The raw rate `0.06` for Killer Instinct is not explained by its displayed
  description. It is not recorded as an extra 6% crit chance.
- The PvE `20 MP` costs for Back Stab and Killer Instinct were clarified by the
  user; do not treat them as in-battle PvP resource consumption.
- An advanced skill's explicit Focus cost of 0 does **not** prevent the
  Perfect Focus passive from consuming full Focus. Whether Focus is gained
  before or after a skill's calculation, and how Starshot interacts with that
  passive, must be observed. Do not assume two separate 100-Focus deductions.
- Runtime advanced IDs use `adv:21` through `adv:24`; the tree uses
  `adv-21` through `adv-24`. The CSV uses runtime IDs and notes the mapping.
- Existing-match metadata agrees with all eight active-skill token costs. It
  reports token cost multiplier 1 and free-token chance 0 for that inspected
  loadout. Treat those as observations, not universal constants.

## Battle validation still needed

No controlled damage measurements have been performed. Start with Slash, then
compare skills against similar opponent states. Record solo/party, match and
turn, attacker level/attack/crit stats, target level/max HP/remaining HP/defense,
tokens and Focus before/after, poison/shields/buffs, crit outcome, direct damage,
each poison/rain tick, and retaliation. Preserve any damage-formula details the
game exposes, including turn and match-pacing multipliers.

Measure HP lost separately from reported damage to identify overkill. Separate
initial hits, delayed damage, and passive benefits before computing effective
damage per token or evaluating a smart strategy. Repeated trials are needed
for crits and poison; listed multipliers alone are not a validated ranking.
