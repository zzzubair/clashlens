# Architecture

Clash Lens is one product in one repository with explicit runtime boundaries.
This document describes those durable boundaries; it is not a product roadmap
or a record of current implementation status.

The code, migrations, fixtures, and tests show implemented behavior. Zubair
defines product behavior, and open GitHub issues record agreed requirements.
[`domain.md`](domain.md) defines game meanings and evidence rules. The
deployment runbook defines host operations. Report disagreements between
requirements, documentation, and code rather than silently choosing one.
The [dated product map](product-status.md) links agreed changes to their current
implementation gaps and launch issues.

## Runtime ownership

### Python collector

The single Python asyncio collector owns official API transport: scheduling,
key-rate limiting, retries, and request/response handling. It hashes and writes
each retained response to the bounded local spool, records the observation
metadata and durable processing handoff, and starts the separate uploads process
that copies the raw body to the immutable archive. The [collection and storage rules](collector-polling.md#spool-archive-and-rate-enforcement)
determine which responses are retained. The collector must not interpret battle
meaning, reconcile ranked days, infer shields or automatic defenses, decode
armies, or calculate product analytics; the Python worker owns that interpretation.

### Python application

Python owns interpretation of durable observations and all product-domain
behavior: canonical battles, ranked days, classifications, snapshots,
analytics, accounts, integrations, and the private service API. It also owns
replay of archived evidence with explicit parser and rule versions. Replay
never calls the official API or changes the original observation.

The private API and background workers may run as separate processes from the
same Python codebase. A worker or integration failure must not take the API
offline. Player-token verification runs in the private API and the
maintainer-only Discord recovery command.

### TypeScript website and browser

The TypeScript backend owns browser sessions, provider login, and
presentation-oriented calls to the private Python API. Logout records a SHA-256
fingerprint of that login cookie through the private API, and the backend asks
the API before trusting any login cookie, so a copied cookie stops working once
its login logs out. A login cookie lasts 30 days, and a signed-in visit at
least an hour after the cookie was issued replaces it with a fresh 30-day
cookie for the same login, once the API confirms that login is still valid.
The fresh cookie carries the fingerprint of the cookie that started the login
and when that login signed in, so logging out ends every copy of that login.
The API keeps each fingerprint for 31 days, one day past the cookie's own
lifetime. Removing a sign-in connection records when it was removed, also for
31 days, and the check then refuses every login signed in through that
connection at or before that millisecond, however recently its cookie was
renewed, on every browser. A login cookie records when it was issued to the
millisecond, taken after the provider confirms the sign-in, so a fresh login is
accepted even in the same second as the removal; cookies from before that field
count from the start of their second. The backend sends the login's sign-in
time, the first cookie's issue time, with each check for this, so the website
and the API must be deployed together. The browser talks only to that backend,
apart from optional visitor counts sent to PostHog only after the visitor
accepts ([deployment](deployment.md#production-configuration)); no server sends
anything to PostHog. Neither the browser nor TypeScript may access PostgreSQL or
the raw archive directly, or reimplement Python-owned domain calculations,
confidence rules, rankings, or cohort membership.

Integrations needing Clash Lens data use the private API rather than reading
the database or archive. The one exception is the Clash Lens Discord bot
([`python/src/bot`](../python/src/bot)): it reads the database directly by
running the private API's own read code with its own database login, so its
numbers match the website. That login (migration 0146) may read only the
tables the bot's code reads and write only its two delivery logs. Settings such as the default player, attack
alerts and the Legend day summary are saved through the website. The bot's
only writes are its two delivery logs: the attack alert log
(`discord_attack_alert_deliveries`, migration 0108), which records each alert
DM, and the confirmation DM sent when alerts go on, before it is first sent;
and the Legend day summary log (`discord_day_summary_deliveries`, migration
0111), one row per account and Reset, written before that day's summary is
first sent, so no summary is sent twice. Every try sends the same Discord
nonce, which Discord checks for repeats for a few minutes. A DM Discord did
not take, whatever the cause (a 5xx or 429 answer, a network error, a
timeout, an answer cut off), is tried again only within 2 minutes of its
first try, when it was recorded. Each try, with any wait for Discord, is
cut off at that limit, and a try that could only start after it is not
made; the DM is then recorded as not delivered. Refusals are
never tried again. So no DM Discord took is sent twice. The bot reads new
defenses only through migration 0108's `clashlens_discord_attack_alerts_due`
function, never the battle tables. Summaries read each player's day with the
player page's own read, and only after the Reset's Daily board is published;
their own loop sends them beside the attack alert loop, so a slow summary
never holds up an alert. Attack alerts and summaries run whenever the bot runs.
The agreed Discord setup also uses a private incoming webhook for operator
alerts and an existing ticket bot for support; neither needs the product
database or archive. Isolate future integrations only where availability or
measured resource use requires it.

### Armies

Saved armies keep the game's raw unit ids and quantities. Unit names are
resolved when a page shows them, never by decoding saved armies again. Army
classification runs in its own workers and queue. Today army redecodes are
their own kind of job but still share the worker's derived threads (below).

## Durable seams

The collector and worker coordinate through PostgreSQL observation metadata and
durable queues, not through in-process calls. A response is not eligible for
worker processing until its untouched bytes and observation metadata are
durable. The handoff is idempotent: retries and process restarts must not create
duplicate observations or derived records.

Python is the single owner of domain interpretation. Other runtimes may pass
validated inputs and format returned values, but they must not create a second
set of rules for battles, ranked days, eligibility, classifications,
confidence, snapshots, or analytics.

Cross-runtime requests use explicit, versioned contracts and validated
screen-oriented operations. A valid private-API caller proof identifies a
caller, but operation authorization and end-user ownership are enforced by
Python. Do not expose a generic database-query API or accept a
caller-supplied internal account identifier as proof of ownership.

Add another service boundary only when measured scaling, resource, or failure
isolation needs justify it. Runtime roles are parts of one product, not
independently designed microservices.

## Security boundary

The private network is an additional barrier, not an identity mechanism. Each
approved private-API caller has its own authenticated proof and authorization
allowlist. Resolve signed-in users to Python-owned account records from the
validated provider subject; never trust a browser-supplied account ID.

Keep API keys, archive credentials, signing secrets, and database credentials
in protected process or host secret files. Do not put them in source,
arguments, logs, metrics, traces, or durable request data. Player verification
tokens are request-only secrets: use them in memory, never persist or archive
them, and return only a sanitized result.

The browser receives public or screen-ready data only. The TypeScript backend
and other integrations use the private API, and the Discord bot reads as
described above; they do not receive
the official collection key or archive credentials. The collector and Python
worker are the only archive readers, with access limited to their collection
and processing paths.

## Structured data and evidence

PostgreSQL owns normalized product data, durable queues, leases, migrations,
accounts, and precomputed analytics. Derived records carry the parser or
domain-rule version needed to reproduce them. Use database-generated internal
identifiers only for relations; public APIs expose stable domain identities,
not internal IDs.

The raw archive owns untouched official response bodies. Content-address each
body by a cryptographic hash while allowing many observation occurrences to
reference it. Recollection after retirement uses a new immutable object location
so an outstanding deletion cannot remove the new copy. The collector and Python
workers share a bounded UID/GID-10001 spool at `sha256/<prefix>/<hash>`. A shared
file lock and publication/cleanup barrier protect its files. Durable sidecars
bridge the file-to-database handoff across crashes. Workers verify local size and
SHA-256 before processing; archive upload runs in its own process beside the
collector.
A referenced spool body becomes deletable only after processing and upload
succeed. Observation metadata is
append-only and records request scope, timing, status, response hash, archive
reference, and source/collector provenance. Never overwrite evidence with a
later response; track processing state separately.

Keep inferred or reconstructed facts as versioned derived states with links to
the observations that support them. Preserve uncertainty, partial coverage,
and source-contract changes instead of silently filling gaps. Data contracts
must distinguish official observations from Clash Lens-derived rankings or
analytics, while the public leaderboard remains one tracked list without
source badges.

Use PostgreSQL-backed durable queues in the initial system. Workers claim work
with leases and fencing, and handlers are safe to run more than once. Keep
backups and recovery procedures in [`deployment.md`](deployment.md); do not
make the runtime boundary depend on an unowned queue or warehouse.

For live profile and battle-log work, the worker selects each player's newest
waiting job that is due, uses supported versions and has attempts left. It keeps
that player's profile and battle log together, with the profile first, starting
with players whose leaderboard entry is oldest, including its latest profile
confirmation. Players with no observation or confirmation time go first.
Every fourth claim keeps the existing oldest-first order so daily results and
other derived work keep moving; on a response-only thread, described below,
that order covers responses only. If all planned claims are rejected, that call
falls back to the existing order without refreshing the plan again. On a
thread that processes responses, every other job it claims takes Reset-priority
work first, so on that turn its planned claim yields to Reset work it could take;
on the other turn the planned claim goes ahead, so live pages keep moving
during a Reset backlog. From each swept Reset until its Daily board first
publishes, and never past 05:30 UTC, it takes Reset-priority work first on 3
claims in 4 instead, so the Reset's battle logs finish sooner; see
[`deployment.md`](deployment.md) for this and the other threads' turns.

Worker threads share the newest-job plan. With `--run-forever` and more than
one thread, response threads also share claims: one database transaction
leases up to `--claim-batch-size` jobs (8 by default), each with its own lease
token and attempt exactly as if it were claimed alone, and whichever response
thread frees up first takes the next. A batch is never larger than the
threads of its kind not holding a claim, less one derived thread whose turn
the maintenance timer may hold, so each claim has a free thread to start it
within its lease. Derived threads share their own batches of daily results,
redecodes and nightly re-check steps the same way; a build is always claimed
alone.
One thread at a time claims each kind's next batch, so a process holds at most
one unstarted batch of each kind, and each batch takes turns as a thread's
single claims do, including which take Reset-priority work first, and three
response batches in four start from the newest-job plan. A claim that waited
half its lease in a batch, behind slow jobs such as army redecodes, has its
lease renewed before it starts. When the worker stops, claims no thread
started are given back: each job returns to the state its claim found it in,
keeps its attempt budget and can be claimed at once.
An empty plan is refreshed at most once per second; claims still use the
ordinary claim query when it has no candidate. That query measured about 4 ms
when it found nothing.

With `--run-forever` and more than one thread, the worker has no `--max-jobs`
batches and ignores `--max-jobs`. Each thread keeps claiming until the worker stops; a
thread that finds the queue empty or the spool unreadable waits
`--poll-interval-seconds` and tries again, so one long job never leaves the
other threads idle. Queue maintenance and the Reset publication checks run on
their own timer thread every 10 seconds while the spool is readable, with
their own two database connections, so they neither
wait for a job or a connection nor hold one a thread needs. A failed
round, or one failed task in it (named as `task`, while the later tasks still
run), is logged as `worker_maintenance` with only its error type and retried
10 seconds later. Any other worker still claims `--max-jobs` jobs per batch
and runs maintenance between batches.

Those threads are split by kind of work so long jobs cannot hold them all.
`--response-lanes` sets how many claim only responses, by default about two
thirds, 8 of the production worker's 12; they alone use the newest-job plan.
The rest claim derived work: daily results, builds, army redecodes and
[nightly re-check](operating.md#nightly-re-check-line) steps. Only
one derived thread may claim a snapshot, analytics or army build. It looks
for a build first and takes other derived work only when none is ready, so
the other derived threads keep daily results moving. It claims no build while
a batch of derived claims waits for a thread, so it takes the waiting claim
instead. Across all worker
processes one build runs at a time: a build's database transaction holds a
lock for its whole run, and a build claimed but not yet started holds a live
lease; while either holds, claims skip builds and take other work. The Reset
publication checks and the correction sweep take a derived thread's turn
before they start, and skip that tick, staying due, when no turn is free.
Only one worker process runs them, the one holding a database lock on its
own connection, until it stops; another takes over within 10 seconds. Queue
maintenance does not wait for a turn and runs in every process. This worker
checks Reset publications on its timer's first tick rather than before its
threads start.

`--processes` starts one or two copies of the worker in the same
container. Python runs one thread at a time in each process, so on 8 Oct 2026
one process handled about 894 responses a minute however many threads it
had; each extra process adds its own interpreter, threads and database pools.
Each claims under its own owner, `<owner>.process-<n>`, and touches its own
health-check progress file, created as the processes start, so the check
fails when any one is stuck, even before its first job. When
any process exits the others are stopped and the container restarts them
all. Their database connections are budgeted: each process's
`--database-pool-size` is at most 16, and processes times (pool size plus the
two maintenance connections and the maintenance lock's one) may not exceed
38. With the collector's 32, the uploads process's 4, the API's 8, the
Discord bot's 6 (its own pool under its own database login: 4 for commands,
1 for attack alerts, 1 for Legend day summaries) and two for operators, the
application budget is 90 of PostgreSQL's 100 (checked on 8 October 2026);
with the bot off it is 84. With the bot on, the 10 outside the budget, 7
ordinary plus the 3 reserved for superusers, stay free for maintenance and
inspection.

All threads in a process share its one `--database-pool-size` pool, which has
at least one connection a thread: the worker refuses fewer, and the pool
defaults to one a thread, at least 8 (4 for a single thread). Giving response and derived threads
separate connection limits is deferred. A thread that waits
30 seconds without getting a connection from that pool affects only itself.
If it was claiming, it logs `worker_claim` with `pool_busy`, waits
`--poll-interval-seconds` and claims again. If it was running a job, that job
returns `retrying` with `database_pool_timeout`, as described in
[Failed work](deployment.md#failed-work).

A job holds a lock on its queue row from the start of its work until it
commits. Claims and maintenance skip locked rows, so the
job keeps its claim even if the work outlasts the lease time.
Renewing a claim always checks that it still holds the job, but writes a new
lease only once less than half of it is left: a response's job is renewed
just after it is claimed, and each write changed the job's row and lookup lists.
Renewals before and during a remote archive read always write a full new lease,
so a retried read never runs past it.

An ordinary check's job is finished as `superseded`, without being
applied, when newer processed evidence from the same player and Legend day
already covers it: a later accepted profile, or a newer battle log while every
row of the older one is already stored and each battle's currently selected
attacker or defender report was confirmed at or after the older log. The last
profile before a Reset, profiles read in the first 30 minutes after a Reset
(they can settle the ended day's end), Reset sweep, Refresh, first lookup,
discovery and replay responses always run. Superseded responses keep their
observation and raw bytes, so they can still be replayed.
