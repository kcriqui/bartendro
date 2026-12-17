# Development workflow

## Setup

Python 3.11+, then `pip install -e ".[dev]"` in the repo (puts `bartendro-hw` / `-db` / `-web` on
PATH, plus pytest, pytest-cov, ruff, vulture). Plans go in `docs/plans/<date>-<topic>.md`; scratch
databases, renders and logs in `build/` (git-ignored; the preview servers in `.claude/launch.json`
use relative paths into it).

## Tests and code quality

- `pytest` (no hardware needed; about 2 minutes). `bartendro-hw --sim N ...` for the hardware CLI.
  `tests/test_app_js.py` needs Node on the PATH (skipped without it); `tests/test_shutdown.py`
  starts the real server on a free local port.
- **Before committing, run pytest and stop if anything fails.** A `| tail` pipe hides the exit code -
  that once let a failing commit through.
- Lint: `py -m ruff check src tests scripts` (config in pyproject; must stay clean). `ruff format`
  isn't applied (it would reflow ~35 files). Review ruff's `--unsafe-fixes` by hand: SIM118 turned
  `col in row.keys()` into `col in row`, which is wrong for a `sqlite3.Row` (searches the values).
- Coverage: `pytest --cov=bartendro --cov-report=term-missing` (86% overall; the real-hardware
  paths in router.py / status_led.py / connect.py can only run on a Pi; driver.py's error paths are
  the riskiest gap).
- Dead code: `vulture src/bartendro` - mostly false alarms (routes, SQLAlchemy events, migrations).

## Local preview

`bartendro-web --sim 15 --start-from deploy/demo-bot.db --db <scratch>/demo.db --port 8093
--no-uploads --dev` - restart it after Python changes; `--dev` makes template edits live (without it
templates are read once); static files are always live.
- `.claude/launch.json` has this as `bartendro-demo-copy` (port 8093, db in `build/sim-test/`).
- Watching the pumps: the **Sim** link in the top bar opens `/sim` in a second window (simulated
  pumps only).
- `?party=<id>` previews a party via a cookie shared by every localhost port; `?party=0` clears it.
- The built-in browser pane throttles animations while it's hidden.
- Visual work: show it in the preview, or a `build/` scratch page served with `py -m http.server`.

## Windows gotchas

- Use `py`, not `python3` (the Windows store stub hangs).
- Bash heredocs mangle backslash escapes (`\n`, `\b` in Windows paths): write scripts to a file, or
  use the Edit tool for strings with escapes.
- Time local servers with `127.0.0.1`, not `localhost` (name lookup adds ~0.3 s).
- Scripts printing non-ASCII to the console show "�": set `PYTHONIOENCODING=utf-8`.
- Files on a network share written by a container can show up a minute late (SMB caching).

