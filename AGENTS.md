# Clash Lens

Clash Lens tracks Clash of Clans Legend League data so players can see how they and others are really doing.

## About me

I'm Zubair. I own this product. I can follow Python and TypeScript, I can't read Go, and I don't know most engineering jargon. Every line here was written by agents like you. I decide, you build, and you explain it so I can judge it.

## How to talk to me

- Plain English. Define every technical term or abbreviation the first time you use it, in the same sentence—even in findings and proposed requirements.
- Before sending any reply, scan for unexplained jargon, including in status updates and review findings. Replace internal labels with plain descriptions of the behavior or result, such as "checks on this exact version of the code" for "exact-head checks".
- Answer first, detail after. If you need a decision from me, put that in the first line.
- Options: max three, tell me which one you'd pick and why, and what I lose with each. Don't hand me a list and make me choose blind.
- Numbers, not adjectives. "Deletes 4,200 lines", not "simplifies a lot".
- If something breaks, tell me what broke, what you tried, and what you need from me. If the same fix fails twice, don't try it a third time. Change approach or stop and ask. If I've told you to run unattended, don't stop, but write down each attempt and why it failed so I can read the trail when I'm back.
- Don't tell me it works because a command exited 0. Tell me what you ran, what you saw, and what you didn't check.

## Who drives

I do.

- Agreeing with a plan in chat is not me telling you to build it. Wait for "do it" or something like it.
- Once I say go, finish that piece and its checks. Don't stop halfway to ask if you should continue.
- Stay inside what I asked for. If you spot something else that should change, put it in your report. Don't fix it.
- Ask me before you: merge a PR, deploy, restart, stop or reconfigure production, retry failed work by hand, accept a job that failed for good, change spending, start tracking or anything public, delete data, delete files you didn't create this session, add a dependency, add a new script or tool, or touch anything under `deploy/`. An explicit approval I already gave for that exact disclosed scope in Infinitary chat or verified Bot Chat (`infinitary-card-relay`) satisfies "ask me before" without asking a second time (still stop if extra undisclosed PRs, migrations, or restarts appear).
- Don't add rules to this file. Suggest them to me.

## Product words

Use these exactly.

- **Clash Lens**: the product's name, always two words wherever readers see it, never "ClashLens".
- **Clasher** or **user**: the player using Clash Lens.
- **Legend day**: 05:00 UTC to 05:00 UTC the next day.
- **Reset**: the Legend day boundary at 05:00 UTC.
- **EOD**: trophy count at the end of a Legend day.
- **EOS**: trophy count at the end of a Season, the EOD of its last Legend day.
- **Season**: exactly 28 Legend days.
- **Tournament**: a ranked competition period. Weekly in other Ranked Leagues, 28 Legend days in Legend I.
- **Crew**: an invite-only group of up to 100 Legend League accounts, owned by Clash Lens accounts, with shared boards. Separate from Watchlists.
- **Watchlist**: a private list of up to 20 players one Clash Lens account compares side by side; an account has at most 10.
- **Default player**: the verified player, chosen on the website, that the Discord bot's /stats uses when no player is named.
- **Projected place**: the one estimated rank the Legend day card shows for the next Reset. It is the middle result of 200 imagined finishes of the day, worked out from each player's recent form, today's battles and the last 7 days' finishes, and always falls inside the Next Reset range.
- **Likely range**: the places around the Projected place that about 8 in 10 players finish inside, which narrows as battles finish and always stays inside the Next Reset range.
- **Legends-wide average day**: what a finished Legend day this Season came to for an average Legend I player (attack trophies, defense trophies and net), leaving out days without a battle or not saved as Complete.
- **Field meta movers**: the army types and troops whose share of the Top 10,000's attacks changed most between the newest 3 or 7 counted Legend days and the same number before them.
- **Rank band**: players grouped by place on one Daily board, such as places 201 to 500, so a player can be compared with the group near them and no single player.
- **Review queue**: a player's own finished attacks picked by plain filters, near triples, low stars or one army's misses, without saying why an attack missed.
- **Equipment-pair watch**: how often the Top 10,000's heroes attacked with each two pieces of equipment over the newest 3 or 7 counted Legend days, with those attacks' results and the change in use from the same number of days before.
- **Castle-and-siege toolbox**: the attackers' own Clan Castle troops together with the siege machine of the same attack, with how often the Top 10,000 or one player carried each and those attacks' results.
- **Variant**: a split of an army type by the hero equipment its attacks used, from a hand-kept list (for example Revenge Hydra), with an army matching none in its type's Other.
- **Alert picture**: the picture of a player's Legend day so far, at the bottom of each Discord attack alert and in /stats, light unless the Clasher turns on Dark picture.
- **Tomorrow's incoming armies**: the army types that attacked players near a Clasher's Projected place on the newest counted Legend day (plus or minus 100 places in the Top 200, plus or minus 200 places below, lightly smoothed toward the league average), or near everyone on a Season's last Legend day.

