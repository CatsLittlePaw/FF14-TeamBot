"""共用：位置定義、選項標籤、招募貼文 embed、自動刪除的私人面板。"""
import asyncio
import logging

import discord

import config
from catalog import CATALOG

log = logging.getLogger(__name__)

SCHEDULE = {"confirmed": "場次已確定", "tbd": "場次未定（可討論）"}
FREQUENCY = {"once": "單次活動", "static": "固定團"}
PARTY_TYPE = {"normal": "一般團", "prog": "開荒團", "clear": "通關團", "farm": "農團", "teach": "教學團"}
APP_STATUS = {"pending": "⏳ 待審核", "accepted": "✅ 已接受", "rejected": "❌ 未錄取", "left": "🚪 已退出",
              "disbanded": "💥 團隊已解散", "kicked": "👢 已被移出"}

ANY = "ANY"  # 不限位置

ROLE8 = [
    ("MT", "MT 主坦"), ("ST", "ST 副坦"), ("H1", "H1 純治療"), ("H2", "H2 盾治療"),
    ("D1", "D1 近戰"), ("D2", "D2 近戰"), ("D3", "D3 遠程物理"), ("D4", "D4 法系"),
]
ROLE4 = [("T", "坦克"), ("H", "治療"), ("D1", "輸出 1"), ("D2", "輸出 2")]


def positions_for(size: int) -> list[tuple[str, str]]:
    if size <= 4:
        return ROLE4
    if size <= 8:
        return ROLE8
    # 24 人團：A/B/C 三隊各 8 個位置（24 個選項，剛好塞得進一個選單）
    return [(f"{p}-{k}", f"{p}隊 {label}") for p in "ABC" for k, label in ROLE8]


def position_label(size: int, key: str) -> str:
    if key == ANY:
        return "不限位置"
    return dict(positions_for(size)).get(key, key)


def slot_suffix(info: dict | None) -> str:
    """位置後面的「｜職業｜名稱」；資料存在 data["slots"][位置] = {job, name, user_id}。"""
    if not info:
        return ""
    return "".join(f"｜{info[k]}" for k in ("job", "name") if info.get(k))


def recruit_embed(rec: dict) -> discord.Embed:
    d = rec["data"]
    filled = set(rec["filled"])
    slots = positions_for(d["size"])
    missing = sum(k not in filled for k, _ in slots)
    closed = rec["status"] != "open"
    disbanded = rec["status"] == "disbanded"

    embed = discord.Embed(
        title=("💥［已解散］" if disbanded else "🔒［已關閉］" if closed else "") + d["title"],
        description=d.get("note") or None,
        color=0x95A5A6 if closed else 0x57F287,
    )
    embed.add_field(name="副本", value=d["duty_name"], inline=False)
    embed.add_field(name="版本", value=CATALOG.version_label(d["version"]))
    embed.add_field(name="分類", value=f'{CATALOG.category_label(d["category"])} / {CATALOG.sub_label(d["category"], d["sub"])}')
    embed.add_field(name="團長", value=f"<@{rec['leader_id']}>")
    embed.add_field(name="時間", value=d["time"], inline=False)
    embed.add_field(
        name="設定",
        value=" / ".join([SCHEDULE[d["schedule"]], FREQUENCY[d["frequency"]], PARTY_TYPE[d["party_type"]]]),
        inline=False,
    )
    if d.get("voice"):
        embed.add_field(name="語音 / 備註", value=d["voice"], inline=False)
    guides = d.get("guides") or []
    if guides:
        links = "\n".join(f"・[{g['title']}]({g['url']})" for g in guides)
        if d.get("guide_note"):
            links += "\n-# 打法說明請按「📖 攻略」查看"
        embed.add_field(name="📖 攻略", value=links[:1024], inline=False)
    info = d.get("slots") or {}
    lines = [f"{'✅' if k in filled else '⬜'} {label}" + (slot_suffix(info.get(k)) if k in filled else "")
             for k, label in slots]
    embed.add_field(name=f"隊伍狀態（缺 {missing} / {len(slots)}）", value="\n".join(lines), inline=False)
    embed.set_footer(text=f"招募編號 #{rec['id']}・" + ("團隊已解散" if disbanded else "招募已結束" if closed else "按「應徵」申請加入"))
    return embed


def is_manager(user: discord.abc.User, rec: dict) -> bool:
    """團長本人，或有「管理討論串」權限的管理員。"""
    if user.id == rec["leader_id"]:
        return True
    return isinstance(user, discord.Member) and user.guild_permissions.manage_threads


class AutoDeleteView(discord.ui.View):
    """只有自己看得到的面板：最後一次操作後 N 秒自動刪除。

    不用 discord.py 內建的 timeout，因為使用者開著表單 (Modal) 填寫時不算操作，
    內建 timeout 會在填寫途中把訊息刪掉，導致送出失敗。這裡改成自己控制計時器。
    """

    def __init__(self, origin: discord.Interaction, idle: int | None = None):
        super().__init__(timeout=None)
        self.origin = origin  # 建立這則私人訊息的 interaction，用它來刪除
        self.idle = idle or config.PANEL_IDLE_SECONDS
        self._task: asyncio.Task | None = None
        self.touch()

    def touch(self, seconds: int | None = None) -> None:
        if self._task:
            self._task.cancel()
        self._task = asyncio.get_running_loop().create_task(self._expire(seconds or self.idle))

    async def on_expire(self) -> None:
        """面板因閒置自動關閉前呼叫；子類別可覆寫（例如補發通知）。"""

    async def _expire(self, seconds: int) -> None:
        await asyncio.sleep(seconds)
        if not self.is_finished():
            try:
                await self.on_expire()
            except Exception:  # noqa: BLE001 — 通知失敗不影響刪除面板
                log.exception("面板關閉前的處理失敗")
        self.stop()
        try:
            await self.origin.delete_original_response()
        except discord.HTTPException:
            pass  # 已被刪除，或 token 超過 15 分鐘失效

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        self.touch()
        return True

    async def open_modal(self, interaction: discord.Interaction, modal: discord.ui.Modal) -> None:
        self.touch(900)  # 填表期間給 15 分鐘
        await interaction.response.send_modal(modal)


async def get_channel(client: discord.Client, channel_id: int):
    return client.get_channel(channel_id) or await client.fetch_channel(channel_id)


async def member_name(client: discord.Client, guild_id: int | None, user_id: int) -> str:
    """成員在伺服器裡的顯示名稱（找不到時用帳號名稱）。"""
    guild = client.get_guild(guild_id) if guild_id else None
    if guild:
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                member = None
        if member:
            return member.display_name
    try:
        user = client.get_user(user_id) or await client.fetch_user(user_id)
        return user.display_name
    except discord.HTTPException:
        return f"成員 {user_id}"


async def announce(client: discord.Client, channel_id: int, content: str, ping: list[int] = (), **kwargs) -> None:
    """在頻道／招募貼文發公告，只 @ 指定的人（他們會收到通知）。"""
    try:
        channel = await get_channel(client, channel_id)
        await channel.send(content, allowed_mentions=discord.AllowedMentions(users=[discord.Object(u) for u in ping],
                                                                             roles=False, everyone=False), **kwargs)
    except discord.HTTPException:
        log.warning("無法在頻道 %s 發送通知", channel_id)


async def dm(client: discord.Client, user_id: int, content: str, **kwargs) -> bool:
    """私訊；對方關閉私訊時回傳 False。"""
    try:
        user = client.get_user(user_id) or await client.fetch_user(user_id)
        await user.send(content, **kwargs)
        return True
    except discord.HTTPException:
        return False
