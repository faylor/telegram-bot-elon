"""Chart commands. Drawing and data live in chartcore.py.

  /chart btc [4h] [200] [eth]   candles, EMA 20/50, Bollinger band, volume, RSI
  /fibs btc [15m] [100]         same plus Fibonacci retracement levels
  /fibex btc [1h]               retracements + extensions, and the BTC pair for alts
  /line btc                     24h price card
"""
import asyncio
import io
import logging

from aiogram import types
from aiogram.types.input_file import InputFile

from .bot import dp, bot
from . import chartcore


async def send_chart(message, fn, *args, **kwargs):
    """Run a chartcore *_png function off the event loop and reply with the picture."""
    await bot.send_chat_action(message.chat.id, "upload_photo")
    try:
        png, caption = await asyncio.get_event_loop().run_in_executor(
            None, lambda: fn(*args, **kwargs))
    except chartcore.ChartError as e:
        return await message.reply(str(e))
    except Exception as e:
        logging.error("chart failed: %s", e)
        return await message.reply("Couldn't draw that chart right now. Try again in a minute.")
    await bot.send_photo(message.chat.id, InputFile(io.BytesIO(png), filename="chart.png"),
                         caption=caption, reply_to_message_id=message.message_id)


def _args(message, default="btc"):
    args = message.get_args().split()
    return args or [default]


@dp.message_handler(commands=['chart', 'c'])
async def chart(message: types.Message):
    await send_chart(message, chartcore.chart_png, _args(message), default_interval="1h", default_bars=120)


@dp.message_handler(commands=['fibs', 'fib'])
async def fibs(message: types.Message):
    await send_chart(message, chartcore.chart_png, _args(message), fibs=True,
                default_interval="15m", default_bars=96)


@dp.message_handler(commands=['fibex'])
async def fibex(message: types.Message):
    args = _args(message)
    await send_chart(message, chartcore.chart_png, args, fibs=True, extend=True,
                default_interval="1h", default_bars=120)
    coin = args[0].lower()
    if coin != "btc" and not any(a.lower() == "btc" for a in args[1:]):
        await send_chart(message, chartcore.chart_png, args + ["btc"], fibs=True, extend=True,
                    default_interval="1h", default_bars=120)


@dp.message_handler(commands=['line', 'spark'])
async def line(message: types.Message):
    await send_chart(message, chartcore.spark_png, _args(message))
