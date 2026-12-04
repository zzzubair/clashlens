# Start tracking from supplied lists

## Before launch

Use one operator session on rogue. Keep player lists and import records private
and outside Git. Use the manual import and verify eligibility from the game.
Keep the fake service stack off rogue.

Before starting tracking, verify that the system can handle the intended
workload, that a backup can be restored, and that a small sample of players
matches the game. Prepare files only while those checks are outstanding.

Record the installed and approved versions of the code. Stop on local changes,
a failed preparation check, or a missing database prerequisite. Keep the
preparation records and get approval for a release that supplies any missing
database requirement. Keep deployment secrets private and verify the file
that holds the Discord alert URL without displaying its contents. Keep global
rankings at the approved setting.

## Import

Use every expected source, including the supplied additional list. Validate
and deduplicate tags, and record each source's count and a fingerprint of its
exact contents. Check against the recorded source fingerprints and counts
before writing, and report the unique additions separately.

Get Zubair's approval for the exact release, service interruption, import count,
real game requests and alert deployment. Run only the database for the initial
import. A later import during collection can queue real requests as soon as the
database saves it, so get approval for those requests too.

Save each import all at once, keep existing player identities and history,
reuse valid checks from the same week, and queue checks in batches.

If you abandon the launch before the import saves, roll back the import,
discarding all changes from that attempt. After it saves, keep the imported
rows and receipts and leave collection stopped. For an approved later import,
keep healthy collection running and use a fresh private folder for the receipt.
Import and report on the same supplied tags.

## Start tracking and check coverage

Confirm the import receipt and get Zubair's go-ahead for the staged release.
Start the alert schedule with real collection. If startup fails, use the
approved shutdown and keep the usual Reset, release and database checks in place.

Use a read-only report to count confirmed players, eligibility, failures and
pending checks separately. Keep incomplete or conflicting evidence pending
and keep tags and profile replies private. A newer refresh must leave an
unresolved Reset check visible.

Account for every tag and resolve every initial check before calling warm-up
complete. Verify that all intended Legend players are active with fresh
profile and battle data and a processed league history reply. Resolve
outstanding failures, check freshness before and after Reset and compare
with the game before claiming a complete Legend day. If warm-up misses Reset,
report partial coverage and choose a later day. Leave earlier battles unknown
for late arrivals.

## Check alerts

Get approval for any brief test interruption outside Reset work and prepare
to restore the affected service immediately. Observe the scheduled check and
confirm that Discord receives one problem alert and one recovery alert, with
no repeats while the problem is unchanged.

## Stop safely

Include a full stop in the launch approval so collection and alerts stay off
after reboot. Shut down a failed release and keep backups, stored data,
database changes and import evidence. Get approval before changing production
services outside the plan or restarting real collection. Follow the separate
[recovery procedure](deployment.md#restore-into-a-separate-database) and get
approval before restoring a database or running older code against an updated
database.