## Technical words

These are what the words in this repo mean. Use the plain version when you talk to me.

- **Collector**: the program that calls the official Clash of Clans API on a loop and saves what comes back.
- **Raw response**: the exact bytes the API returned, saved as proof. Everything else is calculated from these.
- **Spool**: the folder on disk where the collector saves each raw response before anything else happens to it.
- **Archive**: long-term storage for raw responses. Currently Scaleway.
- **Worker**: the Python program that turns raw responses into player, battle and leaderboard records.
- **Job**: one unit of work for the worker. Usually "process this one response".
- **Lease**: a time limit a worker gets on a job. Run over it and another worker can take the job.
- **Migration**: a numbered SQL file under `deploy/migrations` that changes the database shape.
- **Index**: an extra lookup list in the database that helps it find matching records without reading every row.
- **Fixture**: a fake version of an outside service (Clash API, Google login, storage) that runs locally so nothing needs real credentials.
- **Trial**: a timed run of the whole system against fake players to see if it keeps up.
- **InstaBox machine**: a throwaway cloud computer, rented from InstaBox for one test run or one website check, that is deleted when it ends.
- **Reconciliation**: working out a player's real daily result when their battles and profile snapshots don't line up.
- **Webhook**: a secret Discord URL the alert check posts messages to.
- **Quadlet**: Podman's text-file way of running a container as a system service.
- **Provider-outage pause**: a shared wait for all API keys after the Clash API keeps failing, with occasional test requests until it answers again.
- **Season rule**: a start of 5,000 on a Season's Day 1, or on any Legend day a Legend I player begins at 5,000 before their first Legend battle of the Season or since their latest promotion into Legend I, or at a mid-Season Monday Reset to a player promoted into Legend I there, taken from the game's rule that every Legend I player starts a Season there, used when the Reset reading can't give the start itself.
- **Boundary settlement**: whether a Reset's trophy count is proven to include the previous day's automatic defense loss; until then it is provisional.
- **Promotion list**: Legend II and III players saved so the Monday re-check can find the ones promoted into Legend I.
- **League group**: up to 100 Legend II or Legend III players the game ranks against each other for one week, Monday Reset to Monday Reset, found through one member's profile.
- **Group read**: one request for a League group's standings, saved as a light record of when, which member asked and where the raw response is archived.
- **Standings change**: a League group member's trophies, wins, losses, place and whether another member has the same trophies, from one Group read, saved only when they differ from that member's last saved ones.
- **Group final table**: each member's final place, trophies, name and clan in a League group once its week has ended.
- **Monday comparison**: each Monday, a player's new league as their Group final table, their own profile and the Monday re-check each say it, side by side, to show whether the groups could decide promotions.
- **Group finding**: each week from 18:00 UTC Monday, reading Legend II and III players' profiles, last week's group members first, to learn every League group's tag, skipping every member of a group already found, until no player is left or after 75,000 reads.
- **Unsettled loss**: the previous day's automatic defense loss that a Reset reading was taken before the game applied, so the next day starts from the reading less it.
- **Season repair**: the one operator command that recalculates a Season's saved days, Daily boards and Season summaries under the current rules, with a before-and-after receipt.
- **Board deadline**: 05:30 UTC, when a Reset's Daily board publishes without at most 50 players whose day result is still unfinished, and 06:00 UTC, when it publishes without every one still unfinished; each is shown as unavailable until their day saves and the board is rebuilt with them.
- **Overlay link**: the private web address a Clasher pastes into OBS as a browser source to show their overlay; making a new one retires the old one for good.
- **First Legend day**: a player's first Legend day of the Season (Day 1, a promoted player's Monday, or the first day a player sitting at 5,000 plays), whose automatic defense loss counts only attacks less defenses, or, with fewer attacks than defenses, only what a reading shows.
- **Stale reading**: a profile reading equal to the player's total just before one of their battles, read at most 40 minutes after that battle (so a battle it lacks, reported up to 13 minutes before that one, can be up to about 53 minutes old), because the profile lags its battle log; set aside only when nothing else fits, it neither confirms nor contradicts the day.
- **Unproven day**: an ended Legend day whose calculation is finished and that no reading contradicts, but that no reading from its end Reset on has proven yet (Partial with only `end_reading_unverified`); the Daily board shows its calculated end, marked uncertain.
- **Reset total**: a player's trophies at exactly 05:00:00 UTC at a Reset, before the automatic defense loss, the number the Daily board ranks by; each ended day result stores its own, proven by the first run of readings from the Reset on that proves it, which later readings cannot take back.
- **Settled day**: an ended Legend day whose newest result is Complete, with its Reset total proven and its automatic defense loss confirmed or not applicable; no reading taken an hour or more after its end Reset recalculates it, only its battles, the next day's start, an official total, the Weekly league record or a repair.
- **Weekly league record**: one saved answer per player per week, Monday Reset to Monday Reset, saying Legend I, below Legend I or league unknown, with the evidence that decided it; Legend days, Daily board members, tracking and the Live board follow it.
- **Missing-player pause**: when the latest profile check says "not found" after at least 30 days without a successful profile, one daily check replaces ordinary, Reset, weekly and discovery checks until a profile succeeds, without changing the Weekly league record.
- **Unnamed army**: the armies in Other that share the same two largest attacking troops, added up so the alert check can say when one is popular enough to need a name.
- **Rank history**: the worker's daily summary of each player's last 30 Legend days (trophies per attack and defense, attacks used and when, finishes and army switches) that the Projected place and Likely range are worked out from.
- **Operations runbook**: the private step-by-step guide to running production (deploys, alerts, backups and restores, importing player lists), kept outside this repo and given to agents with their instructions.

