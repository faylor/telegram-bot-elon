"""Redis key formats and game constants.

Kept free of environment variables and Telegram imports so the game logic
(bot/gamecore.py) and its tests can import it without a bot token.
bot/settings.py re-exports these names, so existing imports keep working.
"""

SCORE_KEY = "{chat_id}_bagscore_{user_id}"
STAR_KEY = "{chat_id}_star_{user_id}"
SCORE_LOG_KEY = "{chat_id}_baglog_{user_id}"
TRADE_LOCK_KEY = "{chat_id}_baglock_{user_id}"
PARKING_KEY = "Free-Parking-{chat_id}"

PRICES_IN = "USDT"
MAX_TRADES = 12500
FEE = 0.0022
STARTING_BALANCE = 1000


def position_key(chat_id, coin, user_id):
    """A user's holding of one coin: JSON {"usdt": buy price, "coins": amount}."""
    return f"At_{chat_id}_{coin}_{user_id}"


def position_pattern(chat_id, user_id):
    """scan_iter pattern matching every coin a user holds in a chat."""
    return f"At_{chat_id}_*_{user_id}"


def coin_from_position_key(key, chat_id, user_id):
    """Inverse of position_key: the coin part of 'At_<chat>_<coin>_<user>'."""
    prefix, suffix = f"At_{chat_id}_", f"_{user_id}"
    if key.startswith(prefix) and key.endswith(suffix):
        return key[len(prefix):len(key) - len(suffix)]
    return None
