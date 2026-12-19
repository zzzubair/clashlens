---
name: verify
description: Start a throwaway copy of the whole Clash Lens stack (database, collector, worker, API, website, fake Clash/Google/Discord services) on the `lab` VM and drive the website there in a real browser to prove a change works the way a Clasher sees it, or run the website's own tests and browser tests there. Use after changing website pages, account/crew/dashboard flows, or anything a Clasher sees, before pushing website changes, and whenever asked to "verify", "prove it in the app" or "check it in the browser".
---

# Verify Clash Lens in the real app

This skill proves behavior on the running product, not in unit tests. You copy the working tree to `lab`, start a fresh stack there with the repo's own `./dev e2e-server`, drive the website there with the repo's Playwright, copy the evidence back here, and shut everything down. [Website tests on lab](#website-tests-on-lab) runs the website's own checks there too.

It does not replace the end-to-end test that `CLAUDE.md` requires for calculations, jobs, boards and the Reset. Use both.

## Where things run and why

- **`lab`** runs the stack, the tests and the browser. It is an Arch Linux VM on Zubair's gaming PC dabba, capped at 6 CPUs and 12 GiB of memory, with Node 24 and npm as in CI, rootless Podman and Playwright's Chromium. It is up only while dabba is on and may be paused, so an SSH that hangs or refuses means wait. Send commands as `ssh zubair@lab bash -s <<'EOF' ... EOF`.
- **This machine (shake)** keeps the evidence and runs nothing: it has Node 22, no Podman, and its ports 5173, 8011 and 8012 are taken.
- Start nothing on lab while Zubair games: Launch and the test command stop when `ssh dabba "pgrep -f '[F]ortniteClient'"` finds a game. When he asks to pause lab, run `ssh dabba incus pause lab`; `ssh dabba incus resume lab` continues.
- Never send `app.env`, secrets or production data to lab. **Never** run this on the Fedora server (`rogue`); it is production.

Fixed paths:

| What | Where |
| --- | --- |
| Code copy the stack builds from | `lab:~/clashlens-verify/` |
| Stack log, process ID, source fingerprint, drive script | `lab:~/clashlens-verify-run/` |
| Evidence (kept after cleanup) | `~/clashlens-verify-evidence/<UTC time>-<feature>/` (here) |

**One stack at a time.** The stack and the browser tests both publish ports 5173, 8011 and 8012 on lab, so each holds `lab:~/web.lock` while it runs. If launch finds a running stack, a held lock or busy ports, stop and report it. Never drive or tear down a stack you did not start.

## Launch

Run from the repository root (or your worktree). Measured on lab on 19 December 2026: ready 143 seconds after start, with the base images already there. The running stack uses about 1 GiB on lab.

1. **Refuse if busy.** If any line says `BUSY`, stop and report it:

   ```sh
   ssh dabba "pgrep -f '[F]ortniteClient'" >/dev/null && echo "BUSY: a game is running on dabba"
   ssh zubair@lab bash -s <<'EOF'
   flock -n ~/web.lock true || { echo "BUSY: a stack or browser test run holds lab"; exit 1; }
   podman pod ps --format '{{.Name}}' | grep '^clashlens-dev-' && { echo "BUSY: a Clash Lens pod exists"; exit 1; }
   ss -ltn | grep -E ':(5173|8011|8012) ' && { echo "BUSY: stack ports in use on lab"; exit 1; }
   echo free
   EOF
   ```

2. **Copy the working tree** (tracked and new files, ignoring what `.gitignore` ignores, including uncommitted changes):

   ```sh
   rsync -a --delete --exclude=.git --filter=':- .gitignore' ./ zubair@lab:clashlens-verify/
   { git rev-parse HEAD; git diff HEAD; git ls-files -o --exclude-standard; } | sha256sum | cut -c1-16 \
     | ssh zubair@lab 'mkdir -p ~/clashlens-verify-run; cat > ~/clashlens-verify-run/source'
   ```

3. **Install the locked website packages and Chromium, then start a fresh stack.** `e2e-server` always starts from empty data (200 fake Clashers), and removes its pod and data volumes when it gets `SIGTERM`. It holds `~/web.lock` while it runs, and waits while a Python heavy replay holds `~/heavy.lock`:

   ```sh
   ssh zubair@lab bash -s <<'EOF'
   cd ~/clashlens-verify/website && npm ci --ignore-scripts --no-audit --no-fund >/dev/null &&
     npx playwright install chromium >/dev/null || exit 1
   cd ~/clashlens-verify && rm -f ~/clashlens-verify-run/dev.pid
   setsid nohup flock -n --verbose -o ~/web.lock flock -s -o ~/heavy.lock \
     sh -c 'echo $$ > ~/clashlens-verify-run/dev.pid; exec ./dev e2e-server' \
     > ~/clashlens-verify-run/dev.log 2>&1 < /dev/null &
   EOF
   ```

4. **Wait until ready.** Ready means the line `Clash Lens is ready at http://127.0.0.1:5173` is in the log: the database is migrated, the 200 fake Clashers are registered, `#2PP` has been collected, and the player page, fake Google and fake Discord all answer. A healthy `/healthz` alone is not ready. Poll with a background command or Monitor, not a foreground sleep:

   ```sh
   ssh zubair@lab 'grep -q "Clash Lens is ready at" ~/clashlens-verify-run/dev.log && echo ready || tail -3 ~/clashlens-verify-run/dev.log'
   ```

   If the log ends with `dev: ...did not become ready`, read the readiness diagnostics above it, then run Cleanup. `flock: failed to get lock` means another run took lab first: stop and report it.

## Doctor

Read-only. Run it after launch and whenever anything looks off. Every line must pass before you drive:

```sh
ssh zubair@lab bash -s <<'EOF'
kill -0 "$(cat ~/clashlens-verify-run/dev.pid)" && echo "stack process: up"
podman pod ps --format '{{.Name}} {{.Status}}' | grep -- '-e2e '
podman ps --format '{{.Names}} {{.Status}}' | grep -- '-e2e-' | grep -v ' Up ' || echo "containers: all up"
echo "source: $(cat ~/clashlens-verify-run/source)"
curl -fsS http://127.0.0.1:5173/healthz && echo
curl -fsS http://127.0.0.1:5173/players/%232PP | grep -c 'Synthetic Clasher 001'
EOF
echo "here:   $({ git rev-parse HEAD; git diff HEAD; git ls-files -o --exclude-standard; } | sha256sum | cut -c1-16)"
```

- The pod line ends in `Running`, and every container shows `Up`.
- `source` equals `here`. If not, the stack runs other code than yours: Cleanup, then Launch again.
- `/healthz` answers, and the player page count is at least 1.

## Drive

There is no driver tool. Write a throwaway CommonJS Playwright script in your scratchpad (never in the repo), run it on lab with the copy's Playwright and Chromium, then copy what it saved into your evidence folder. Use the browser tests' handles: roles and accessible names, as in `website/tests/e2e/`.

```sh
ssh zubair@lab 'rm -rf ~/clashlens-verify-run/out && mkdir ~/clashlens-verify-run/out && cat > ~/clashlens-verify-run/drive.cjs' < "$SCRATCH/drive.cjs"
ssh zubair@lab 'cd ~/clashlens-verify-run && OUT=$PWD/out NODE_PATH=$HOME/clashlens-verify/website/node_modules node drive.cjs'
ssh zubair@lab 'tar -C ~/clashlens-verify-run/out -c .' | tar -x -C "$OUT"
```

Skeleton (`$SCRATCH/drive.cjs`; on lab, `OUT` is the folder the last line copies from):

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
  ssh zubair@lab bash -s <<'EOF'
  P=$(podman pod ps --format '{{.Name}}' | grep -- '-e2e$')
  podman exec "$P-postgres" psql -U clashlens -d clashlens -c "SELECT count(*) FROM players"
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
  ssh zubair@lab bash -s <<'EOF' > "$OUT/stack.txt"
  P=$(podman pod ps --format '{{.Name}}' | grep -- '-e2e$')
  echo "source $(cat ~/clashlens-verify-run/source)"
  for s in worker website api; do echo "[$s]"; podman logs --tail 100 "$P-$s" 2>&1; done
  EOF
  ```

Proof rules:

- Go through the pages the way a Clasher does. Do not call the private API, edit the database, or use routes the browser tests only use as shortcuts.
- The fake Clash, Google, Discord and archive services are the only fakes allowed; they stand where production talks to outside services.
- When a recipe's starting state is missing (for example, a feature needs a Season of history the 200 fake Clashers do not have), report the step as failed with the reason. Do not weaken the recipe to make it pass.

## Cleanup

Always run this, including after a failed launch or drive. It stops only what Launch started, and leaves the evidence folder alone.

```sh
ssh zubair@lab bash -s <<'EOF'
rm -rf ~/clashlens-verify-run/out
pid=$(cat ~/clashlens-verify-run/dev.pid 2>/dev/null) || exit 0
kill -TERM "$pid" 2>/dev/null
for i in $(seq 1 90); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
kill -0 "$pid" 2>/dev/null && echo "still running: $pid" || rm -f ~/clashlens-verify-run/dev.pid
podman pod ps --format '{{.Name}}' | grep -- '-e2e$' || echo "pod removed"
podman volume ls --format '{{.Name}}' | grep -- '-e2e-' || echo "volumes removed"
EOF
ls "$OUT"
```

Expect `pod removed`, `volumes removed`, and your evidence files listed. The built images stay on lab on purpose, so the next launch is faster. The code copy in `~/clashlens-verify/` stays too; the next Launch overwrites it.

## Website tests on lab

Run the website's own checks on lab before pushing website changes; GitHub's checks stay the final gate before merge. From your worktree's root, with your work committed, this sends `HEAD` to lab and runs what CI's website job runs, except the dependency audit: `npm ci` from the lock file, `npm test` (types, lint, format and unit tests), then `npm run test:e2e` (the production build, a fresh `./dev e2e-server` stack and every browser test, in one go instead of CI's two halves). Measured on 19 December 2026: about 10 minutes.

```sh
if ssh dabba "pgrep -f '[F]ortniteClient'" >/dev/null; then echo "A game is running on dabba; try again later."; else
A=$(mktemp)
S=$(cat <<'SH'
d=~/clashlens-web; p=clashlens-dev-$(printf %s "$d" | sha256sum | cut -c1-10)-e2e
clean() {
  podman rm -f -t 5 clashlens-web-browsers
  podman pod rm -f "$p"; podman volume rm -f "$p-postgres-data" "$p-archive-data" "$p-spool"
  podman image prune -f
} >/dev/null 2>&1
trap clean EXIT; trap 'exit 1' HUP INT TERM
podman unshare rm -rf "$d" && mkdir "$d" && tar -x -C "$d" && cd "$d/website" || exit 1
node --version && npm ci --ignore-scripts --no-audit --no-fund && npm test || exit 1
v=$(node -p 'require("@playwright/test/package.json").version')
podman run -d --rm --name clashlens-web-browsers --init --network host --ipc host --user pwuser \
  -v "$PWD/node_modules:/pw/node_modules:ro" "mcr.microsoft.com/playwright:v$v-noble" \
  node /pw/node_modules/@playwright/test/cli.js run-server --host 127.0.0.1 --port 3999 >/dev/null &&
timeout 120 sh -c 'until curl -so /dev/null http://127.0.0.1:3999/; do sleep 1; done' || exit 1
PW_TEST_CONNECT_WS_ENDPOINT=ws://127.0.0.1:3999/ npm run test:e2e -- --forbid-only --reporter=dot
SH
)
git archive -o "$A" HEAD &&
  ssh zubair@lab "flock -o ~/web.lock flock -s -o ~/heavy.lock bash -c $(printf %q "$S")" <"$A"
s=$?; rm -f "$A"; (exit $s)
fi
```

- Only committed files reach lab. A run waits while a stack or another run holds `~/web.lock`, or a Python heavy replay holds `~/heavy.lock`. When it ends, even after a failure, it deletes its stack, its browser container and images nothing uses.
- A lost connection does not stop the run: it finishes and cleans up on lab, but its result is lost, so run it again.
- Playwright's WebKit needs Ubuntu libraries that Arch lacks, so both browsers run in Playwright's own Ubuntu image for the locked Playwright version, and the tests reach them through `PW_TEST_CONNECT_WS_ENDPOINT`. A new Playwright version downloads its 2.5 GB image once.
- To run only some browser tests, add their files after `--reporter=dot`, such as `tests/e2e/player.spec.ts`.
