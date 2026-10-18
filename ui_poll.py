"""出團時間投票：/出團投票 → 表單（標題、時段、門檻）→ 選投票成員 → 發佈投票訊息。

投票訊息上的按鈕使用 DynamicItem（custom_id 內含投票編號），機器人重開後依然有效。
"""
import datetime as dt
import logging

import discord

import db
from common import AutoDeleteView, announce, get_channel, is_manager

log = logging.getLogger(__name__)
WEEKDAYS = "一二三四五六日"
MAX_SLOTS = 25  # 選單上限


def _default_week() -> tuple[str, str]:
    """預設：下週一到週日，每天 22:00-23:30。"""
    today = dt.date.today()
    monday = today + dt.timedelta(days=7 - today.weekday())
    days = [monday + dt.timedelta(days=i) for i in range(7)]
    title = f"副本出團時間投票（{monday.year}/{monday.month}/{monday.day}-{days[-1].month}/{days[-1].day}）"
    slots = "\n".join(f"{d.month}/{d.day}(週{WEEKDAYS[d.weekday()]}) 22:00-23:30" for d in days)
    return title, slots


# ---------------------------------------------------------------- 畫面

def _bar(n: int, total: int) -> str:
    width = total if total <= 10 else 10
    filled = round(n / total * width) if total else 0
    return "🟦" * filled + "⬜" * (width - filled)


def poll_embed(poll: dict, votes: dict[int, list[int]]) -> discord.Embed:
    members = poll["members"]
    total = len(members) if members else max(len(votes), poll["threshold"])
    counts = [sum(i in v for v in votes.values()) for i in range(len(poll["slots"]))]
    closed = poll["status"] != "open"

    lines = []
    for slot, n in zip(poll["slots"], counts):
        mark = "✅" if n >= poll["threshold"] else "▫️"
        lines.append(f"{mark} `{slot}` {_bar(n, total)} **{n}/{total}**")
    desc = (
        ("投票已結束。" if closed else "請選擇你可以出團的時間（可複選）。")
        + f"\n成團門檻：**{poll['threshold']} 人以上**\n\n**時段票數**\n" + "\n".join(lines)
    )
    embed = discord.Embed(
        title=("🔒［已結束］" if closed else "📅 ") + poll["title"],
        description=desc[:4096],
        color=0x95A5A6 if closed else 0x5865F2,
    )

    voted = [uid for uid in votes if not members or uid in members]
    embed.add_field(
        name=f"✅ 已投票（{len(voted)}/{total}）",
        value=" ".join(f"<@{u}>" for u in voted)[:1024] or "（尚無）", inline=False,
    )
    if members:
        missing = [u for u in members if u not in votes]
        embed.add_field(name="❌ 未投票", value=" ".join(f"<@{u}>" for u in missing)[:1024] or "（全員已投票 🎉）",
                        inline=False)
    if closed:
        ok = [s for s, n in zip(poll["slots"], counts) if n >= poll["threshold"]]
        embed.add_field(name="成團時段", value="\n".join(ok) or "沒有時段達到門檻", inline=False)
    embed.set_footer(text=f"投票編號 #{poll['id']}")
    return embed


def poll_view(poll_id: int, closed: bool = False) -> discord.ui.View:
    # 「結束投票」只在團長選單裡，不放在公開的投票訊息上
    view = discord.ui.View(timeout=None)
    for item in (VoteButton(poll_id, "vote"), VoteButton(poll_id, "edit")):
        item.item.disabled = closed
        view.add_item(item)
    view.add_item(PollStatusButton(poll_id))
    return view


async def close_poll(client: discord.Client, poll: dict, leader: discord.abc.User) -> None:
    """結束投票：更新投票訊息，並公告成團時段、@ 投票成員。"""
    db.set_poll_status(poll["id"], "closed")
    poll["status"] = "closed"
    await refresh_poll(client, poll)
    voters = [u for u in (poll["members"] or list(db.get_votes(poll["id"]))) if u != leader.id]
    await announce(
        client, poll["channel_id"],
        f"🔒 「{poll['title']}」投票結束！\n成團時段：{_passed_text(poll)}\n" + " ".join(f"<@{u}>" for u in voters),
        ping=voters,
    )


async def refresh_poll(client: discord.Client, poll: dict) -> None:
    try:
        channel = await get_channel(client, poll["channel_id"])
        await channel.get_partial_message(poll["message_id"]).edit(
            embed=poll_embed(poll, db.get_votes(poll["id"])), view=poll_view(poll["id"], poll["status"] != "open"),
        )
    except discord.HTTPException:
        log.exception("更新投票 #%s 失敗", poll["id"])


def _all_voted(poll: dict) -> bool:
    members = poll["members"]
    return bool(members) and all(u in db.get_votes(poll["id"]) for u in members)


