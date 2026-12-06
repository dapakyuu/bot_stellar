"""Entry point: python main.py"""
import logging

from dotenv import load_dotenv

load_dotenv()  # before importing stellar: modules read settings at import

from stellar.bot import Stellar  # noqa: E402
from stellar.config import TOKEN  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

if __name__ == "__main__":
    if not TOKEN or TOKEN in ("replace_me", "token_bot_anda_di_sini"):
        raise RuntimeError("DISCORD_TOKEN belum diatur. Salin .env.example menjadi .env lalu isi token.")
    Stellar().run(TOKEN, log_handler=None)
