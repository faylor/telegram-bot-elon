import logging
import json
import requests
import redis
import asyncio
from aiogram import Bot, types
from aiogram.contrib.middlewares.logging import LoggingMiddleware
from aiogram.dispatcher import Dispatcher, filters
from aiogram.utils.executor import start_webhook
from aiogram.dispatcher.webhook import SendMessage
from aiogram.utils.markdown import escape_md
from .settings import (TELEGRAM_BOT, HEROKU_APP_NAME,
                          WEBHOOK_URL, WEBHOOK_PATH,
                          WEBAPP_HOST, WEBAPP_PORT, REDIS_URL)

from aiogram.contrib.fsm_storage.memory import MemoryStorage

from .twits import Twits, get_stream
from .thecats import getTheApiUrl, get_a_fox, search_pix
from .prices import get_price, round_sense, get_news, get_rapids
# from .datawatcher import DataWatcher
from .streambn_prices import Bntream

r = redis.from_url(REDIS_URL, ssl_cert_reqs=None)

bot = Bot(token=TELEGRAM_BOT)
storage = MemoryStorage()
dp = Dispatcher(bot, storage=storage)
dp.middleware.setup(LoggingMiddleware())
twits = Twits()
data_watcher = Bntream()

from .trading import trading_loop  # first: see bot/trading.py
from . import quicktrade  # noqa: F401  bare /grab and /dump buttons, before the old handlers
from . import usage  # noqa: F401  replies for bare /news, /watch, /ai ...
from .shoppinglist import *
from .watchalts import *
from .watchlist import *
from .wallet import *
from .virtualwallet import *
from .bets import *
from .user import *
from .chart import *
from .bn_wallet import *
from .robot import *

@dp.message_handler(commands=['elon', 'Elon', 'elon?', 'Elon?', 'help', 'me', 'start'])
async def send_help(message: types.Message):
    out = """  
Elons A Bot: 

SETTINGS:
  User Prices in BTC: /userprices btc   
  User Prices in USD (Default): /userprices usd

COIN INFORMATION:
  Get Price: /$btc /$aave ..etc
  News Summary: /news btc
  Rapid changers: /rapid  or  /pump
  Charts: /chart btc   /chart sol 4h   /chart eth 1d 200   /chart eth btc (priced in BTC)
          /fibs btc 15m  (Fibonacci levels)   /fibex sol  (+ extensions and the BTC pair)
          /line btc  (24h price card)
            Time Periods: 1m, 3m, 5m, 15m, 30m, 1h, 2h, 4h, 6h, 12h, 1d, 3d, 7d  

WATCH COINS (PER CHAT):
  Watch table: /$ /lambo /prices 
  Order table: /$ 1h /$ 24h /$ price 
  Add To watch: /watch <coin> (eg: /watch eth)
  Remove from watch: /remove <coin> (eg: /remove aave)
  View ATH on watch list: /alts

BAGS WALLET (Advanced - Per Chat):
  Buy: /grab (buttons) or /grab btc
  Sell: /dump (buttons for what you hold) or /dump btc
  View Balance (in user price setting): /bag     
  View Balance in BTC: /bag btc     
  View Balance in USD: /bag usd
  
  LEAGUE (Advanced):
    Clear Bags: /clearbags
    Give Everone 1000: /gimme
    View Ladder: /ladder
    Robot player: /robot (status)  /robotgo (make it trade now)  /robotlevel (1 Rookie, 2 Pro, 3 Shark)  /recap
    Evil twin: /doombot  (does the opposite of every MoonBot trade; /doombot match evens their bags; /doombot off to pause)
    Lazy mode: /trade  (buttons for everything below)
    Bets that it falls/rises: /put or /call for buttons, or type /put xrp -3% 3d 1000 (any order)
    Short: /short (buttons) or /short sol 25%   close: /cover sol
    Orders: /limitbuy /limitsell /stop (buttons) or /stop eth 2500
    See them: /positions (Sell options early, Cover shorts, Cancel orders)
    ** Score based on USD. 

HODL WALLET (Basic - Warning Per User!):
  Buy: /hodlbuy btc     or multple: /buy eth btc ada
  BuyAt: /hodlbuyat eth 34521.23 0.21   (Price in USD and BTC)
  Sell: /hodlsell btc    or mulitple: /sell eth btc aave
  Remove:/hodldeletecoin doge aave etc.  Deletes without counting score
  View Balance (in user price setting): /hodl     
  View Balance in BTC: /hodl btc     
  View Balance in USD: /hodl usd

  LEAGUE (Basic):
    Start Season: /newseason
    Show Standings: /league      
    ** Score is simply adding up change % on each sell action. 

GUESS THE PRICE GAME:
  Start a new round: /startbets  
  Add your bet: /bet btc 12.3k eth 1.2k 
  View current bets: /bets
  Finish a round: /stopbets
  View Winners: /totes or /leaderboard
  Clear Winner: /clearbetstotals
  Update Winners, adds one to the user calling it: /add1
  Update Winners, removes one from calling user: /minus1

Fun: 
  /jelly <name>  
  /green <anything> 
  /red <anything> 
  /doge 
  /cat
  /fox  or /foxy
  /pix <anything>
  /remind

RANDOM:
  /pickup   (shopping list, numbered)
  /+ milk, eggs   (add, commas for several)
  /- eggs  or  /- 2   (remove by name, number or part of a name)
  /shop   (tap items off while shopping)
  /clearlist   (empty the list)

* NOTHING I SAY IS FINANCIAL ADVICE * NOTHING! Built For Fun.

APIS: 
  GeckoCoin
  CoinMarketCap
  cryptometer
  cryptorank
  messari
  cryptowat.ch
    """
    await bot.send_message(chat_id=message.chat.id, text=out)


