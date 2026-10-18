"""快捷按鈕列：讓招募貼文的按鈕一直跟在討論串最下面。

貼文裡有新訊息時，等幾秒（避免連續訊息一直重貼），刪掉舊的按鈕列、在最底下重新發一則。
按鈕列帶有跟開頭訊息相同的完整招募資訊；開頭訊息也會被釘選（右上角 📌）。
"""
import asyncio
import logging

import discord

import db
from common import get_channel, recruit_embed

log = logging.getLogger(__name__)
DELAY = 8  # 秒；這段時間內的新訊息只會觸發一次重貼

_pending: dict[int, asyncio.Task] = {}


STICKY_PREFIX = "📌 **最新招募資訊**"  # bot.on_message 靠這個開頭辨認按鈕列本身


def sticky_text(rec: dict) -> str:
    return STICKY_PREFIX + "\n-# 有新訊息時會自動移到最下面；原始貼文已釘選（右上角 📌）"


def _view(rec: dict) -> discord.ui.View:
    from ui_apply import post_view  # 避免循環匯入
    return post_view(rec["id"], closed=rec["status"] != "open", disbanded=rec["status"] == "disbanded")


def schedule(client: discord.Client, recruit_id: int) -> None:
    """有新訊息時呼叫；DELAY 秒內再有訊息就重新計時。"""
    task = _pending.get(recruit_id)
    if task and not task.done():
        task.cancel()
    _pending[recruit_id] = asyncio.get_running_loop().create_task(_repost_later(client, recruit_id))


async def _repost_later(client: discord.Client, recruit_id: int) -> None:
    await asyncio.sleep(DELAY)
    rec = db.get_recruit(recruit_id)
    if rec is None:
        return
    try:
        thread = await get_channel(client, rec["thread_id"])
        if rec["sticky_id"]:
            try:
                await thread.get_partial_message(rec["sticky_id"]).delete()
            except discord.NotFound:
                pass
        msg = await thread.send(sticky_text(rec), embed=recruit_embed(rec), view=_view(rec),
                                allowed_mentions=discord.AllowedMentions.none())
        db.set_sticky(rec["id"], msg.id)
    except discord.HTTPException:
        log.exception("重貼招募 #%s 的快捷按鈕列失敗", recruit_id)


async def update(client: discord.Client, rec: dict) -> None:
    """招募內容變動時（隊伍狀態、關閉招募），同步更新按鈕列上的摘要。"""
    if not rec.get("sticky_id"):
        return
    try:
        thread = await get_channel(client, rec["thread_id"])
        await thread.get_partial_message(rec["sticky_id"]).edit(
            content=sticky_text(rec), embed=recruit_embed(rec), view=_view(rec))
    except discord.NotFound:
        db.set_sticky(rec["id"], None)
    except discord.HTTPException:
        log.warning("更新招募 #%s 的快捷按鈕列失敗", rec["id"])
