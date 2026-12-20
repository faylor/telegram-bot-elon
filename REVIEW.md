# Elons A Bot: code review and upgrade plan (Dec 2026)

This branch (`modernize-2026`) is phase 1: get the bot onto a supported Python and
current libraries with as few behaviour changes as possible, and fix the things that
are broken or risky today. Phase 2 (below) is the bigger rewrite onto aiogram 3.

## Phase 1: what this branch changes

| Area | Before | Now | Why |
|---|---|---|---|
| Python | 3.9.16 via `runtime.txt` | 3.11 via `.python-version` | 3.9 is end-of-life; Heroku now reads `.python-version`. |
| Telegram library | aiogram 2.11.2 (2020) | aiogram 2.25.2 (last 2.x) | Same API, so handlers are untouched; runs on modern Python. |
| HTTP stack | aiohttp 3.7, cchardet, uvloop 0.14 | aiohttp 3.8.6 | Old pins have no wheels for current Python and fail to build. |
| Other deps | 2020 pins, dev tools in prod | Current pins, dev tools removed | Smaller, faster builds; security fixes. |
| Start command | `ado start` (ado-py) | `python -m bot` | One less dependency; standard entry point. |
| Webhook URL | `/webhook/<bot token>` | `/webhook/<hash of token>` | The token was appearing in Heroku router logs. The webhook is re-registered on startup, so nothing to do by hand. |
| `/ai`, `/models` | Legacy `openai` SDK; `/ai` called a chat model through the old Completions endpoint, so it could not work | Shared `bot/llm.py` helper (free Groq/Gemini/OpenRouter tiers, Claude or OpenAI) | Works again, no SDK version lock-in; MoonBot uses the same helper. |
| Regexes | Plain strings with `\s` etc. | Raw strings | Python 3.12+ turns these warnings into errors. |
| Dead deps | `cryptowatch-sdk`, `openai`, `ado-py`, `autopep8`... | Removed | Cryptowatch shut down; the modules that used it aren't imported. |

Not changed on purpose: game rules, Redis keys, command names, MoonBot behaviour.

## How to test before merging

1. Create a Heroku **staging app** (or a review app) with its own bot token from
   @BotFather and its own Redis add-on, so the live game isn't touched.
2. Deploy this branch there, set the same config vars (plus `HEROKU_APP_NAME` for
   the staging app), and check the logs for a clean start.
3. Smoke test in a test group: `/help`, `/$btc`, `/chart btc`, `/grab`, `/dump`,
   `/ladder`, a power card, `/robot`, `/robotgo`, `/ai hello`, `/models`.
4. Then merge and deploy to the live app.

Nothing here could be run end-to-end in the session that made it (no package
installs or Telegram access there); files were syntax-checked on Python 3.11+ and
MoonBot's trading logic was unit-tested with stubs.

## Findings still open (phase 2 and housekeeping)

**Reliability**
- Many handlers call `requests` directly inside `async def`, which blocks the whole
  bot while a price API is slow. Move to `aiohttp`/`httpx` or `run_in_executor`.
- FSM state uses `MemoryStorage`, so any conversation in progress is lost whenever
  the dyno restarts or sleeps. Use Redis-backed storage.
- Broad `except Exception` blocks often swallow errors silently; `logging.warn` is
  deprecated (`logging.warning`).
- If the Heroku app runs in the US region, Binance's API refuses US IP addresses;
  price lookups via `get_bn_price` would fail there. Check the app region (EU is fine).

**Dead or risky features**
- Twitter/X streaming (`/startstream`, `twits.py`) needs a paid X API tier now.
- `streamprices.py` / `datawatcher.py` (Cryptowatch) and `bn_userSocket.py` (Twisted)
  are dead code.
- `bn_wallet.py` / `bn_testorders.py` can place **real Binance orders** with
  `BN_API`/`BN_SECRET`. Worth confirming who can run those commands, or disabling them.
- `MAX_TRADES = 12500` makes the trade limit effectively unlimited; intended?

**Structure**
- `from .module import *` everywhere plus circular imports through `bot.py` make the
  code hard to follow and test. Replace with explicit imports / routers.
- Redis key formats are spread across modules as string literals; centralise them.
- ~~No tests.~~ Game logic now tested (see Phase 2 progress).

## Phase 2 progress

**Step 1 done (branch `phase2-gamecore-tests`): game logic under test.**

- `bot/keys.py`: Redis key formats and game constants, with no env vars, so they
  import without a bot token. `settings.py` re-exports them.
- `bot/gamecore.py`: balances, buy, sell, fees, Free Parking, red shell, ghost swap.
  Plain functions that take the Redis client, no Telegram. `virtualwallet.py`,
  `robot.py` (and `bets.py` through the old wrappers) now call it. Redis keys and
  JSON shapes are unchanged.
- `tests/`: 32 tests against an in-memory Redis stand-in. Run `python -m pytest`
  (or `python -m unittest`); GitHub Actions runs them on every push.

Bugs fixed along the way:

| Bug | Effect before |
|---|---|
| `.python-version` was gitignored, so never committed | Heroku ignored the 3.11 pin and used its default Python |
| `/dump` on a coin you don't hold | Crashed (`.decode` on `None`); user got "Fail. You Idiot" |
| Sale after the holding vanished (e.g. draw_4 between `/dump` and the answer) | Paid out the sale, then noticed the holding was gone |
| `/dump` checked the coin count from when the command was typed | Could sell more than currently held |
| Red shell lock set at a whole second (no microseconds) | Lock unreadable; `/grab` and `/dump` crashed for 24h |
| Ghost swap rewrote keys with `str.replace(user_id, ...)` | Corrupted the chat id if it contained the user id |
| Power card coin bonus used `int(balance)` | Dropped the cents from the balance |
| draw_4 retried forever when the price API returned 0 | Bot hung (blocking loop that never yields) |

Game-rule changes:
- `/grab` on a coin you already hold (and draw_4 landing on one) now stores the
  average price paid, not the latest price, so the profit/loss shown on the next
  sale is right. Balances are unaffected. Existing holdings keep their stored price
  until topped up.

Still open:
- Buys pay no fee; sells pay 0.22% into Free Parking. Intended?

**Dependencies managed with uv.** `pyproject.toml` + `uv.lock` replace
`requirements.txt` (Heroku refuses builds that have both). Heroku runs
`uv sync --locked --no-default-groups`, so every package version is pinned by the
lockfile and dev tools (pytest) stay off the dyno. To change a dependency, edit
`pyproject.toml` on a branch: the `uv lock` workflow regenerates and commits
`uv.lock`. Locally: `uv sync`, then `uv run pytest`.

## Phase 2: aiogram 3

aiogram 3 is a different API (Routers, `F` magic filters, `CommandObject` instead of
`get_args()`, new keyboard builders, webhook via `aiohttp` app with a `secret_token`).
Roughly 100 handlers across 10 modules need converting. Suggested order:

1. Add tests around the game logic first (no Telegram needed).
2. Introduce one Router per module (`wallet`, `game`, `bets`, `robot`...), converting
   handlers module by module; keep Redis keys identical so the live game carries on.
3. Switch the webhook to aiogram 3's aiohttp integration with `secret_token`.
4. Replace blocking `requests` with `aiohttp`, Redis with `redis.asyncio`.
5. Remove the dead modules above.