@dp.message_handler(commands=['smiles'])
async def startPriceWatch(message: types.Message):
    try:
        await bot.send_message(chat_id=message.chat.id, text="Trying to start...")
        data_watcher.add_chat_id(message.chat.id)
        data_watcher.start()
        await bot.send_message(chat_id=message.chat.id, text="Running...")
    except Exception as e:
        logging.error("START UP ERROR:" + str(e))
        await bot.send_message(chat_id=message.chat.id, text="Failed to Start Stream")

@dp.message_handler(commands=['cries'])
async def stopPriceWatch(message: types.Message):
    try:
        logging.warn("____CHAT IT_____ " + str(message.chat.id))
        await bot.send_message(chat_id=message.chat.id, text="Trying to stop price watch...")
        # crytream.remove_chat_id(message.chat.id)
        data_watcher.stop()
        await bot.send_message(chat_id=message.chat.id, text="Stopped.")
    except Exception as e:
        logging.error("START UP ERROR:" + str(e))
        await bot.send_message(chat_id=message.chat.id, text="Failed to Start Stream")

@dp.message_handler(commands=['startstream'])
async def startStream(message: types.Message):
    try:
        logging.warn("____CHAT IT_____ " + str(message.chat.id))
        twits.add_chat_id(message.chat.id)
        await bot.send_message(chat_id=message.chat.id, text="Trying to running...")
        get_stream(twits)
        await bot.send_message(chat_id=message.chat.id, text="Running...")
    except Exception as e:
        logging.error("START UP ERROR:" + str(e))
        await bot.send_message(chat_id=message.chat.id, text="Failed to Start Stream")


@dp.message_handler(commands=['stopstream'])
async def stopStream(message: types.Message):
    try:
        twits.remove_chat_id(message.chat.id)
    except Exception as e:
        logging.error(str(e))
        await bot.send_message(chat_id=message.chat.id, text="Failed to Stop Stream")


@dp.message_handler(commands=['doge', 'dog'])
async def sendDogImage(message: types.Message):
    url = getTheApiUrl('dog')
    await bot.send_photo(chat_id=message.chat.id, photo=url)

@dp.message_handler(commands=['cate', 'cat'])
async def sendCatImage(message: types.Message):
    url = getTheApiUrl('cat')
    await bot.send_photo(chat_id=message.chat.id, photo=url)

@dp.message_handler(commands=['fox', 'foxy'])
async def sendFoxImage(message: types.Message):
    url = get_a_fox()
    await bot.send_photo(chat_id=message.chat.id, photo=url)

