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
- Ask me before you: commit, push, open or merge a PR, deploy, delete data, delete files you didn't create this session, add a dependency, add a new script or tool, or touch anything under `deploy/`.
- Don't add rules to this file. Suggest them to me.

## Product words

Use these exactly.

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
- **Projected place**: the one estimated rank the Legend day card shows for the next Reset. It is the middle result of 200 imagined finishes of the day, copied from the last 7 days, and always falls inside the Next Reset range.
- **Variant**: a split of an army type by the hero equipment its attacks used, from a hand-kept list (for example Revenge Hydra), with an army matching none in its type's Other.
- **Alert picture**: the picture of a player's Legend day so far, at the bottom of each Discord attack alert and in /stats, light unless the Clasher turns on Dark picture.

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

I define what the product should do. Code, tests and docs show what got built, not what has to stay. Open GitHub issues record what we agreed. When code, docs and issues disagree, tell me. Don't pick one silently.
