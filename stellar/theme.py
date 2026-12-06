"""Shared look for every Stellar message: semantic colours, status embeds,
a confirmation dialog for destructive actions, and timeout handling."""
from __future__ import annotations

from typing import Awaitable, Callable, Optional

import discord

BRAND = 0x8B5CF6    # Stellar purple: info, menus, help
SUCCESS = 0x57F287
WARNING = 0xFEE75C
ERROR = 0xED4245
NEUTRAL = 0x2B2D31

_ICONS = {SUCCESS: "✅", WARNING: "⚠️", ERROR: "❌", BRAND: "✨", NEUTRAL: "•"}


def notice(text: str, color: int = BRAND, *, title: Optional[str] = None, hint: Optional[str] = None
           ) -> discord.Embed:
    """Short status embed: icon + message, with an optional "how to fix" line."""
    # Text that already opens with its own emoji keeps it instead of the status icon.
    icon = "" if text[:1] and not text[0].isalnum() and ord(text[0]) > 0x2000 else _ICONS.get(color, "")
    body = text if title else f"{icon} {text}".strip()
    if hint:
        body += f"\n-# 💡 {hint}"
    embed = discord.Embed(description=body, color=color)
    if title:
        embed.title = f"{icon} {title}".strip()
    return embed


def error(text: str, hint: Optional[str] = None) -> discord.Embed:
    return notice(text, ERROR, hint=hint)


def warning(text: str, hint: Optional[str] = None) -> discord.Embed:
    return notice(text, WARNING, hint=hint)


def success(text: str) -> discord.Embed:
    return notice(text, SUCCESS)


def disable_all(view) -> None:
    for item in view.walk_children():
        if hasattr(item, "disabled"):
            item.disabled = True  # type: ignore[attr-defined]


class _Expiring:
    """Disables every component when the view expires, so no dead buttons remain.

    Set `message` after sending (or `interaction` for ephemeral replies).
    `owner_id` limits use to the person who opened it."""

    def __init__(self, *, timeout: float = 180, owner_id: Optional[int] = None) -> None:
        super().__init__(timeout=timeout)  # type: ignore[call-arg]
        self.owner_id = owner_id
        self.message: Optional[discord.Message] = None
        self.interaction: Optional[discord.Interaction] = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.owner_id and interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                embed=warning("Menu ini milik orang lain.", "Jalankan perintahnya sendiri untuk membuka menumu."),
                ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        disable_all(self)
        try:
            if self.message:
                await self.message.edit(view=self)
            elif self.interaction:
                await self.interaction.edit_original_response(view=self)
        except discord.HTTPException:
            pass


class TimeoutView(_Expiring, discord.ui.View):
    """Classic view (embed messages) with timeout handling."""


class TimeoutLayout(_Expiring, discord.ui.LayoutView):
    """Components V2 layout with timeout handling."""


def card(text: str, color: int = BRAND) -> discord.ui.LayoutView:
    """A Components V2 message holding one text card (no buttons)."""
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(discord.ui.TextDisplay(text), accent_colour=color))
    return view


class ConfirmView(TimeoutLayout):
    """Question card with red confirm / grey cancel inside it.
    `on_confirm` returns the text shown afterwards."""

    def __init__(self, owner_id: int, question: str, on_confirm: Callable[[], Awaitable[str]],
                 label: str = "Ya, lanjutkan") -> None:
        super().__init__(timeout=30, owner_id=owner_id)
        self.on_confirm = on_confirm
        yes = discord.ui.Button(label=label, emoji="🗑️", style=discord.ButtonStyle.danger)
        no = discord.ui.Button(label="Batal", style=discord.ButtonStyle.secondary)
        yes.callback, no.callback = self.confirm, self.cancel
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(f"### ⚠️ Konfirmasi\n{question}"),
            discord.ui.ActionRow(yes, no),
            discord.ui.TextDisplay("-# 💡 Pilih dalam 30 detik."),
            accent_colour=WARNING))

    async def confirm(self, interaction: discord.Interaction) -> None:
        self.stop()
        # Acknowledge first: the action may take longer than Discord's 3 seconds.
        await interaction.response.defer()
        try:
            result = await self.on_confirm()
        except Exception:
            try:
                await interaction.edit_original_response(
                    view=card("❌ Aksi gagal dijalankan.\n-# 💡 Coba lagi sebentar lagi.", ERROR))
            except discord.HTTPException:
                pass  # keep the original error below
            raise
        await interaction.edit_original_response(view=card(result, SUCCESS))

    async def cancel(self, interaction: discord.Interaction) -> None:
        self.stop()
        await interaction.response.edit_message(view=card("Dibatalkan, tidak ada yang berubah.", NEUTRAL))


async def confirm(ctx_or_interaction, question: str, on_confirm: Callable[[], Awaitable[str]],
                  label: str = "Ya, lanjutkan") -> None:
    """Ask before a destructive action. Works with a command context or an interaction."""
    if isinstance(ctx_or_interaction, discord.Interaction):
        view = ConfirmView(ctx_or_interaction.user.id, question, on_confirm, label)
        view.interaction = ctx_or_interaction
        await ctx_or_interaction.response.send_message(view=view, ephemeral=True)
    else:
        view = ConfirmView(ctx_or_interaction.author.id, question, on_confirm, label)
        view.message = await ctx_or_interaction.send(view=view, ephemeral=True)