def _passed_text(poll: dict) -> str:
    votes = db.get_votes(poll["id"])
    ok = [f"{s}（{n} 人）" for i, s in enumerate(poll["slots"])
          if (n := sum(i in v for v in votes.values())) >= poll["threshold"]]
    return "、".join(ok) or "沒有時段達到門檻"


# ---------------------------------------------------------------- 建立投票

class PollModal(discord.ui.Modal):
    def __init__(self, channel_id: int):
        super().__init__(title="建立出團時間投票", timeout=900)
        self.channel_id = channel_id  # 投票要發到的頻道／招募貼文
        title, slots = _default_week()
        self.title_in = discord.ui.TextInput(label="投票標題", default=title, max_length=100)
        self.slots_in = discord.ui.TextInput(
            label=f"時段（一行一個，最多 {MAX_SLOTS} 個）", style=discord.TextStyle.paragraph,
            default=slots, max_length=2000,
        )
        self.threshold_in = discord.ui.TextInput(label="成團門檻（幾人以上）", default="7", max_length=2)
        for item in (self.title_in, self.slots_in, self.threshold_in):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        slots = [s.strip()[:90] for s in self.slots_in.value.splitlines() if s.strip()]
        if not slots or len(slots) > MAX_SLOTS:
            return await interaction.response.send_message(f"時段需要 1～{MAX_SLOTS} 行。", ephemeral=True)
        try:
            threshold = int(self.threshold_in.value)
            assert threshold >= 1
        except (ValueError, AssertionError):
            return await interaction.response.send_message("成團門檻請填 1 以上的數字。", ephemeral=True)

        # 在招募貼文裡建立時，預設成員＝團長＋已接受的應徵者
        defaults: list[int] = []
        rec = db.get_recruit_by_thread(self.channel_id)
        if rec:
            defaults = [rec["leader_id"], *db.accepted_user_ids(rec["id"])][:MAX_SLOTS]
        view = PollMemberView(interaction, self.channel_id, self.title_in.value.strip(), slots, threshold, defaults)
        await interaction.response.send_message(view.content(), view=view, ephemeral=True)


class PollMemberView(AutoDeleteView):
    def __init__(self, origin, channel_id: int, title: str, slots: list[str], threshold: int, defaults: list[int]):
        super().__init__(origin, idle=300)
        self.channel_id = channel_id
        self.title, self.slots, self.threshold = title, slots, threshold
        self.members = list(defaults)
        self.select = discord.ui.UserSelect(
            placeholder="選擇需要投票的成員（最多 25 人，可不選）", min_values=0, max_values=MAX_SLOTS,
            default_values=[discord.Object(u) for u in defaults],
        )
        self.select.callback = self.on_pick
        self.add_item(self.select)
        publish = discord.ui.Button(label="發佈投票", emoji="📢", style=discord.ButtonStyle.primary)
        publish.callback = self.on_publish
        self.add_item(publish)

    def content(self) -> str:
        who = "、".join(f"<@{u}>" for u in self.members) if self.members else "（不限，任何人都能投；不顯示未投票名單）"
        return (f"**{self.title}**\n時段 {len(self.slots)} 個｜門檻 {self.threshold} 人\n"
                f"投票成員：{who}\n\n選好成員後按「發佈投票」。")

    async def on_pick(self, interaction: discord.Interaction):
        self.members = [u.id for u in self.select.values if not u.bot]
        self.select.default_values = [discord.Object(u) for u in self.members]
        await interaction.response.edit_message(content=self.content(), view=self,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def on_publish(self, interaction: discord.Interaction):
        pid = db.create_poll(interaction.guild_id, self.channel_id, interaction.user.id,
                             self.title, self.slots, self.threshold, self.members)
        poll = db.get_poll(pid)
        try:
            channel = await get_channel(interaction.client, self.channel_id)
            # @ 投票成員，讓他們收到通知
            ping = " ".join(f"<@{u}>" for u in self.members)
            msg = await channel.send(
                content=f"📢 **{self.title}** 開始！" + (f"\n{ping} 請投票選擇可以出團的時間。" if ping else ""),
                embed=poll_embed(poll, {}), view=poll_view(pid),
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except discord.HTTPException as e:
            db.delete_poll(pid)
            return await interaction.response.edit_message(content=f"❌ 發佈失敗：{e}", view=self)
        db.set_poll_message(pid, msg.id)
        self.stop()
        await interaction.response.edit_message(content=f"✅ 投票已發佈：{msg.jump_url}", view=None)
        self.touch()


# ---------------------------------------------------------------- 投票按鈕

class VoteButton(discord.ui.DynamicItem[discord.ui.Button], template=r"pl:(?P<act>vote|edit):(?P<pid>\d+)"):
    def __init__(self, poll_id: int, act: str):
        vote = act == "vote"
        super().__init__(discord.ui.Button(
            label="我要投票" if vote else "修改我的投票", emoji="🗳️" if vote else "📝",
            style=discord.ButtonStyle.primary if vote else discord.ButtonStyle.secondary,
            custom_id=f"pl:{act}:{poll_id}",
        ))
        self.poll_id, self.act = poll_id, act

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["pid"]), match["act"])

    async def callback(self, interaction: discord.Interaction):
        poll = db.get_poll(self.poll_id)
        if poll is None or poll["status"] != "open":
            return await interaction.response.send_message("這個投票已經結束。", ephemeral=True)
        if poll["members"] and interaction.user.id not in poll["members"]:
            return await interaction.response.send_message("你不在這次投票的成員名單中。", ephemeral=True)
        current = db.get_votes(poll["id"]).get(interaction.user.id)
        if self.act == "edit" and current is None:
            note = "你還沒投票，直接在下面選擇即可。"
        elif self.act == "vote" and current is not None:
            note = "你已經投過票了，下面是你目前的選擇，可以直接修改。"
        else:
            note = "請選擇你可以出團的時段（可複選），選完就會自動記錄。"
        view = VoteView(interaction, poll, current or [])
        await interaction.response.send_message(note, view=view, ephemeral=True)