If you introduce a new term, add it here in the same PR. One plain sentence.

## How to build

- Brand work follows [brand/README.md](brand/README.md). In brand and tracking design, decide implementation details yourself, but ask me before a change Clashers can see or one that could lose data.
- Smallest change that does the job. Reuse what's there. No abstractions for things that don't exist yet.
- Delete before you add. Any PR adding more than 300 lines says what it deletes, or why nothing can go.
- No new scripts, harnesses or checkers without asking me. There are already too many.
- A file over 1,500 lines, tests included, is something you report, not somewhere you add more.
- Check line counts before editing source or test files. If a target is over 1,500 lines, report its path and count and propose a way to make the change without growing it.
- Use `gh` for issues, PRs and checks.
- Phones first: design each screen at 390 px wide first, with tap targets of 44 px or more. Phones and iPads use the bottom tab bar; only mouse-driven desktops get the top bar.
- Keep the UI compact: almost no paragraphs, short labels, few badges, primary actions up front, a visible one-step Back, and account settings kept apart from features.

## Testing
- Any change to calculations, jobs, boards or the Reset ships with an end-to-end test: the real worker against a real PostgreSQL, from saved game data to a published board. It must fail on the old code; unit tests alone are not enough.
- Check a board against the game's own top 200 of every location the collector saves (`game_ranking_pulls`), never against the global top 200 alone.

## Running Clash Lens

- Feedback from real players weighs heavily in what gets built and changed.
- Tracking stays in-house. Past Season finishes come from ClashKing's public API and are always credited to ClashKing.
- Discord: production alerts go only to the private #ops-alerts channel; leave #ops-alerts and #moderator-only as they are. Chat channels go in the COMMUNITY category. Read the server's feedback only when I ask. When I tag the support bot with a request, reply there with a real, near deploy time.
- Change backup retention only after a restore rehearsal at real size.

## Reporting

End every piece of work with:

1. What changed, one paragraph, plain words.
2. What you ran and what you saw.
3. What you didn't check.
4. Anything out of scope I should know about.
5. What you need me to decide, if anything.

For failed, skipped, blocked or unrun checks, name the behavior left unverified and why. Keep unresolved failures visible even when narrower checks pass; distinguish reading code from running it.

Short. I'll ask if I want more.

Default to 2–4 short sentences or at most 3 short bullets, under 80 words. Cover the five reporting points together and link detailed evidence when needed. Expand when I ask for detail or need it to decide.

## The server

One Fedora box. 8 cores, 16 threads, 16 GiB RAM, 8 GiB swap, roughly 1 TiB NVMe. Swap is not a budget. Before you add anything that grows forever, tell me how fast and how big. If a requirement costs too much to keep, say so instead of keeping it quietly. Don't weaken data integrity or delete kept data without agreeing it with me first.

## What counts as true

[VISION.md](VISION.md) says what Clash Lens is for and what it refuses. When it settles a design or scope choice, decide from it instead of asking me. It never replaces the ask-first list above.

I define what the product should do. Code and tests show what got built, not what has to stay. Open GitHub issues record what we agreed. When code and issues disagree, tell me. Don't pick one silently.

Add no new markdown docs without asking me. The code and tests are the record of what the product does; agreed work not built yet goes in a GitHub issue. Other docs only steer.
