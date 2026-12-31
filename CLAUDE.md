# Bartendro (Kevin's fork) - Python 3 rewrite

Python 3 rewrite of the Bartendro cocktail robot's Raspberry Pi software (FastAPI web app +
hardware driver), keeping the original router board, dispensers and AVR firmware. Fork of
partyrobotics/bartendro: `origin` = github.com/kcriqui/bartendro (**public**), `upstream` =
partyrobotics. **Work on branch `modernize`.**

## Rules

- At the start of a session, read `.claude/memory/status.md`.
- Memory for this project lives in `.claude/memory/` (in the project folder, not the per-computer
  private folder). Save new memories there. It is **gitignored** (`.claude/memory`, no trailing
  slash - it's a link into the private `kcriqui/claude-memory` repo): the repo is public,
  so personal notes, people, addresses, IPs and NAS details go there, never in `docs/` or here.
  A fresh clone has no `.claude/memory`: clone `claude-memory` beside this repo, then
  `ln -s ../../claude-memory/bartendro .claude/memory`. Commit and push both repos.
- Commit / push / redeploy only when Kevin asks. Run `pytest` first and stop if anything fails.
- Never run pumps on real hardware without Kevin's go-ahead.
- Never type passwords. Never commit secrets.
- Keep code Python 3.11-compatible (Pi OS Bookworm; Trixie has 3.13). Target hardware: Pi 3B+ / Pi 4 only.
- Don't bring back the static GitHub Pages demo unasked. Don't merge PR #1 unasked.

## Docs (read as needed)

Private (`.claude/memory/`, not on GitHub):
- [Status & next steps](.claude/memory/status.md) - current work, what's next, backlog
- [Decisions](.claude/memory/decisions.md) - personal / operational decisions and why, what's in public history
- [At David's](.claude/memory/at-davids.md) - joining a new Wi-Fi away from home, getting to the bot, checks without Claude
- [Gotchas](.claude/memory/gotchas.md) - calibration, test pours, working on the bot from the laptop, using the board programmer safely
- [Operations](.claude/memory/operations.md) - working with Kevin, reaching the Pis, 15 simulated pumps on the Pi, checking a change on this PC, NAS access, the hosted demo, redeploying
- [LED ideas](.claude/memory/led-ideas.md) - more interesting pump LEDs: limits, new pump firmware, bootloaders, first step; what our own firmware builds were tested on
- [Demo logs](.claude/memory/demo-logs.md) - what the demo's access logs have shown
- [Bring-up log](.claude/memory/bring-up-log.md) - first real-hardware work from 2026-12-11: pump tests, router, RTC, hotspot, Pi 3B+ on Trixie
- [Code review findings](.claude/memory/code-review-findings.md) - the two 2026-12-15 reviews: what was fixed, what is still open ([brief](.claude/memory/code-review-brief.md))
- [UI speed brief](.claude/memory/ui-speed-brief.md) - page times on the Pi 3B+ and the rules for the UI speed review
- [UI speed findings](.claude/memory/ui-speed-findings.md) - where the time went, what was built (items 1-8) and measured, what is left

Public (`docs/`):
- [docs/roadmap.md](docs/roadmap.md) - goal and milestones
- [docs/architecture.md](docs/architecture.md) - code map, web app features, simulator page, pour mixing, speed / single-process design, schema changes
- [docs/recipes.md](docs/recipes.md) - bundled recipes, recipe rules (pumped vs by hand, ice, specific spirits), naming, small pours
- [docs/development.md](docs/development.md) - setup, tests / lint / coverage, local preview, Windows gotchas
- [docs/hosting.md](docs/hosting.md) - hosting a demo bot (TrueNAS + Tailscale Funnel), access log, `check_demo_log.py`
- [docs/project-notes.md](docs/project-notes.md) - technical decisions and findings: touchscreens, mini-router firmware, bot database, robot art, Bar2D2, Pi performance, dispenser LEDs
- [docs/pi-setup.md](docs/pi-setup.md) - setting up a real Pi, what to check on real hardware
- [docs/programming-boards.md](docs/programming-boards.md) - flashing router / dispenser boards: images, fuses, dispenser IDs, power warnings, testing
- [docs/building-a-bot.md](docs/building-a-bot.md) - B7 / B15 tube and cable lengths, torques, parts
- [docs/plans/](docs/plans/) - approved plans
- [Davids-ideas.md](Davids-ideas.md) - David's UI feedback checklist (backlog)