class VoteView(AutoDeleteView):
    def __init__(self, origin, poll: dict, current: list[int]):
        super().__init__(origin)
        self.poll = poll
        self.select = discord.ui.Select(
            placeholder="選擇可以出團的時段（可複選，全部取消＝都不行）", min_values=0, max_values=len(poll["slots"]),
            options=[discord.SelectOption(label=s, value=str(i), default=i in current)
                     for i, s in enumerate(poll["slots"])],
        )
        self.select.callback = self.on_pick
        self.add_item(self.select)

    async def on_pick(self, interaction: discord.Interaction):
        poll = db.get_poll(self.poll["id"])
        if poll["status"] != "open":
            return await interaction.response.edit_message(content="這個投票已經結束。", view=None)
        chosen = sorted(int(v) for v in self.select.values)
        was_complete = _all_voted(poll)
        db.set_vote(poll["id"], interaction.user.id, chosen)
        for opt in self.select.options:
            opt.default = int(opt.value) in chosen
        picked = "、".join(poll["slots"][i] for i in chosen) or "（都不行）"
        await interaction.response.edit_message(content=f"✅ 已記錄：{picked}\n可繼續修改。", view=self)
        await refresh_poll(interaction.client, poll)
        if not was_complete and _all_voted(poll):
            await announce(
                interaction.client, poll["channel_id"],
                f"🎉 <@{poll['creator_id']}> 「{poll['title']}」全員都投票了！\n"
                f"達到門檻的時段：{_passed_text(poll)}\n確認後可以在招募貼文按「🧭 我的選單」→「🔒 結束出團投票」。",
                ping=[poll["creator_id"]],
            )


class PollStatusButton(discord.ui.DynamicItem[discord.ui.Button], template=r"pl:view:(?P<pid>\d+)"):
    def __init__(self, poll_id: int):
        super().__init__(discord.ui.Button(
            label="查看票況", emoji="📊", style=discord.ButtonStyle.secondary, custom_id=f"pl:view:{poll_id}",
        ))
        self.poll_id = poll_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["pid"]))

    async def callback(self, interaction: discord.Interaction):
        poll = db.get_poll(self.poll_id)
        if poll is None:
            return await interaction.response.send_message("找不到這個投票。", ephemeral=True)
        votes = db.get_votes(poll["id"])
        embed = discord.Embed(title=f"📊 票況明細｜{poll['title']}", color=0x5865F2)
        for i, slot in enumerate(poll["slots"]):
            who = [u for u, v in votes.items() if i in v]
            mark = "✅" if len(who) >= poll["threshold"] else "▫️"
            embed.add_field(name=f"{mark} {slot}（{len(who)} 人）",
                            value=" ".join(f"<@{u}>" for u in who)[:1024] or "—", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class PollCloseButton(discord.ui.DynamicItem[discord.ui.Button], template=r"pl:close:(?P<pid>\d+)"):
    def __init__(self, poll_id: int):
        super().__init__(discord.ui.Button(
            label="結束投票", emoji="🔒", style=discord.ButtonStyle.danger, custom_id=f"pl:close:{poll_id}",
        ))
        self.poll_id = poll_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["pid"]))

    async def callback(self, interaction: discord.Interaction):
        poll = db.get_poll(self.poll_id)
        # 舊的投票訊息上還留著這顆按鈕；新的投票改由團長選單結束
        if poll is None or not is_manager(interaction.user, {"leader_id": poll["creator_id"]}):
            return await interaction.response.send_message("只有發起人可以結束投票。", ephemeral=True)
        if poll["status"] != "open":
            return await interaction.response.send_message("這個投票已經結束了。", ephemeral=True)
        await interaction.response.defer()
        await close_poll(interaction.client, poll, interaction.user)
