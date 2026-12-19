---
name: verify
description: Start a throwaway copy of the whole Clash Lens stack (database, collector, worker, API, website, fake Clash/Google/Discord services) on the `lab` VM and drive the website there in a real browser to prove a change works the way a Clasher sees it, or run the website's own tests and browser tests there. Use after changing website pages, account/crew/dashboard flows, or anything a Clasher sees, when you want the website's tests run, and whenever asked to "verify", "prove it in the app" or "check it in the browser".
---

# Verify Clash Lens in the real app

This skill proves behavior on the running product, not in unit tests. You copy the files git tracks to `lab`, start a fresh stack there with the repo's own `./dev e2e-server`, drive the website there with the repo's Playwright, copy the evidence back here, and shut everything down. [Website tests on lab](#website-tests-on-lab) runs the website's own checks there too.

It does not replace the end-to-end test that `CLAUDE.md` requires for calculations, jobs, boards and the Reset. Use both.

## Where things run and why

- **`lab`** runs the stack, the tests and the browser. It is an Arch Linux VM on Zubair's gaming PC dabba, capped at 6 CPUs and 12 GiB of memory, with Node 24 and npm as in CI, rootless Podman and Playwright's Chromium. It is up only while dabba is on and may be paused, so an SSH that hangs or refuses means wait.
- **This machine (shake)** keeps the evidence and runs nothing: it has Node 22, no Podman, and its ports 5173, 8011 and 8012 are taken.
- Start nothing on lab while Zubair games: Launch and the test command go on only when `ssh dabba "pgrep -f '[F]ortniteClient'"` answers that no game runs (status 1). A game, or no answer, prints `BUSY`. When he asks to pause lab, run `ssh dabba incus pause lab`; `ssh dabba incus resume lab` continues.
- Never send `app.env`, secrets or production data to lab. Only files git tracks go, without anything a tracked path that became a folder holds; to send a new file, run `git add -N <file>` first. **Never** run this on the Fedora server (`rogue`); it is production.

**One stack at a time, and no waiting.** The stack and the browser tests both publish ports 5173, 8011 and 8012 on lab, so each holds `lab:~/web.lock` while it runs, and `lab:~/heavy.lock` shared so a Python heavy replay keeps them off. Neither waits for a lock: a busy lab prints `BUSY` and starts nothing. Run the whole command again later; it checks for a game again first. Each run works only in its own folder under `lab:~/runs/` and removes only what it made.

## Launch

Run from the repository root (or your worktree). It prints `R=` and lab's run folder: set `R` to it at the top of every later command, as with `OUT`. If it stops after printing `R=`, run Cleanup with that `R`. Measured on lab on 19 December 2026: ready 186 seconds after start, building the images with some layers cached. The running stack uses about 1 GiB on lab.

1. **Check for a game, reserve a run folder and copy the tracked files; then, holding lab's locks, install the locked website packages and Chromium and start a fresh stack.** `e2e-server` always starts from empty data (200 fake Clashers), and removes its pod and data volumes when it gets `SIGTERM`:

   ```sh
   (
   set -o pipefail
   timeout 20 ssh dabba "pgrep -f '[F]ortniteClient'" >/dev/null; g=$?
   [ $g = 1 ] || { echo "BUSY: a game is running on dabba, or dabba did not answer ($g)"; exit 75; }
   R=$(ssh zubair@lab 'mkdir -p ~/runs && mktemp -d ~/runs/verify-XXXXXX') || exit 1
   echo "R=$R"
   git ls-files -z | while IFS= read -rd '' f; do if [ -e "$f" ] || [ -L "$f" ]; then printf '%s\0' "$f"; fi; done |
     tar --null --no-recursion -T - -cf - | ssh zubair@lab "mkdir $R/src && tar -x -C $R/src" &&
     { git rev-parse HEAD; git diff HEAD; } | sha256sum | cut -c1-16 | ssh zubair@lab "cat > $R/source" || exit 1
   ssh zubair@lab bash -s -- "$R" <<'EOF'
   R=$1; cd "$R/src" || exit 1
   setsid nohup flock -n -E 75 --verbose -o ~/web.lock flock -n -s -E 75 --verbose -o ~/heavy.lock sh -c \
     'echo $$ > ../dev.pid; cd website && npm ci --ignore-scripts --no-audit --no-fund >/dev/null &&
      npx playwright install chromium >/dev/null && cd .. && exec ./dev e2e-server' > "$R/dev.log" 2>&1 < /dev/null &
   for i in $(seq 600); do grep -q 'failed to get lock\|Building development images' "$R/dev.log" && break
     [ -s "$R/dev.pid" ] && ! kill -0 "$(cat "$R/dev.pid")" 2>/dev/null && break; sleep 1; done
   grep -q 'Building development images' "$R/dev.log" && echo started && exit
   cat "$R/dev.log"; grep -q 'failed to get lock' "$R/dev.log" || exit 1
   echo "BUSY: another stack, browser test run or Python heavy replay holds lab"; exit 75
   EOF
   )
   ```

2. **Wait until ready.** Ready means the line `Clash Lens is ready at http://127.0.0.1:5173` is in the log: the database is migrated, the 200 fake Clashers are registered, `#2PP` has been collected, and the player page, fake Google and fake Discord all answer. A healthy `/healthz` alone is not ready. Poll with a background command or Monitor, not a foreground sleep:

   ```sh
   ssh zubair@lab "grep -q 'Clash Lens is ready at' $R/dev.log && echo ready || tail -3 $R/dev.log"
   ```

   If the log ends with `dev: ...did not become ready`, read the readiness diagnostics above it, then run Cleanup.

## Doctor

Read-only. Run it after launch and whenever anything looks off. Every line must pass before you drive:

```sh
ssh zubair@lab bash -s -- "$R" <<'EOF'
R=$1; p=clashlens-dev-$(printf %s "$R/src" | sha256sum | cut -c1-10)-e2e
kill -0 "$(cat "$R/dev.pid")" && echo "stack process: up"
podman pod ps --filter name="^$p\$" --format '{{.Name}} {{.Status}}'
podman ps --filter pod="$p" --format '{{.Names}} {{.Status}}'
echo "source: $(cat "$R/source")"
curl -fsS http://127.0.0.1:5173/healthz && echo
curl -fsS http://127.0.0.1:5173/players/%232PP | grep -c 'Synthetic Clasher 001'
EOF
echo "here:   $({ git rev-parse HEAD; git diff HEAD; } | sha256sum | cut -c1-16)"
```

- The pod line ends in `Running`, and every container line shows `Up`.
- `source` equals `here`. If not, the stack runs other code than yours: Cleanup, then Launch again.
- `/healthz` answers, and the player page count is at least 1.

## Drive

There is no driver tool. Write a throwaway CommonJS Playwright script in your scratchpad (never in the repo), run it on lab with the copy's Playwright and Chromium, then copy what it saved into your evidence folder. Use the browser tests' handles: roles and accessible names, as in `website/tests/e2e/`. Each Drive writes a fresh `out-` folder inside the run and deletes nothing; it keeps the script's result and copies its evidence even when the script fails:

```sh
(
set -o pipefail
o=$(ssh zubair@lab "mktemp -d $R/out-XXXXXX") && ssh zubair@lab "cat > $o/drive.cjs" < "$SCRATCH/drive.cjs" || exit 1
ssh zubair@lab "cd $o && OUT=$o NODE_PATH=$R/src/website/node_modules node drive.cjs"; d=$?
ssh zubair@lab "tar -C $o -c ." | tar -x -C "$OUT" || { echo "evidence copy failed"; exit 1; }
exit $d
)
```

Skeleton (`$SCRATCH/drive.cjs`; on lab, `OUT` is the folder the evidence is copied from):

```js
const { chromium, expect } = require("@playwright/test");
const out = process.env.OUT;
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ baseURL: "http://127.0.0.1:5173" });
  await context.tracing.start({ screenshots: true, snapshots: true });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => m.type() === "error" && errors.push(`console: ${m.text()}`));
  try {
    await page.goto("/players/%232PP");
    await expect(page.getByRole("heading", { name: "Synthetic Clasher 001" })).toBeVisible();
    await page.screenshot({ path: `${out}/01-player.png`, fullPage: true });
    require("fs").writeFileSync(`${out}/01-player.aria.txt`, await page.locator("main").ariaSnapshot());
  } finally {
    await context.tracing.stop({ path: `${out}/trace.zip` });
    require("fs").writeFileSync(`${out}/page-errors.txt`, errors.join("\n"));
    await browser.close();
  }
  if (errors.length) process.exit(1);
})().catch((e) => { console.error(e); process.exit(1); });
```

- **Sign in** with the fake Google: go to `/signup`, click the link `Sign up with Google`. A new identity lands on `/account/setup`; fill `Username` (`exact: true`) and `Display name`, click `Create account`, which opens `/account/verify-player`. On `/login`, `Sign in with Google` for a new identity shows `No account found` instead. Each browser context is a fresh visitor. For a second Clash Lens account, rewrite the authorize request's `login_hint` to another `fixture-google-subject-NNNN` (four digits), as `website/tests/e2e/account-isolation.spec.ts` does.
- **Link a player:** on `/account/verify-player`, fill `Player tag` and `API token` with `VERIFY-` plus the tag without `#` (for `#2PP`: `VERIFY-2PP`), click `Link player`. The fake game allows only a few verify calls a second; retry for up to 30 seconds.
- **Players:** `#2PP` is `Synthetic Clasher 001`. The stack collects for real while it runs, so numbers change between page loads; assert labels and relationships, not exact trophies.
- **Database side effects** (read-only):

  ```sh
  ssh zubair@lab bash -s -- "$R" <<'EOF'
  p=clashlens-dev-$(printf %s "$1/src" | sha256sum | cut -c1-10)-e2e
  podman exec "$p-postgres" psql -U clashlens -d clashlens -c "SELECT count(*) FROM players"
  EOF
  ```

Feature recipes live in [`features/`](features/README.md). Read the index first.

## Evidence

Put each run's proof here in `OUT=~/clashlens-verify-evidence/$(date -u +%Y%m%dT%H%MZ)-<feature>` (create it first). It is outside the repo and outside anything Cleanup removes.

Keep, at minimum:

- A screenshot and an accessibility snapshot after each action that matters, numbered in order, so the action and its result are both visible.
- `trace.zip` (open with `npx playwright show-trace`) and `page-errors.txt`. A page with a JavaScript error has not passed, even if it looks right.
- For anything that saves data: a second, read-only view of it (reload the page, or the `psql` query above), saved as text.
- `stack.txt`: the source fingerprint and the last 100 lines of the worker and website logs, taken **before** Cleanup:

  ```sh
  ssh zubair@lab bash -s -- "$R" <<'EOF' > "$OUT/stack.txt"
  p=clashlens-dev-$(printf %s "$1/src" | sha256sum | cut -c1-10)-e2e
  echo "source $(cat "$1/source")"
  for s in worker website api; do echo "[$s]"; podman logs --tail 100 "$p-$s" 2>&1; done
  EOF
  ```

Proof rules:

- Go through the pages the way a Clasher does. Do not call the private API, edit the database, or use routes the browser tests only use as shortcuts.
- The fake Clash, Google, Discord and archive services are the only fakes allowed; they stand where production talks to outside services.
- When a recipe's starting state is missing (for example, a feature needs a Season of history the 200 fake Clashers do not have), report the step as failed with the reason. Do not weaken the recipe to make it pass.

## Cleanup

Always run this with your `R`, including after a failed launch or drive. It stops only this run's stack and removes only this run's pod, volumes, images and folder on lab, then checks each is gone. It leaves the evidence folder here alone.

```sh
ssh zubair@lab bash -s -- "$R" <<'EOF'
R=$1; case $R in "$HOME"/runs/verify-??????) ;; *) echo "not a verify run folder: $R"; exit 1 ;; esac
k=clashlens-dev-$(printf %s "$R/src" | sha256sum | cut -c1-10); p=$k-e2e
if pid=$(cat "$R/dev.pid" 2>/dev/null); then
  kill -TERM "$pid" 2>/dev/null
  for i in $(seq 90); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  kill -0 "$pid" 2>/dev/null && { echo "LEFTOVER: stack process $pid still runs"; exit 1; }
fi
{ podman pod rm -f "$p"; podman volume rm -f "$p-postgres-data" "$p-archive-data" "$p-spool"
  for i in fixtures collector python website login; do podman rmi "localhost/$k-$i"; done
  podman unshare rm -rf "$R"; } >/dev/null 2>&1
ok=0
for x in "pod $p" "volume $p-postgres-data" "volume $p-archive-data" "volume $p-spool" \
  "image localhost/$k-fixtures" "image localhost/$k-collector" "image localhost/$k-python" \
  "image localhost/$k-website" "image localhost/$k-login"; do
  podman ${x% *} exists ${x#* }; case $? in 1) ;; 0) echo "LEFTOVER: $x"; ok=1 ;; *) echo "CANNOT CHECK: $x"; ok=1 ;; esac
done
[ ! -e "$R" ] || { echo "LEFTOVER: $R"; ok=1; }
[ $ok = 0 ] && echo "removed: nothing of this run is left on lab"; exit $ok
EOF
```

Expect `removed: nothing of this run is left on lab` and status 0; then `ls "$OUT"` lists your evidence. Any `LEFTOVER` or `CANNOT CHECK` line is a failed cleanup: report it.

## Website tests on lab

This runs the website's own checks on lab; GitHub's checks stay the final gate before merge. From your worktree's root, with your work committed, it sends `HEAD` to lab and runs what CI's website job runs, except the dependency audit, with `CI=true` as on GitHub: `npm ci` from the lock file, `npm test` (types, lint, format and unit tests), then `npm run test:e2e` (the production build, a fresh `./dev e2e-server` stack and every browser test, in one go instead of CI's two halves). Measured on 19 December 2026: about 10 minutes.

```sh
(
timeout 20 ssh dabba "pgrep -f '[F]ortniteClient'" >/dev/null; g=$?
[ $g = 1 ] || { echo "BUSY: a game is running on dabba, or dabba did not answer ($g)"; exit 75; }
S=$(cat <<'SH'
export CI=true
mkdir -p ~/runs && d=$(mktemp -d ~/runs/web-XXXXXX) || exit 1
k=clashlens-dev-$(printf %s "$d" | sha256sum | cut -c1-10); p=$k-e2e; b=${d##*/}-browsers
clean() {
  s=$?; [ $s = 75 ] && s=1
  { podman rm -f -t 5 "$b"; podman pod rm -f "$p"
    podman volume rm -f "$p-postgres-data" "$p-archive-data" "$p-spool"
    for i in fixtures collector python website login; do podman rmi "localhost/$k-$i"; done
    cd ~ && podman unshare rm -rf "$d"; } >/dev/null 2>&1
  ok=0
  for x in "container $b" "pod $p" "volume $p-postgres-data" "volume $p-archive-data" "volume $p-spool" \
    "image localhost/$k-fixtures" "image localhost/$k-collector" "image localhost/$k-python" \
    "image localhost/$k-website" "image localhost/$k-login"; do
    podman ${x% *} exists ${x#* }; case $? in 1) ;; 0) echo "LEFTOVER: $x"; ok=1 ;; *) echo "CANNOT CHECK: $x"; ok=1 ;; esac
  done
  [ ! -e "$d" ] || { echo "LEFTOVER: $d"; ok=1; }
  [ $s != 0 ] || s=$ok; exit $s
}
trap clean EXIT; trap 'exit 1' HUP INT TERM
tar -x -C "$d" && cd "$d/website" || exit 1
node --version && npm ci --ignore-scripts --no-audit --no-fund && npm test || exit 1
v=$(node -p 'require("@playwright/test/package.json").version')
podman run -d --rm --name "$b" --init --network host --ipc host --user pwuser \
  -v "$PWD/node_modules:/pw/node_modules:ro" "mcr.microsoft.com/playwright:v$v-noble" \
  node /pw/node_modules/@playwright/test/cli.js run-server --host 127.0.0.1 --port 3999 >/dev/null &&
timeout 120 sh -c 'until curl -so /dev/null http://127.0.0.1:3999/; do sleep 1; done' || exit 1
PW_TEST_CONNECT_WS_ENDPOINT=ws://127.0.0.1:3999/ npm run test:e2e -- --reporter=dot
SH
)
set -o pipefail
git archive HEAD | ssh zubair@lab "flock -n -E 75 -o ~/web.lock flock -n -s -E 75 -o ~/heavy.lock bash -c $(printf %q "$S")"
s=$?; [ $s = 75 ] && echo "BUSY: another stack, browser test run or Python heavy replay holds lab"
exit $s
)
```

- Only committed files reach lab. When it ends, even after a failure, it removes its stack, browser container, images and run folder, and prints `LEFTOVER` or `CANNOT CHECK` for anything it could not prove gone; that fails a passing run, and a failing run keeps its own status.
- A lost connection does not stop the run: it finishes and cleans up on lab, but its result is lost, so run it again.
- Playwright's WebKit needs Ubuntu libraries that Arch lacks, so both browsers run in Playwright's own Ubuntu image for the locked Playwright version, and the tests reach them through `PW_TEST_CONNECT_WS_ENDPOINT`. A new Playwright version downloads its 2.5 GB image once.
- To run only some browser tests, add their files after `--reporter=dot`, such as `tests/e2e/player.spec.ts`.
