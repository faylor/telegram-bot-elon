"""Replies for commands typed without what they need.

The older handlers match '/news btc' style text, so a bare '/news' matched nothing
and the bot stayed silent. Imported before them in bot.py; only bare commands land here.
"""
from aiogram import types

from .bot import dp

USAGE = {
    "news": "/news btc  (latest headlines for a coin)",
    "watch": "/watch sol  (add a coin to the watch list)",
    "remove": "/remove sol  (take a coin off the watch list)",
    "pix": "/pix rocket  (a picture of anything)",
    "ai": "/ai what's the best meme coin?  (ask the AI)",
    "userprices": "/userprices usd  (or btc: what your prices show in)",
    "checktrades": "/checktrades btc",
    "hodlbuy": "/hodlbuy btc  or  /buy eth btc ada",
    "buy": "/buy eth btc ada  (HODL wallet)",
    "hodlbuyat": "/hodlbuyat eth 3450.5 0.051  (price in USD and BTC)",
    "hodlsell": "/hodlsell btc  or  /sell eth btc",
    "sell": "/sell eth btc  (HODL wallet)",
    "hodldeletecoins": "/hodldeletecoins doge aave  (removes without scoring)",
    "bet": "/bet btc 98.5k eth 3.4k  (send it to me privately)",
    "summary": "/summary has retired. Try /bag, /ladder, /chart btc or /positions.",
}


def _bare(message):
    return not message.get_args().strip()


@dp.message_handler(_bare, commands=list(USAGE))
async def usage(message: types.Message):
    await message.reply("Usage: " + USAGE[message.get_command(pure=True).lower()])
