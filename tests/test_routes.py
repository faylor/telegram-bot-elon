"""Which handler answers each command, worked out from the source (no Telegram needed).

aiogram 2 tries handlers in registration order and RegexpCommandsFilter searches
the whole message text, so one loose pattern can steal other commands. This
mirrors bot.py's import order and checks the commands people actually use.
"""
import ast
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..", "bot")
# registration order: modules imported at the top of bot.py, then bot.py's own handlers
ORDER = ["trading", "quicktrade", "usage", "shoppinglist", "watchalts", "watchlist", "wallet",
         "virtualwallet", "bets", "user", "chart", "bn_wallet", "doombot", "robot", "bot"]


def _handlers():
    out = []
    for mod in ORDER:
        src = open(os.path.join(ROOT, mod + ".py")).read()
        for node in ast.parse(src).body:
            if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            for dec in node.decorator_list:
                d = ast.get_source_segment(src, dec)
                if "message_handler" not in d:
                    continue
                h = {"name": f"{mod}.{node.name}", "bare": "_bare" in d,
                     "state": "state=" in d and "state='*'" not in d}
                rx = re.search(r"regexp_commands=\[(.*)\]\)", d)
                cmds = re.search(r"commands=\[([^\]]*)\]", d)
                if rx:
                    h["rx"] = [eval(x) for x in re.findall(r"r?'[^']*'|r?\"[^\"]*\"", rx.group(1))]
                elif cmds:
                    h["cmds"] = [eval(x).lower() for x in re.findall(r"'[^']*'|\"[^\"]*\"", cmds.group(1))]
                elif "commands=list(USAGE)" in d:
                    ns = {}
                    exec(re.search(r"USAGE = \{.*?\n\}", src, re.S).group(0), ns)
                    h["cmds"] = list(ns["USAGE"])
                else:
                    continue
                out.append(h)
    return out


HANDLERS = _handlers()


def route(text):
    first = text.split()[0][1:].split("@")[0].lower()
    args = text[len(text.split()[0]):].strip()
    for h in HANDLERS:
        if h["state"]:
            continue
        if "cmds" in h:
            if first in h["cmds"] and not (h["bare"] and args):
                return h["name"]
        elif any(re.compile(p, re.IGNORECASE | re.MULTILINE).search(text) for p in h["rx"]):
            return h["name"]
    return None


class Routes(unittest.TestCase):
    CASES = {
        "/grab": "quicktrade.grab_buttons_start", "/grab sol": "virtualwallet.grab_point",
        "/dump": "quicktrade.dump_buttons_start", "/dump sol": "virtualwallet.set_dump_point",
        "/bag": "virtualwallet.send_user_balance", "/gobag": "virtualwallet.send_user_balance_from_other_chat",
        "/clearbags": "virtualwallet.reset_bags", "/ladder": "virtualwallet.totals_user_scores2",
        "/hodl": "wallet.send_balance", "/hodlbuy btc": "wallet.set_buy_point", "/buy eth btc": "wallet.set_buy_point",
        "/hodlbuyat eth 3000 0.1": "wallet.set_buy_point_prices", "/hodlsell btc": "wallet.set_sell_point",
        "/sell btc": "wallet.set_sell_point", "/hodldeletecoins doge": "wallet.delete_coin",
        "/bet btc $90k eth $3k": "bets.set_weekly", "/ai hello": "bets.call_complete",
        "/news": "usage.usage", "/ai": "usage.usage", "/summary": "usage.usage",
        "/put xrp -3% 1000": "trading.buy_put", "/put btc -5% 3d $200": "trading.buy_put",
        "/limitbuy btc 60000 $200": "trading.limit_buy", "/trade": "trading.trade_menu",
        "/chart ai": "chart.chart", "/chart sol 4h": "chart.chart", "/$btc": "watchlist.sorted_prices",
        "/+ m&s sandwich": "shoppinglist.add_to_shop", "/- 2": "shoppinglist.remove_from_shop",
        "/robot": "robot.robot_status", "/doombot": "doombot.doom_status", "/red": "bot.send_red", "/help": "bot.send_help",
    }

    def test_routes(self):
        for text, want in self.CASES.items():
            with self.subTest(text=text):
                self.assertEqual(route(text), want)

    def test_every_command_reaches_its_handler(self):
        for h in HANDLERS:
            if h["state"] or h["bare"] or "cmds" not in h or h["name"] == "usage.usage":
                continue
            for c in h["cmds"]:
                with self.subTest(command=c):
                    self.assertEqual(route(f"/{c} x"), h["name"])


if __name__ == "__main__":
    unittest.main()
