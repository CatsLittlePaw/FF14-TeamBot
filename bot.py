"""FF14 招募機器人：python bot.py"""
import logging

import discord
from discord import app_commands
from discord.ext import commands

import config
import db
import sticky
from ui_apply import (ApplyButton, CloseButton, DisbandButton, KickButton, LeaveButton, MenuButton, PartyEditButton,
                      ReviewButton,
                      ToolButton)
from ui_poll import PollCloseButton, PollStatusButton, VoteButton
from ui_recruit import PanelView, get_forum, panel_embed, start_wizard

log = logging.getLogger("recruit-bot")


class RecruitBot(commands.Bot):
    def __init__(self):
        # 只用斜線指令和按鈕，不需要讀訊息內容，預設 intents 即可
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())

    async def setup_hook(self) -> None:
        db.init()
        self.add_view(PanelView())
        self.add_dynamic_items(ApplyButton, PartyEditButton, CloseButton, LeaveButton, DisbandButton, ReviewButton,
                               KickButton, MenuButton, ToolButton,
                               VoteButton, PollStatusButton, PollCloseButton)
        if config.GUILD_ID:
            guild = discord.Object(config.GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

    async def on_message(self, message: discord.Message) -> None:
        # 招募貼文裡有新訊息 → 把快捷按鈕列移到最下面（不需要讀訊息內容）
        if not isinstance(message.channel, discord.Thread):
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return  # 忽略「釘選了訊息」等系統訊息
        if message.author == self.user and message.content.startswith(sticky.STICKY_PREFIX):
            return  # 按鈕列本身，不要觸發重貼（否則會無限循環）
        rec = db.get_recruit_by_thread(message.channel.id)
        if rec is None or rec["status"] == "disbanded" or message.id in (rec["sticky_id"], rec["message_id"]):
            return
        sticky.schedule(self, rec["id"])

    async def on_ready(self) -> None:
        log.info("已登入：%s（%s）", self.user, self.user.id)
        try:
            forum = await get_forum(self)
            log.info("招募論壇：#%s（伺服器：%s）", forum.name, forum.guild.name)
        except RuntimeError as e:
            log.error("招募論壇設定有問題：%s", e)


bot = RecruitBot()


@bot.tree.command(name="招募", description="建立新的招募貼文")
@app_commands.guild_only()
async def recruit(interaction: discord.Interaction):
    await start_wizard(interaction)


@bot.tree.command(name="設置看板", description="在目前頻道／貼文發佈「建立招募」看板（管理員用）")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def setup_panel(interaction: discord.Interaction):
    await interaction.channel.send(embed=panel_embed(), view=PanelView())
    await interaction.response.send_message("✅ 已發佈看板。", ephemeral=True)


if __name__ == "__main__":
    discord.utils.setup_logging()
    bot.run(config.TOKEN, log_handler=None)