@dp.message_handler(filters.RegexpCommandsFilter(regexp_commands=[r'^/pix ([\s0-9.,a-zA-Z]*)']))
async def get_pix(message: types.Message, regexp_command):
    name = regexp_command.group(1)
    url = search_pix(name)
    if url is None:
        await bot.send_message(chat_id=message.chat.id, text=f'Sorry Nothing Found.')
    else:
        await bot.send_photo(chat_id=message.chat.id, photo=url)

@dp.message_handler(filters.RegexpCommandsFilter(regexp_commands=[r'^/red(?![a-zA-Z])([a-zA-Z\s]*)']))
async def send_red(message: types.Message, regexp_command):
    # Was send_sticker with a Tenor web page link, which Telegram rejects.
    await bot.send_message(chat_id=message.chat.id, text="🔴💥 Rapid unscheduled disassembly. 💥🔴")

@dp.message_handler(filters.RegexpCommandsFilter(regexp_commands=[r'^/jelly([\sa-zA-Z]*)']))
async def send_jelly(message: types.Message, regexp_command):
    name = regexp_command.group(1)
    await bot.send_message(chat_id=message.chat.id, text=f'Hello {name}, you have Jelly Hands. Love Elon. Kisses.')
    await bot.send_message(chat_id=message.chat.id, text="🤣🪼")

@dp.message_handler(filters.RegexpCommandsFilter(regexp_commands=[r'^/green(?![a-zA-Z])([a-zA-Z\s]*)']))
async def send_green(message: types.Message, regexp_command):
    await bot.send_message(chat_id=message.chat.id, text="🟢🚀 To the moon! 🚀🟢")

@dp.message_handler(commands=['remind'])
async def send_reminder(message: types.Message):
    await message.reply(f'Yo! Get a wallet. Idjiot.')


# @dp.message_handler(commands=['summary'])
# async def send_summary(message: types.Message):
#     await prices(message)
#     await prices_alts(message)
#     await send_balance(message, None)


@dp.message_handler(commands=['pump', 'rapid'])
async def send_rapids(message: types.Message):
    try:
        array_rapids = get_rapids()
        out = "Most Recent Mover +/- more than 3%:\n<pre>"
        i = 0
        for rap in array_rapids:
            if i > 15:
                break
            if abs(rap["change_detected"]) > 3:  
                out = out + rap["pair"] + ": " + str(rap["change_detected"]) + "%\n"
                i = i + 1
            else:
                break
        out = out + "</pre>"
        await bot.send_message(chat_id=message.chat.id, text=out, parse_mode="HTML")
                
    except Exception as e:
        logging.warn("Could not load rapids:" + str(e))

@dp.message_handler(filters.RegexpCommandsFilter(regexp_commands=['^/news ([a-zA-Z]*)']))
async def find_news(message: types.Message, regexp_command):
    try:
        symbol = regexp_command.group(1)
        title, content = get_news(symbol)
        await bot.send_message(chat_id=message.chat.id, text=f"{title}\n\n{content}", parse_mode="HTML")
    except Exception as e:
        logging.warn("Could not get news:" + str(e))
        await bot.send_message(chat_id=message.chat.id, text="<pre>Failed to get news for this coin</pre>", parse_mode="HTML")


async def on_startup(dp):
    logging.warning('Starting bot connection.')
    logging.error("IS REDIS UP: " + str(r.info))
    await bot.set_webhook(WEBHOOK_URL,drop_pending_updates=True)
    asyncio.get_event_loop().create_task(robot_loop())
    asyncio.get_event_loop().create_task(trading_loop())
    # twits.prepare_stream()
    # twits.start_stream()
    # get_stream(twits)

async def on_shutdown(dp):
    twits.close()
    logging.warning('Bye! Shutting down webhook connection')


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        start_webhook(
            dispatcher=dp,
            webhook_path=WEBHOOK_PATH,
            skip_updates=True,
            on_startup=on_startup,
            host=WEBAPP_HOST,
            port=WEBAPP_PORT,
        )
    except Exception as e:
        logging.error("Error:" + str(e))
