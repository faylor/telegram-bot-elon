# Shopbot

A Telegram shopping list that lives in Home Assistant's **Shopping List**
(`todo.shopping_list`). Add things from Telegram, the HA app, a dashboard or by
voice; they all see the same list. Separate from the Elon game bot.

It runs as a container next to Home Assistant and polls Telegram, so Home
Assistant never has to be reachable from the internet.

## Commands

| Command | What it does |
|---|---|
| `/pickup` | Show the list, numbered |
| `/+ milk, eggs` | Add (commas or new lines for several) |
| `/- eggs` · `/- 2` · `/- salmon` | Tick off by name, number from `/pickup`, or part of a name |
| `/shop` | Keyboard of items to tap off in the shop; **-- Done --** to finish |
| `/clearlist` | Tick off everything |
| `/import` + lines | Paste a list, one item per line (skips what's already there) |
| `/fav` | Keyboard of your usual items to tap onto the list; ⏰ marks ones you're usually buying again by now |
| `@shop_pig_bot mi` | Type the bot's name and a few letters in the chat: suggestions as you type, tap to add |
| `/id` | Show the chat id (works in any chat) |

Ticked-off items are marked **completed** in Home Assistant, not deleted, so
nothing is lost by a wrong tap. Clear them in HA with "Remove completed items".

## Setup on a Synology (Home Assistant in Container Manager)

1. **Shopping List in HA.** Settings > Devices & services. If "Shopping List"
   isn't there, Add integration > Shopping List.
2. **HA token.** Your HA profile (bottom left) > Security > Long-lived access
   tokens > Create token. Name it `shopbot` and copy it.
3. **New Telegram bot.** In Telegram, message @BotFather:
   - `/newbot`, pick a name, copy the token
   - `/setprivacy`, pick the bot, **Disable**, so it sees `/+`, `/-` and the
     `/shop` keyboard taps in a group
   - `/setinline`, pick the bot, placeholder `add an item…` (turns on suggestions as you type)
   - add the bot to your shopping group
4. **Container.** DSM > Container Manager > Project > Create. Name `shopbot`,
   path e.g. `/docker/shopbot`, "Create docker-compose.yml", paste
   [docker-compose.yml](docker-compose.yml), fill in the two tokens, Next > Done.
5. **Allow your chat.** Send `/id` in the group, put the number (with its minus
   sign) in `ALLOWED_CHAT_IDS`, and in Container Manager: Project > shopbot >
   Action > Build (or Stop/Start) so it picks up the change. Several chats:
   `-100123,-100456`.
6. **Import the old list.** Send `/import` with the backup pasted underneath,
   then `/pickup`.

If HA isn't on host networking, set `HA_URL` to `http://<NAS IP>:8123`.

## Favourites and suggestions

Every add and tick-off is counted in `data/history.json` in the project folder
(first run seeds it from what's in Home Assistant, completed items included).
`/fav` ranks items by how often they're bought; an item bought at least twice is
"due again" once the usual gap since you last bought it has passed. Suggestions
as you type only answer people who've used the list in an allowed chat.

## Updating

The image is rebuilt on every change to `shopbot/` on `main`. In Container
Manager: Image > `ghcr.io/faylor/shopbot` > Update (or Project > Action > Build).

## Development

```
cd shopbot
uv sync
uv run pytest
```
