---
name: verify
description: Start a throwaway copy of the whole Clash Lens stack (database, collector, worker, API, website, fake Clash/Google/Discord services) on a new InstaBox cloud machine and drive the website there in a real browser to prove a change works the way a Clasher sees it, at desktop and phone size, or run the website's own tests and browser tests there. Use after changing website pages, account/crew/dashboard flows, or anything a Clasher sees, when you want the website's tests run, and whenever asked to "verify", "prove it in the app" or "check it in the browser".
---

# Verify Clash Lens in the real app

This skill proves behavior on the running product, not in unit tests. You copy the files git tracks to a new InstaBox machine, start a fresh stack there with the repo's own `./dev e2e-server`, drive the website there with the repo's Playwright, copy the evidence back here, and delete the machine. [Website tests on InstaBox](#website-tests-on-instabox) runs the website's own checks the same way.

It does not replace the end-to-end test that `CLAUDE.md` requires for calculations, jobs, boards and the Reset. Use both.

## Where things run and why

- **An InstaBox machine** runs the stack, the tests and the browser. Each Launch or test run makes its own from InstaBox's `ci` template (Ubuntu 24.04 with the tools of GitHub's `ubuntu-24.04` runner), 4 vCPU and 8 GiB, and deletes it after, so runs never share ports or files. It installs Node 24 as CI does, rootless Podman with CI's registry mirror, and Playwright's browsers. For rootless Podman it adds the two helpers the template lacks and removes the boot id file InstaBox lays over `/proc`, which otherwise stops every container. It costs about $0.034 an hour while it runs.
- **This machine (shake)** keeps the evidence and runs nothing: it has Node 22, no Podman, and its ports 5173, 8011 and 8012 are taken. It drives the machines with the `instabox` command line tool, installed and signed in, in `~/.bun/bin`. Use only the `ci` template, and ask Zubair before any GPU or macOS machine.
- Before it makes a machine, each command checks, as the [Python tests](../clashlens-python-checks/SKILL.md#tests-run-on-throwaway-instabox-machines) do, that at least $1 of this month's credit is left and that Clash Lens machines, running or paused, would stay within 8 vCPU and 16 GiB. If not, it prints `BUSY`, exits 75 and makes nothing; run it again later. Runs started together on shake take turns at this check and the machine's creation.
- Never send `app.env`, secrets or production data. Only files git tracks go, as they are in your worktree, and nothing reached through a tracked folder that became a link; to send a new file, run `git add -N <file>` first. A command stops before it makes a machine if git would send a file its ignore rules exclude, or one such as `.env`, a copy of `app.env`, `.npmrc`, a `secrets/` folder, a private key or a database copy. Machines get no InstaBox Secrets or Vault items. **Never** run this on the Fedora server (`rogue`); it is production.

## Launch

Run from the repository root (or your worktree). It prints `M=` with the machine's ID and `R=` with this run's random marker, which is in the machine's name: set both at the top of every later command, as with `OUT`. Every later command first checks that the machine's name carries your `R`, and stops if not. If it stops after printing them, run Cleanup with them; if it fails before, it deletes its machine itself, or prints `LEFTOVER` or `CANNOT CHECK` with the machine's name. A machine nobody cleans up pauses after 10 idle or 120 running minutes, and InstaBox deletes it 4 hours after it was made.

**1. Make the machine, copy the tracked files, then install Node 24, Podman, the locked website packages and Chromium and start a fresh stack.** `e2e-server` always starts from empty data (200 fake Clashers):

```sh
(
set -o pipefail
export PATH="$HOME/.bun/bin:$PATH"
R=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')
room() {
  u=$(instabox usage --json) && l=$(instabox ls --meta use=clashlens-checks --json) || return 1
  python3 -Ic '
import json, sys
cost, ours, add = json.loads(sys.argv[1])["cost"], json.loads(sys.argv[2]), int(sys.argv[3])
cpu = add + sum(m.get("vcpus", 8) for m in ours)
mem = add * 2048 + sum(m.get("memMiB", 16384) for m in ours)
left = cost["creditRemainingUSD"]
print(f"InstaBox: ${left:.2f} credit left this month; Clash Lens machines would use {cpu} vCPU, {mem} MiB")
if left < 1 or cost["overageUSD"] > 0 or cpu > 8 or mem > 16384:
    print("BUSY: under $1 of credit left, or no room within 8 vCPU and 16 GiB")
    sys.exit(75)
' "$u" "$l" "$1"
}
t=$(i=$(mktemp) && cp "$(git rev-parse --git-path index)" "$i" && GIT_INDEX_FILE=$i git add -u && GIT_INDEX_FILE=$i git write-tree
  s=$?; rm -f "$i"; exit $s) || exit
p=$(git ls-tree -rz --name-only "$t" | tr '\0' '\n') || exit
k=$(printf '%s\n' "$p" | git check-ignore --no-index --stdin; [ $? != 128 ] || echo "git check-ignore failed"
  printf '%s\n' "$p" | grep -E '(^|/)(\.env(\.[^/]*)?|\.?app\.env[^/]*|[^/]*\.env|\.npmrc|\.netrc|credentials[^/]*\.json|id_(rsa|ecdsa|ed25519)[^/]*|[^/]*\.(secret|pem|key|p12|sqlite3?|db|dump))$|(^|/)secrets/' |
  grep -vE '(^|/)\.env\.example$'; :)
[ -z "$k" ] || { printf '%s\n' "$k" | sort -u; echo "PRIVATE: git would send the files above; take them out of git first"; exit 1; }
exec 9>>"$HOME/.cache/clashlens-instabox.lock"
flock -w 600 9 || { echo "BUSY: another Clash Lens run is still making its machine"; exit 75; }
gone() {
  s=$?; instabox rm "clashlens-verify-$R" --yes >/dev/null 2>&1; instabox get "clashlens-verify-$R" >/dev/null 2>&1
  case $? in 4) ;; 0) echo "LEFTOVER: machine clashlens-verify-$R" ;; *) echo "CANNOT CHECK: machine clashlens-verify-$R" ;; esac
  exit $s
}
room 4 || exit
trap gone EXIT; trap 'exit 1' HUP INT TERM
c=$(instabox create --name "clashlens-verify-$R" --template ci --vcpus 4 --mem-mib 8192 --secrets none --no-vault --fail-fast \
  --auto-suspend 10m --max-run-minutes 120 --delete-after 4h --ready-timeout 5m --meta use=clashlens-checks --json 9>&-) &&
  M=$(printf '%s' "$c" | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["id"])') || exit
trap - EXIT; exec 9>&-
echo "M=$M R=$R"
git archive "$t" | instabox exec "$M" --stdin --timeout 600 -- \
  'mkdir src && tar -x -C src && cd src && git init -q && git add -Af . && git write-tree >~/source && rm -rf .git' &&
  instabox exec "$M" --stdin -- 'cat >launch.sh' <<'SH' &&
set -eo pipefail
awk '/^MemTotal/ {print int($2 / 1024)}' /proc/meminfo >~/mem.total
(while :; do awk '/^MemTotal/ {t = $2} /^MemAvailable/ {a = $2} END {print int((t - a) / 1024)}' /proc/meminfo; sleep 2; done) >~/mem.log 2>&1 </dev/null &
curl -fsSO https://nodejs.org/dist/latest-v24.x/SHASUMS256.txt
n=$(grep -o 'node-v24[.0-9]*-linux-x64\.tar\.xz' SHASUMS256.txt)
curl -fsSO "https://nodejs.org/dist/latest-v24.x/$n"
grep " $n\$" SHASUMS256.txt | sha256sum -c --quiet
mkdir node
tar -xJf "$n" -C node --strip-components=1
export PATH=$HOME/node/bin:$PATH
sudo apt-get update -qq
# The ci template's Podman lacks the pod pause helper and the network helper GitHub's runner has.
sudo apt-get install -y -qq podman catatonit slirp4netns >/dev/null
printf '[[registry]]\nlocation = "docker.io"\n[[registry.mirror]]\nlocation = "mirror.gcr.io"\n' |
  sudo tee /etc/containers/registries.conf.d/docker-hub-mirror.conf >/dev/null
grep -q "^$(id -un):" /etc/subuid || sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$(id -un)"
# InstaBox lays its own boot id file over /proc; while it is there the kernel refuses rootless containers a /proc of their own.
! grep -q ' /proc/sys/kernel/random/boot_id ' /proc/self/mountinfo || sudo umount /proc/sys/kernel/random/boot_id
sudo loginctl enable-linger "$(id -un)"
timeout 30 sh -c 'until [ -d /run/user/$(id -u) ]; do sleep 1; done'
cd src/website
node --version
npm ci --ignore-scripts --no-audit --no-fund >/dev/null
npx playwright install --with-deps chromium >/dev/null
cd ..
echo $$ >~/dev.pid
exec ./dev e2e-server
SH
  instabox exec --background "$M" -- 'bash launch.sh >dev.log 2>&1' </dev/null >/dev/null && echo started
)
```

**2. Wait until ready.** Ready means the line `Clash Lens is ready at http://127.0.0.1:5173` is in the log: the database is migrated, the 200 fake Clashers are registered, `#2PP` has been collected, and the player page, fake Google and fake Discord all answer. A healthy `/healthz` alone is not ready. Poll with a background command or Monitor, not a foreground sleep:

```sh
(
n=$(~/.bun/bin/instabox get "$M" --json | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["name"])')
[ "$n" = "clashlens-verify-$R" ] || { echo "not this run's machine: M=$M R=$R"; exit 1; }
~/.bun/bin/instabox exec "$M" -- 'grep -q "Clash Lens is ready at" dev.log && echo ready || tail -3 dev.log' </dev/null
)
```

If the log ends with `dev: ...did not become ready` or an install error, read the lines above it, then run Cleanup.

## Doctor

Read-only. Run it after launch and whenever anything looks off. Every line must pass before you drive:

```sh
(
n=$(~/.bun/bin/instabox get "$M" --json | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["name"])')
[ "$n" = "clashlens-verify-$R" ] || { echo "not this run's machine: M=$M R=$R"; exit 1; }
~/.bun/bin/instabox exec "$M" -- "$(cat <<'SH'
kill -0 "$(cat dev.pid)" && echo "stack process: up"
podman pod ps --format '{{.Name}} {{.Status}}'
podman ps --format '{{.Names}} {{.Status}}'
echo "source: $(cat source)"
curl -fsS http://127.0.0.1:5173/healthz && echo
curl -fsS http://127.0.0.1:5173/players/%232PP | grep -c 'Synthetic Clasher 001'
SH
)" </dev/null
echo "here:   $(i=$(mktemp) && cp "$(git rev-parse --git-path index)" "$i" && GIT_INDEX_FILE=$i git add -u && GIT_INDEX_FILE=$i git write-tree; rm -f "$i")"
)
```

- The pod line ends in `Running`, and every container line shows `Up`.
- `source` equals `here`. `source` is the git tree the machine built from the files it received, and `here` is your worktree's. If they differ, a file is missing or the stack runs other code than yours: Cleanup, then Launch again.
- `/healthz` answers, and the player page count is at least 1.

## Drive

There is no driver tool. Write a throwaway CommonJS Playwright script in your scratchpad (never in the repo), run it on the machine with the copy's Playwright and Chromium, then copy what it saved into your evidence folder. Use the browser tests' handles: roles and accessible names, as in `website/tests/e2e/`. Each Drive writes a fresh `out-` folder on the machine and deletes nothing; it keeps the script's result and copies its evidence even when the script fails. A script may run up to 10 minutes:

```sh
(
export PATH="$HOME/.bun/bin:$PATH"
n=$(~/.bun/bin/instabox get "$M" --json | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["name"])')
[ "$n" = "clashlens-verify-$R" ] || { echo "not this run's machine: M=$M R=$R"; exit 1; }
o=$(instabox exec "$M" -- 'mktemp -d ~/out-XXXXXX' </dev/null) &&
  instabox exec "$M" --stdin -- "cat >$o/drive.cjs" <"$SCRATCH/drive.cjs" || exit 1
instabox exec "$M" --timeout 600 -- \
  "cd $o && OUT=$o NODE_PATH=~/src/website/node_modules PATH=~/node/bin:\$PATH node drive.cjs" </dev/null; d=$?
instabox pull "$M" "$o/" "$OUT" >/dev/null || { echo "evidence copy failed"; exit 1; }
exit $d
)
```

Skeleton (`$SCRATCH/drive.cjs`; on the machine, `OUT` is the folder the evidence is copied from). Check every screen at phone size, 390 px wide, in light and dark, as well as at desktop size:

```js
const { chromium, expect } = require("@playwright/test");
const fs = require("fs");
const out = process.env.OUT;
const baseURL = "http://127.0.0.1:5173";
const errors = [];
const watch = (page) => {
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => m.type() === "error" && errors.push(`console: ${m.text()}`));
};
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ baseURL });
  await context.tracing.start({ screenshots: true, snapshots: true });
  const page = await context.newPage();
  watch(page);
  try {
    await page.goto("/players/%232PP");
    await expect(page.getByRole("heading", { name: "Synthetic Clasher 001" })).toBeVisible();
    await page.screenshot({ path: `${out}/01-player.png`, fullPage: true });
    fs.writeFileSync(`${out}/01-player.aria.txt`, await page.locator("main").ariaSnapshot());
    for (const colorScheme of ["light", "dark"]) {
      const phone = await browser.newContext({
        baseURL, colorScheme, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true,
      });
      const p = await phone.newPage();
      watch(p);
      await p.goto("/players/%232PP");
      await expect(p.getByRole("heading", { name: "Synthetic Clasher 001" })).toBeVisible();
      await p.screenshot({ path: `${out}/02-player-phone-${colorScheme}.png`, fullPage: true });
      await phone.close();
    }
  } finally {
    await context.tracing.stop({ path: `${out}/trace.zip` });
    fs.writeFileSync(`${out}/page-errors.txt`, errors.join("\n"));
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
  (
  n=$(~/.bun/bin/instabox get "$M" --json | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["name"])')
  [ "$n" = "clashlens-verify-$R" ] || { echo "not this run's machine: M=$M R=$R"; exit 1; }
  ~/.bun/bin/instabox exec "$M" -- 'p=$(podman pod ps --format "{{.Name}}")
  podman exec "$p-postgres" psql -U clashlens -d clashlens -c "SELECT count(*) FROM players"' </dev/null
  )
  ```

Feature recipes live in [`features/`](features/README.md). Read the index first.

## Evidence

Put each run's proof here in `OUT=~/clashlens-verify-evidence/$(date -u +%Y%m%dT%H%MZ)-<feature>` (create it first). It is outside the repo and outside anything Cleanup removes.

Keep, at minimum:

- A screenshot and an accessibility snapshot after each action that matters, numbered in order, so the action and its result are both visible.
- A phone-size screenshot, 390 px wide, in light and in dark, of each screen the change touches.
- `trace.zip` (open with `npx playwright show-trace`) and `page-errors.txt`. A page with a JavaScript error has not passed, even if it looks right.
- For anything that saves data: a second, read-only view of it (reload the page, or the `psql` query above), saved as text.
- `stack.txt`: the source tree, the machine's peak memory use since Launch (sampled every 2 seconds) and the last 100 lines of the worker and website logs, taken **before** Cleanup:

  ```sh
  (
  n=$(~/.bun/bin/instabox get "$M" --json | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["name"])')
  [ "$n" = "clashlens-verify-$R" ] || { echo "not this run's machine: M=$M R=$R"; exit 1; }
  ~/.bun/bin/instabox exec "$M" -- 'p=$(podman pod ps --format "{{.Name}}"); echo "source $(cat source)"
  echo "peak memory: $(sort -n mem.log | tail -n 1) of $(cat mem.total) MiB used"
  for s in worker website api; do echo "[$s]"; podman logs --tail 100 "$p-$s" 2>&1; done' </dev/null >"$OUT/stack.txt"
  )
  ```

Proof rules:

- Go through the pages the way a Clasher does. Do not call the private API, edit the database, or use routes the browser tests only use as shortcuts.
- The fake Clash, Google, Discord and archive services are the only fakes allowed; they stand where production talks to outside services.
- When a recipe's starting state is missing (for example, a feature needs a Season of history the 200 fake Clashers do not have), report the step as failed with the reason. Do not weaken the recipe to make it pass.

## Cleanup

Always run this with your `M` and `R`, including after a failed launch or drive. It deletes this run's machine, with its stack and files, then checks it is gone. It refuses a machine whose name does not carry your `R`. It leaves the evidence folder here alone.

```sh
(
export PATH="$HOME/.bun/bin:$PATH"
n=$(instabox get "$M" --json 2>/dev/null | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["name"])' 2>/dev/null)
case $n in "" | "clashlens-verify-$R") ;; *) echo "not this run's machine: M=$M R=$R"; exit 1 ;; esac
[ -z "$n" ] || instabox rm "$M" --yes >/dev/null 2>&1
instabox get "$M" >/dev/null 2>&1
case $? in 4) echo "removed: machine $M is gone" ;; 0) echo "LEFTOVER: machine $M"; exit 1 ;; *) echo "CANNOT CHECK: machine $M"; exit 1 ;; esac
)
```

Expect `removed: machine ... is gone` and status 0; then `ls "$OUT"` lists your evidence. Any `LEFTOVER` or `CANNOT CHECK` line is a failed cleanup: report it.

## Website tests on InstaBox

This runs the website's own checks on a new InstaBox machine; GitHub's checks stay the final gate before merge. From your worktree's root, with your work committed, it sends `HEAD` and runs what CI's website job runs, except the dependency audit, with `CI=true` as on GitHub: `npm ci` from the lock file, `npm test` (types, lint, format and unit tests), then `npm run test:e2e` (the production build, a fresh `./dev e2e-server` stack and every browser test in Chromium and WebKit, in one go instead of CI's two halves). To run only some browser tests, set `E` to their files, such as `E=tests/e2e/player.spec.ts`; `E='--repeat-each=10 tests/e2e/player.spec.ts'` runs one ten times.

```sh
E=
(
set -o pipefail
export PATH="$HOME/.bun/bin:$PATH"
M=clashlens-web-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n') I= f=
room() {
  u=$(instabox usage --json) && l=$(instabox ls --meta use=clashlens-checks --json) || return 1
  python3 -Ic '
import json, sys
cost, ours, add = json.loads(sys.argv[1])["cost"], json.loads(sys.argv[2]), int(sys.argv[3])
cpu = add + sum(m.get("vcpus", 8) for m in ours)
mem = add * 2048 + sum(m.get("memMiB", 16384) for m in ours)
left = cost["creditRemainingUSD"]
print(f"InstaBox: ${left:.2f} credit left this month; Clash Lens machines would use {cpu} vCPU, {mem} MiB")
if left < 1 or cost["overageUSD"] > 0 or cpu > 8 or mem > 16384:
    print("BUSY: under $1 of credit left, or no room within 8 vCPU and 16 GiB")
    sys.exit(75)
' "$u" "$l" "$1"
}
gone() {
  s=$?; [ -z "$f" ] || kill "$f" 2>/dev/null
  instabox rm "${I:-$M}" --yes >/dev/null 2>&1; instabox get "${I:-$M}" >/dev/null 2>&1
  case $? in 4) ;; 0) echo "LEFTOVER: machine $M"; [ $s != 0 ] || s=1 ;; *) echo "CANNOT CHECK: machine $M"; [ $s != 0 ] || s=1 ;; esac
  exit $s
}
S=$(cat <<'SH'
set -eo pipefail
export CI=true
t=$(awk '/^MemTotal/ {print int($2 / 1024)}' /proc/meminfo)
(while :; do awk '/^MemTotal/ {t = $2} /^MemAvailable/ {a = $2} END {print int((t - a) / 1024)}' /proc/meminfo; sleep 2; done) >~/mem.log 2>&1 </dev/null & w=$!
trap 'kill $w || :; echo "peak memory: $(sort -n ~/mem.log | tail -n 1) of $t MiB used"' EXIT
curl -fsSO https://nodejs.org/dist/latest-v24.x/SHASUMS256.txt
n=$(grep -o 'node-v24[.0-9]*-linux-x64\.tar\.xz' SHASUMS256.txt)
curl -fsSO "https://nodejs.org/dist/latest-v24.x/$n"
grep " $n\$" SHASUMS256.txt | sha256sum -c --quiet
mkdir node
tar -xJf "$n" -C node --strip-components=1
export PATH=$HOME/node/bin:$PATH
sudo apt-get update -qq
# The ci template's Podman lacks the pod pause helper and the network helper GitHub's runner has.
sudo apt-get install -y -qq podman catatonit slirp4netns >/dev/null
printf '[[registry]]\nlocation = "docker.io"\n[[registry.mirror]]\nlocation = "mirror.gcr.io"\n' |
  sudo tee /etc/containers/registries.conf.d/docker-hub-mirror.conf >/dev/null
grep -q "^$(id -un):" /etc/subuid || sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$(id -un)"
sudo loginctl enable-linger "$(id -un)"
timeout 30 sh -c 'until [ -d /run/user/$(id -u) ]; do sleep 1; done'
cd src/website
node --version
npm ci --ignore-scripts --no-audit --no-fund
npm test
npx playwright install --with-deps chromium webkit >/dev/null
npm run test:e2e -- --reporter=dot $E
SH
)
h=$(git rev-parse --verify HEAD) || exit
p=$(git ls-tree -rz --name-only "$h" | tr '\0' '\n') || exit
k=$(printf '%s\n' "$p" | git check-ignore --no-index --stdin; [ $? != 128 ] || echo "git check-ignore failed"
  printf '%s\n' "$p" | grep -E '(^|/)(\.env(\.[^/]*)?|\.?app\.env[^/]*|[^/]*\.env|\.npmrc|\.netrc|credentials[^/]*\.json|id_(rsa|ecdsa|ed25519)[^/]*|[^/]*\.(secret|pem|key|p12|sqlite3?|db|dump))$|(^|/)secrets/' |
  grep -vE '(^|/)\.env\.example$'; :)
[ -z "$k" ] || { printf '%s\n' "$k" | sort -u; echo "PRIVATE: git would send the files above; take them out of git first"; exit 1; }
exec 9>>"$HOME/.cache/clashlens-instabox.lock"
flock -w 600 9 || { echo "BUSY: another Clash Lens run is still making its machine"; exit 75; }
room 4 || exit
trap gone EXIT; trap 'exit 1' HUP INT TERM
c=$(instabox create --name "$M" --template ci --vcpus 4 --mem-mib 8192 --secrets none --no-vault --fail-fast \
  --auto-suspend 10m --max-run-minutes 60 --delete-after 3h --ready-timeout 5m --meta use=clashlens-checks --json 9>&-) || exit
I=$(printf '%s' "$c" | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["id"])') || exit 1
exec 9>&-
git archive "$h" | instabox exec "$I" --stdin --timeout 600 -- 'mkdir src && tar -x -C src' &&
  # InstaBox lays its own boot id file over /proc; while it is there the kernel refuses rootless containers a /proc of their own.
  # It goes before the job starts: InstaBox reports a job that sees the boot id change as ended, with no exit status.
  instabox exec "$I" -- "! grep -q ' /proc/sys/kernel/random/boot_id ' /proc/self/mountinfo || sudo umount /proc/sys/kernel/random/boot_id" </dev/null &&
  { printf 'E=%q\n' "$E"; printf '%s\n' "$S"; } | instabox exec "$I" --stdin -- 'cat >run.sh' &&
  j=$(instabox exec --background "$I" --json -- bash run.sh </dev/null | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["jobId"])') ||
  exit 1
instabox jobs logs "$I" "$j" -f & f=$!
wait $f; s=$?; f=; [ $s = 75 ] && s=1; exit $s
)
```

- Only the commit `HEAD` named when the run started reaches the machine, and the run stops before it makes one if git would send a private file. When the run ends, even after a failure or Ctrl-C, it deletes the machine and checks it is gone; `LEFTOVER` or `CANNOT CHECK` fails a passing run, and a failing run keeps its own status. The output ends with the machine's peak memory use.
- If the connection drops, the run fails here and deletes the machine; run it again.
