# Product decisions and launch map

Agreed with Zubair on September 25, 2026 and updated on September 30. Zubair
defines intended behavior. [#140](https://github.com/zzzubair/clashlens/issues/140)
is the only launch issue and holds the ordered to-do list;
[#141](https://github.com/zzzubair/clashlens/issues/141) holds later ideas and
cleanup. All other issues linked below are closed and kept as detailed
reference; closing them did not mark their work done. This document and the
contracts below hold the detail. Update this map when decisions or status change.

## Launch order

The [go-live runbook](go-live.md) covers importing all supplied lists plus new
arrivals, deploying alerts with tracking, warm-up before Reset and safe stop.

1. **Tracking complete by October 5 at 05:00 UTC, 06:00 UK time.** Real tracking
   targets a Wednesday September 30 start so a full real Legend day is checked
   before the season begins. Plan for **12,500 live-tracked players** within the
   **22,157-tag total known-player pool** from the four supplied lists. Every
   imported tag gets one eligibility check at import. After the October 5
   promotions, known non-Legend players are rechecked once by hand and the
   October 5 list is imported. The automatic Monday check after the 05:00 UTC
   Reset must work by the October 12 Reset; active players can supply that
   check through fresh post-Reset profiles. The two counts are not added
   together. Normalize/deduplicate every source and count supplied,
   confirmed-real and eligible players separately.
2. **Friends testing with real data, about a week.** preview.clashlens.net
   serves the production website and database; the separate preview copy is
   retired. Real Google and Discord sign-in work on that domain. Zubair and
   invited friends use the real product and findings are fixed.
3. **Public launch mid-season, date decided by Zubair.** In order: website on
   clashlens.net with community/private support and clan discovery, then a
   Clash Lens Discord bot (status in the Discord row below), then a one-off
   Google Sheets export.
4. **Expanded history by November 2 at 05:00 UTC at the latest, ideally during
   October.** Protect required detail until the new views are ready and
   verified, even if cleanup is delayed.
5. **Later:** a possible Jev accuracy check of army types. Level-1 army types
   now use fixed rules; private group comparison was brought forward on
   2026-10-03 after player feedback.

The start date does not waive accuracy, delivered alerts, backup/restore proof,
capacity or cost checks. Smaller runs are tests, not a reduced launch population.
Plan approved warm-up before Reset; a cold import at 05:00 does not establish
complete Day 1 coverage. Real traffic, deployment, spending and kept-data
deletion still require their specific approvals.

## Whole-product map

| Area | Agreed behavior and implementation gap | Supporting detail |
| --- | --- | --- |
| Collection and discovery | Keep every confirmed real tag regardless of Town Hall or league. Automatically track eligible Legend I players, without a Start tracking button or public-lookup login. Manual list imports are locally verified using existing database/eligibility functions; no reusable import feature is required for launch. Production discovers untracked battle opponents and Top-200 players, keeping each one due a check until answered with at most 500 waiting checks at once, and re-checks listed Legend II, then Legend III, players for promotion each Monday from 06:00 UTC ([collector polling](collector-polling.md)). Clan players arrive only through lab list imports, which use the same due state; production clan fetching is a follow-up. | [#125](https://github.com/zzzubair/clashlens/issues/125), [manual verification](manual-list-import-validation.md) |
| Clan discovery | Fetch a clan on first encounter and its member list daily. Reuse identities across lists, opponents, user input and clans. Size automatic growth before enabling it; a permanent newcomer waiting list is not the chosen product. | #125, [#128](https://github.com/zzzubair/clashlens/issues/128) |
| Search and player pages | Name search includes currently tracked players or players with recorded history. Other known tags remain directly accessible with an eligibility explanation and any history, without a full current profile. Automatic first lookup and these search/page rules are implemented in source; see [website behavior and checks](../website/README.md). Production rollout remains separate. | #125, [#127](https://github.com/zzzubair/clashlens/issues/127) |
| Accuracy, Reset and rankings | Preserve evidence, honest missing/partial results, one battle across duplicate reports, 05:00 UTC Legend days and 28-day seasons. Public rank is among Clash Lens tracked players. A full real Legend day at 12,500 active players, plus weekly known-player checks, is still unproven. | [Domain contract](domain.md), #128 |
| Player history | Keep daily EOD, gain, loss and EOD difference from the previous day; Day 1 uses 5,000 and Day 28 supplies season-ending trophies. Show the official in-game final rank from Clash of Clans league history as the final rank, and "Not published yet" until it is saved; Clash Lens's own leaderboard position is never shown as the final rank. League history names a Season by the Reset that ended it. Each ended Legend day, in the daily log and a past Season's day table, shows its Reset rank: the player's position on the published Clash Lens leaderboard saved at that day's closing Reset, unknown when absent. A past Season's day table shows EOD change beside battle net and marks End and EOD change provisional until proven; summaries built before `player-season-summary-v2` show them unknown until rebuilt. | [#139](https://github.com/zzzubair/clashlens/issues/139) |
| Season Wrapped | A public page per player, `/players/<tag>/wrapped`, tells a finished Season as a full-screen story that plays itself one slide at a time (pause or hold to stop it; tap, arrow keys or swipe to move): the Season's arc on the Clash Lens board, the official final rank, offense and defense against every other player, and a Legend Persona with a shareable poster built around a ring of the Season's 28 daily results (Copy link and a PNG download). An All numbers view shows every slide as plain cards. It opens only once the official final rank is saved, and until then says it is waiting for it. Attack times and armies show only while the Season's battle detail is kept. League comparisons are worked out from saved Season summaries and kept in memory for at most four Seasons. | [#710](https://github.com/zzzubair/clashlens/issues/710) |
| Army analytics | The Analytics page (Armies and Unit usage) shows attacks BY selected players only, over every completed Legend day of the Season from Day 1; there is no defense or day-range choice. Players are chosen by leaderboard top only (Top 5 to Top 10,000). The Season picker lists the current Season plus finished Seasons with saved summaries, each named by its first and last Legend days, such as "7 Sep – 4 Oct 2026", and the current one as "This Season ·" followed by its dates; On a finished Season, Armies (army types) shows the Season's saved Armies summary for the chosen Top N, with the Legend days it covers ("Days 23, 28 of 28"), and says it is not available when none is saved; Unit usage there counts all tracked players. The Armies table's 3-star rate and Trophies per attack each carry one signed difference from the average over every attack in the selection ("vs Legend avg"), and above it a chart, Usage vs 3-star rate, plots each army's use against its 3-star rate. Historical all-player and final-season Top 100 views must retain individual Clan Castle usage. Current history has all-player unit/quantity/star summaries only. | #139, [Retention contract](history-retention.md) |
| Accounts and groups | Usernames are fixed; display names remain editable. Verified ownership is public, groups private, and membership proves no ownership. Saving a player means adding it to a group: with no groups the Clasher names a first one, with one the player goes there, and with several they choose. An account holds at most 10 groups. Saved players from before moved into a group named "Saved players" where they fit; any that did not fit were kept, not deleted. New tag inputs share discovery rules; players join or leave a group one at a time, at any point after it is created, and Add player first confirms with the game that the tag exists. Each member shows its name next to its tag. Every link checks the player's profile at once, the same check a player page visit starts; a linked player with no Live Leaderboard rank shows the league its newest saved profile names instead, or none while that profile is uncertain. A group of up to 20 players can be compared side by side over 3, 7 or 14 ended Legend days, with the account's own verified players shown alongside and a Trophies gained line chart, one line per player, above the table. Storage is not extended for it: days from a finished season whose daily detail was cleaned up show as history no longer kept, and the page says how many of the chosen days that affects. A one-off Google Sheets export is planned after the website and Discord bot; it is not designed yet. Two-account privacy tests now cover [direct website requests](../website/tests/e2e/account-isolation.spec.ts) and [private API requests](../python/tests/test_private_api_isolation.py). Real-provider completion and deployed privacy verification remain. | [#123](https://github.com/zzzubair/clashlens/issues/123), #127 |
| Website and performance | Preserve desktop controls/detail and usable phone, tablet, older-device and slow-network behavior. #137 improved measured Chromium cases and the current-season Clan Castle toggle. Physical-device/browser breadth and full production load remain unproven. | #127, [#130](https://github.com/zzzubair/clashlens/issues/130) |
| Recovery and retention | Prove seven-day recovery with required raw bytes still available during restore; a backup every 12 hours, a full copy at 00:00 UTC and a delta of it at 12:00 UTC, bounds a restore to about 12 hours of change-log replay. Allow season corrections for seven days, then checked finalization and bounded cleanup. These are separate windows. Raw-response cleanup with its 12-day recovery hold was approved for production on 2026-10-08. Finished processing jobs are deleted automatically 48 hours after they finish. | [#122](https://github.com/zzzubair/clashlens/issues/122), [#129](https://github.com/zzzubair/clashlens/issues/129) |
| Discord and support | Public discussion/feedback, Discord-only private tickets through an existing bot, and a separate private operator-alert channel using an incoming webhook. No custom ticket bot. General support stays Discord-only; the one email exception is privacy@clashlens.net, used only for UK data protection requests (see, delete or object to data), as named on the privacy page. The alert channel and webhook exist and a real test alert was delivered on September 27. A separate Clash Lens Discord bot for Clashers complements the website with four commands, [/help, /link, /alerts and /stats](discord-bot.md). It is built, and its service is installed but off until the [go-live checklist](discord-bot.md#go-live-checklist) is done. Attack alerts are built: a Discord DM soon after Clash Lens saves an attack on a verified player whose alerts are switched on on the website's Discord alerts page. A DM Discord didn't take, whatever the cause (an outage, a rate limit, a timeout), is tried again, waiting longer each time, for up to 2 minutes after its first try, while Discord still stops repeats, so none is sent twice; a try still waiting on Discord then is stopped. After that the page says it wasn't delivered. Attacks saved more than 15 minutes before the bot sees them, such as while it was down, are never sent. Discord refuses a bot's DM to someone who neither added the bot nor shares a server with it (error 50278), so connecting Discord on the website also adds the Clash Lens bot to the Clasher's own Discord. Turning alerts on sends a confirmation DM at once; when Discord refuses a DM the page says so with a Reconnect Discord button, which adds the bot and confirms again. That needs the website's Discord sign-in to use the Clash Lens bot's application. The [Legend day summary](discord-bot.md#legend-day-summary) is built: once each Reset's Daily board is published, one DM per account sums up the Legend day just ended for each verified player whose summary is on (off until turned on, per player, separately from attack alerts), with the numbers, label and Daily board place the player page shows. | [#138](https://github.com/zzzubair/clashlens/issues/138), [#124](https://github.com/zzzubair/clashlens/issues/124) |
| Release and operation | Tracking and public website have separate readiness records. Keep exact revisions, usable data checks, restore/reboot/upgrade evidence, costs and an operating guide. | [#131](https://github.com/zzzubair/clashlens/issues/131) |

The [domain rules](domain.md#identity-and-eligibility) own the agreed eligibility
cadence and evidence requirements. Weekly scheduling and response reuse are
implemented behind a switch; see the
[runtime contract and isolated request measurement](collector-polling.md#weekly-eligibility-switch).
Database validation of the final response-reuse and restart corrections remains
pending. Combined live-player capacity and production scheduling remain
unverified; the September 25 manual-import proof predates this change.
The revised manual commands and their verification limits belong in
[the go-live runbook](go-live.md#practice-evidence-and-limits).

## Capacity and implementation limits

- `bootstrap-population` in `python/src/clashlens/bootstrap.py` accepts at most
  20,000 tags, rejects duplicates within the input and refuses a later new
  import. Zubair chose manual operator imports using the existing database and
  eligibility functions. [Verification](manual-list-import-validation.md) passed
  at 22,157 synthetic tags, including overlaps and interruptions. The old
  command remains unchanged; no reusable import feature is needed for launch.
- [Local development](../README.md#local-development) owns fake-player sizes,
  trial commands and response-workload limits. Measure the actual live-player
  population alongside the 22,157-tag known pool and its weekly eligibility
  work. Prior 12,500-player evidence remains a historical baseline with its
  original revision and workload limits intact.
- For current key allocation, request limits and expansion, see
  [Clash API keys](operating.md#clash-api-keys). At 13,263 active players,
  about 1.2 requests per check every 90 seconds would need about 177
  starts/second before first-time/weekly checks, retries, league-history reads
  and Reset work, so six keys pace checks to about every ~108 seconds. This is
  arithmetic, not measured throughput or a provider-limit guarantee.
- Measure collection, processing, imports, clan growth, disk, database, archive,
  backups and restore load together. Keep swap out of the capacity budget.
  Report known-tag/clan growth and eligibility-check cost as well as active
  players. Expand capacity before promising automatic growth; extra keys alone
  do not establish processing or storage capacity.
- Aim around the existing EUR 50–60/month guide, not a hard cap. Flag an overrun
  with measured rates and six-month storage headroom. No upgrade, subscription
  or narrower retained history has been approved by this checkpoint.

## Supplied lists checked September 25

Zubair supplied these four text files. Counts below come from downloaded file
contents, with whitespace trimmed and tags normalized to uppercase. Source
digests identify the exact bytes inspected; they are SHA-256 file fingerprints.

| Source | Tags | SHA-256 |
| --- | ---: | --- |
| [July 29](https://files.zubairshaik.net/public/clash_players/legend-player-tags-2026-07-29.txt) | 12,370 | `eff0111acfae3e29a8104145b0921bc257ac92e9a7d7518be6ea0c511f3909b4` |
| [August 5](https://files.zubairshaik.net/public/clash_players/legend-player-tags-2026-08-05.txt) | 12,505 | `8faf740100635ef0b518998444fdc745a63914ea1830aed77b73a92cbcc33c67` |
| [September 8](https://files.zubairshaik.net/public/clash_players/legend-player-tags-2026-09-08.txt) | 12,857 | `558979624d7e8475cd536871c62fc3e04298cec23dbfc35fc63e7148d1933e10` |
| [September 22](https://files.zubairshaik.net/public/clash_players/legend-player-tags-2026-09-22.txt) | 13,098 | `e4a6c23a67ffcac758f6eedda24fbccb70ef9039ead093e313472444ca8ec83a` |

- 50,830 source rows contain **22,157 unique tags**; combining the files removes
  28,673 repeated entries. Each individual file has no duplicates or blank rows.
- Older lists add 9,059 tags absent from the September 22 list. Keep their tags
  and check present eligibility instead of discarding them because of list age.
- All tags match the current tag-character rule after decoding. July 29 has an
  invisible encoding header which the current importer would treat as part of
  its first tag. Accept or remove that header before validation.
- The normalized combined file sorts tags, uses one tag per line with a final
  newline and no encoding header. Its fingerprint is
  `5e4054acbeb67099641310f59761262b14184be9c669e050d3a6dc20d1de3b6c`.
  Rebuild it from these sources rather than relying on a temporary local copy.
- This was a file-content check only. No tags were imported into Clash Lens,
  and real-player existence or current Legend I eligibility was not checked.
  Source lists and combined tag contents are not stored in this repository.

The later [manual-import verification](manual-list-import-validation.md) used
synthetic players, not these real tags. It proved the operator procedure and
existing eligibility processing locally; live import and capacity are pending.

## Evidence and status corrections

- #120 provider choice and #121 storage wiring are closed. #126 was delivered
  by #135 and remains closed. Its unit/quantity format and unknown-ID recovery
  evidence are in [issue-126-validation.md](issue-126-validation.md); the newly
  agreed history requirements are #139. Old requests for retained destruction
  and relationships are not proof those fields were delivered.
- #136 fixed usernames. #137 merged as `8107609` and its PR records preview
  deployment on September 25, with main production unchanged. The saved army
  capture is still September 22 data; it does not grow daily. Preview has five
  existing Python-file differences from main, so it is not an exact assembled
  main release. See [website/README.md](../website/README.md) and the PR evidence.
- #137 records remaining mobile army-breakdown overflow, heavy-view stalls and
  untested physical devices/Safari/Firefox. These belong in #127/#130 checks;
  no general scrolling improvement or production-load proof is claimed.
- The September 25 source review found #132 findings 4 and 15 no longer present:
  Refresh uses the configured-origin helper and `player.currentDay!` assertions
  are absent. The other findings need scoped follow-up, not automatic severity
  acceptance. `dev` is 1,553 lines, the domain-processing database test 1,668,
  and the Python-client website test 1,516; report rather than grow those files.
- Earlier read-only production observation at September 25 17:33 UTC found zero
  active players, a 15,292,095-byte database and 22 successful change-log uploads
  with zero recorded failures. The backup timer was active, with three listed
  backups. This proves neither a seven-day restore nor full-load readiness.
- The initial documentation checkpoint inspected source/docs/GitHub without
  runtime work. Later manual-import verification ran isolated database checks
  and 21 existing tests; see the linked evidence. No real API collection, live
  import, restore drill or deployment was run. Earlier validation documents
  retain their original dates, revisions and limitations.

## Open decisions and inputs

- The initial four list locations and their 22,157 distinct tags are confirmed
  above. Any new list before tracking starts and the October 5 list remain
  future inputs.
- Actual confirmed-real/eligible counts against the 12,500 active planning target,
  needed key count, measured growth capacity and cost. Prove the weekly Monday
  eligibility pass and reuse of that week's result across repeat inputs and
  daily clan checks. The 22,157 known count is not a measured active count.
- Added storage for both historical populations and Clan Castle units, proof
  that restores fit the [raw-expiry allowance](history-retention.md#implemented-raw-expiry-and-required-recovery-protection),
  and the revised six-month projection.
- Discord server/invite/channel identifiers, ticket provider/plan, permissions,
  transcript retention and support staffing. Alert thresholds, including
  job/upload stalls and missed Reset publication, are defined in
  [alert conditions](alerts.md).
- [#61](https://github.com/zzzubair/clashlens/issues/61) group comparison was
  brought forward without extending storage; see the accounts row above for
  how cleaned-up days are shown. Compact history still does not retain all
  daily destruction/star data, so do not promise full 14-day cross-season
  detail or extend storage silently.
- Level-1 army types now ship with fixed rules and no AI, keeping Other and
  Unreadable in every total; [Army types](domain.md#army-types) owns the rules.
  Jev remains only a possible later accuracy check of those types; no
  integration or paid trial is approved. Full compositions are not permanent
  current history.

## Acceptance to carry into implementation

Follow #140 for order. The closed supporting issues retain these acceptance
details and their historical evidence:

- Imports: more than 22,000 tags; duplicates within/across lists and other
  sources; concurrent imports; retry after interruption; new arrivals during
  collection. Each real tag keeps one identity and its history, and existing
  collection is not restarted. Report unique/new/existing/eligible/unresolved
  counts without publishing source lists.
- Eligibility: malformed and nonexistent tags differ from temporary failures.
  Recognized entry/exit changes collection and ranking; missing/unknown tier
  evidence preserves the last confirmed state. Re-entry reuses the same player.
  New tags receive an immediate initial check. Known players are rechecked
  every Monday after the 05:00 UTC Reset; repeated lists/visits/clan scans reuse
  that week's result. A Sunday check does not replace Monday's post-Reset check.
  A new tag first checked after Monday Reset needs no duplicate weekly check.
  Verify those boundaries, interrupted work and bounded retries.
  Earlier days for a late arrival remain missing rather than invented.
- Discovery and search: anonymous exact-tag visits begin automatically with
  useful progress/failure/retry. Name results contain tracked/historical players
  only. Non-Legend-I direct pages show explanation/history. Daily clan scans and
  clan moves add new players without duplicates or starving normal collection.
- Trophy history: Day 1 EOD 5,050 means +50; Day 2 EOD 4,950 means -100. Check
  missing previous EOD, late arrival, boundary adjustments and Day 28. Official
  rank must not replace unknown Clash Lens rank or determine final Top 100.
- Army history: a player entering final Top 100 contributes their recorded
  earlier-season battles. All-player and Top 100 samples differ correctly;
  regular/individual Clan Castle and BY/AGAINST counts retain their denominators.
  Renaming an unknown unit after raw/detail retirement preserves usage/outcomes.
- Cleanup/recovery: seven-day timing alone cannot bypass pending work or absent
  summaries. Interrupted/repeated cleanup preserves dependencies. Restore the
  oldest promised point and both sides of physical expiry with required raw
  references readable, including time to finish recovery.
- Website/accounts: both real providers, fixed usernames/editable display
  names, private groups, public ownership disclosure, shared URLs,
  keyboard/no-JavaScript operation and honest empty/partial/failure states.
  Until the Sheets export is built, export requests enqueue nothing. Check
  phones/tablets/older devices and slow connections while collection runs;
  preserve desktop controls and detail.
- Support: two test members cannot read one another's ticket or transcript;
  support can respond; ordinary members cannot see operator alerts. Test direct
  links and signed-out website entry. A ticket does not itself prove ownership.
- Operations: delivered failure/recovery alerts with no unchanged-message flood,
  alert-delivery failure handling, restart/reboot, upgrade and isolated recovery
  from a failed upgrade. Distinguish running processes from readable player data.

Record exact revisions and measured limits. Do not turn a checked documentation
entry into a claim that the corresponding runtime work passed.
