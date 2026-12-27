"""Command checks shared by the cogs."""
from __future__ import annotations

import re
from typing import Optional

import discord
from discord.ext import commands

from .theme import error


def age_restricted(channel: object) -> bool:
    return isinstance(channel, (discord.TextChannel, discord.Thread)) and channel.is_nsfw()


def age_restricted(channel: object) -> bool:
    return isinstance(channel, (discord.TextChannel, discord.Thread)) and channel.is_nsfw()

async def _reply(ctx: commands.Context, text: str, hint: str | None = None) -> None:
    await ctx.send(embed=error(text, hint), ephemeral=True)


def in_voice():
    """User must be in a voice channel (and in Stellar's, if it is connected)."""
    async def predicate(ctx: commands.Context) -> bool:
        if not ctx.guild or not isinstance(ctx.author, discord.Member):
            await _reply(ctx, "Perintah ini hanya bisa dipakai di server.")
            return False
        if not ctx.author.voice or not ctx.author.voice.channel:
            await _reply(ctx, "Kamu belum berada di voice channel.",
                         "Masuk ke salah satu voice channel, lalu jalankan perintahnya lagi.")
            return False
        voice = ctx.guild.voice_client
        if voice and voice.channel != ctx.author.voice.channel and ctx.bot.get_player(ctx.guild).is_active:
            await _reply(ctx, f"Stellar sedang dipakai di **{voice.channel}**.",
                         "Gabung ke channel itu untuk ikut mengontrol musik.")
            return False
        return True
    return commands.check(predicate)


def playing():
    async def predicate(ctx: commands.Context) -> bool:
        if not ctx.guild or not ctx.bot.get_player(ctx.guild).current:
            await _reply(ctx, "Tidak ada lagu yang sedang diputar.", "Putar lagu dulu dengan `/play <judul>`.")
            return False
        return True
    return commands.check(predicate)


def parse_time(text: str) -> Optional[int]:
    if not re.fullmatch(r"\d+(:\d{1,2}){0,2}", text.strip()):
        return None
    seconds = 0
    for part in text.strip().split(":"):
        seconds = seconds * 60 + int(part)
    return seconds
