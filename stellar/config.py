"""Settings read from the environment (.env is loaded by main.py)."""
import os

TOKEN = os.getenv("DISCORD_TOKEN")
PREFIX = os.getenv("COMMAND_PREFIX", "st.")
GUILD_ID = os.getenv("DISCORD_GUILD_ID")
ALONE_TIMEOUT = int(os.getenv("ALONE_TIMEOUT", "120"))
