"""招募貼文上的按鈕（應徵／更新隊伍狀態／關閉招募＋出團投票／缺裝／掉落工具）與團長審核流程。

貼文上的按鈕使用 DynamicItem：custom_id 內含招募編號，機器人重開後按鈕依然有效。
"""
import logging
import re

import discord

import db
import sticky
from common import (ANY, APP_STATUS, AutoDeleteView, announce, dm, get_channel, is_manager, member_name,
                    position_label, positions_for, recruit_embed, slot_suffix)
from ui_loot import GearRegisterView, LootView, TablePublishView, publish_table, table_embed
from ui_guide import GuideModal, GuideView, guide_embed
from ui_poll import PollModal, close_poll, refresh_poll

log = logging.getLogger(__name__)
URL_RE = re.compile(r"^https://\S+$")


# ---------------------------------------------------------------- 貼文 view

def post_view(recruit_id: int, closed: bool = False, disbanded: bool = False) -> discord.ui.View:
    """公開貼文只放所有人都能用的按鈕。

    團長專屬、成員專屬的功能都在「🧭 我的選單」裡，依按的人身分顯示（只有自己看得到），
    所以成員看不到團長的按鈕，團長也看不到成員的按鈕。
    closed：停止招募（應徵停用）；disbanded：團隊已解散（全部停用）。
    """
    view = discord.ui.View(timeout=None)
    apply = ApplyButton(recruit_id)
    apply.item.disabled = closed or disbanded
    view.add_item(apply)
    for item in (MenuButton(recruit_id), ToolButton(recruit_id, "guide"), ToolButton(recruit_id, "table")):
        item.item.disabled = disbanded
        view.add_item(item)
    return view


async def refresh_post(client: discord.Client, rec: dict) -> None:
    """依資料庫最新狀態重畫招募貼文。"""
    try:
        thread = await get_channel(client, rec["thread_id"])
        if thread.archived and not thread.locked:
            await thread.edit(archived=False)
        await thread.get_partial_message(rec["message_id"]).edit(
            embed=recruit_embed(rec), view=post_view(rec["id"], closed=rec["status"] != "open", disbanded=rec["status"] == "disbanded"),
        )
    except discord.HTTPException:
        log.exception("更新招募貼文 #%s 失敗", rec["id"])
    await sticky.update(client, rec)


# ---------------------------------------------------------------- 應徵

class ApplyButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:apply:(?P<rid>\d+)"):
    def __init__(self, recruit_id: int):
        super().__init__(discord.ui.Button(
            label="應徵", emoji="🙋", style=discord.ButtonStyle.success, custom_id=f"rc:apply:{recruit_id}",
        ))
        self.recruit_id = recruit_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]))

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None:
            return await interaction.response.send_message("找不到這個招募。", ephemeral=True)
        # 只有這團的團長本人和已錄取成員改開自己的選單；其他人（包括伺服器管理員）一律正常應徵
        if interaction.user.id == rec["leader_id"] or _is_member(rec, interaction.user.id):
            return await open_menu(interaction, rec)
        if rec["status"] != "open":
            return await interaction.response.send_message("這個招募已經關閉。", ephemeral=True)
        open_slots = [(k, label) for k, label in positions_for(rec["data"]["size"]) if k not in rec["filled"]]
        if not open_slots:
            return await interaction.response.send_message("隊伍已滿，目前沒有缺的位置。", ephemeral=True)
        view = ApplyView(interaction, rec, open_slots)
        await interaction.response.send_message("請複選本次能擔任的位置，再填寫審核資料。", view=view, ephemeral=True)


class ApplyView(AutoDeleteView):
    def __init__(self, origin, rec: dict, open_slots: list[tuple[str, str]]):
        super().__init__(origin)
        self.rec = rec
        self.positions: list[str] = []
        self.draft: dict = {}  # 上次填寫內容（連結格式錯誤時保留，免得重打）
        options = [discord.SelectOption(label="不限位置", value=ANY, emoji="🔄")]
        options += [discord.SelectOption(label=label, value=k) for k, label in open_slots]
        options = options[:25]
        self.select = discord.ui.Select(
            placeholder="選擇可擔任的位置（可複選）", options=options, min_values=1, max_values=len(options),
        )
        self.select.callback = self.on_pick
        self.add_item(self.select)

        retry = discord.ui.Button(label="填寫審核資料", emoji="📝", style=discord.ButtonStyle.secondary)
        retry.callback = self.on_retry
        self.add_item(retry)

    def _modal(self, user_id: int) -> "ApplyModal":
        existing = db.get_user_application(self.rec["id"], user_id) or {}
        return ApplyModal(self, {**existing, **self.draft})

    async def on_pick(self, interaction: discord.Interaction):
        values = self.select.values
        self.positions = [ANY] if ANY in values else list(values)
        await self.open_modal(interaction, self._modal(interaction.user.id))

    async def on_retry(self, interaction: discord.Interaction):
        if not self.positions:
            return await interaction.response.send_message("請先在選單選擇位置。", ephemeral=True)
        await self.open_modal(interaction, self._modal(interaction.user.id))


class ApplyModal(discord.ui.Modal):
    def __init__(self, view: ApplyView, prefill: dict):
        high_end = view.rec["data"]["category"] == "high_end"
        super().__init__(title="高難團應徵資料" if high_end else "應徵資料", timeout=900)
        self.view_ref = view
        self.jobs = discord.ui.TextInput(
            label="本次可使用職業", placeholder="例如：戰士、暗黑騎士（可填多個）",
            max_length=100, default=prefill.get("jobs"),
        )
        self.experience = discord.ui.TextInput(
            label="相關經驗 / 目前進度", style=discord.TextStyle.paragraph, required=False,
            placeholder="簡短說明即可；會交由團長自行判斷", max_length=500, default=prefill.get("experience"),
        )
        self.logs_url = discord.ui.TextInput(
            label="戰鬥紀錄 / 查詢連結", required=False, max_length=200,
            placeholder="FFLogs 或其他紀錄查詢網站的 HTTPS 連結", default=prefill.get("logs_url"),
        )
        for item in (self.jobs, self.experience, self.logs_url):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        view = self.view_ref
        jobs, exp, url = self.jobs.value.strip(), self.experience.value.strip(), self.logs_url.value.strip()
        view.draft = {"jobs": jobs, "experience": exp, "logs_url": url}
        view.touch()

        if url and not URL_RE.match(url):
            return await interaction.response.send_message(
                "⚠️ 紀錄連結需以 `https://` 開頭。請按「📝 填寫審核資料」修改後再送出（剛才填的內容已保留）。",
                ephemeral=True,
            )
        rec = db.get_recruit(view.rec["id"])
        if rec is None or rec["status"] != "open":
            return await interaction.response.edit_message(content="這個招募已經關閉。", view=None)

        app_id, created = db.upsert_application(rec["id"], interaction.user.id, view.positions, jobs, exp, url)
        size = rec["data"]["size"]
        pos_text = "、".join(position_label(size, p) for p in view.positions)
        await interaction.response.edit_message(
            content=f"✅ 應徵已送給團長。\n應徵編號：`{app_id}` ｜ 位置：{pos_text}\n"
                    "再次應徵同一團會更新原資料，不會重複建立。",
            view=None,
        )
        view.stop()
        view.touch()
        await notify_leader(interaction.client, rec, db.get_application(app_id), created)


# ---------------------------------------------------------------- 團長審核

def application_embed(rec: dict, app: dict, created: bool = True) -> discord.Embed:
    size = rec["data"]["size"]
    jump = f"https://discord.com/channels/{rec['guild_id']}/{rec['thread_id']}"
    embed = discord.Embed(
        title=f"{'📨 新應徵' if created else '🔄 應徵資料更新'}　#{app['id']}",
        description=f"招募：[{rec['data']['title']}]({jump})",
        color=0x5865F2,
    )
    embed.add_field(name="應徵者", value=f"<@{app['user_id']}>")
    embed.add_field(name="位置", value="、".join(position_label(size, p) for p in app["positions"]))
    embed.add_field(name="職業", value=app["jobs"], inline=False)
    embed.add_field(name="經驗 / 進度", value=app["experience"] or "（未填）", inline=False)
    embed.add_field(name="紀錄連結", value=app["logs_url"] or "（未填）", inline=False)
    embed.add_field(name="狀態", value=APP_STATUS[app["status"]], inline=False)
    return embed


def review_view(app_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ReviewButton(app_id, "ok"))
    view.add_item(ReviewButton(app_id, "no"))
    return view


async def notify_leader(client: discord.Client, rec: dict, app: dict, created: bool) -> None:
    embed, view = application_embed(rec, app, created), review_view(app["id"])
    try:
        leader = client.get_user(rec["leader_id"]) or await client.fetch_user(rec["leader_id"])
        await leader.send(embed=embed, view=view)
        return
    except discord.HTTPException:
        pass  # 團長關閉了私訊 → 改發到招募討論串裡
    try:
        thread = await get_channel(client, rec["thread_id"])
        await thread.send(
            f"<@{rec['leader_id']}> 收到新的應徵，但機器人無法私訊你（可到伺服器隱私設定開啟「私人訊息」）。",
            embed=embed, view=view,
        )
    except discord.HTTPException:
        log.exception("無法通知團長（招募 #%s，應徵 #%s）", rec["id"], app["id"])


class ReviewButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:review:(?P<aid>\d+):(?P<act>ok|no)"):
    def __init__(self, app_id: int, act: str):
        ok = act == "ok"
        super().__init__(discord.ui.Button(
            label="接受" if ok else "婉拒", emoji="✅" if ok else "❌",
            style=discord.ButtonStyle.success if ok else discord.ButtonStyle.secondary,
            custom_id=f"rc:review:{app_id}:{act}",
        ))
        self.app_id, self.act = app_id, act

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["aid"]), match["act"])

    async def callback(self, interaction: discord.Interaction):
        app = db.get_application(self.app_id)
        rec = db.get_recruit(app["recruit_id"]) if app else None
        if rec is None:
            return await interaction.response.send_message("找不到這筆應徵。", ephemeral=True)
        if interaction.user.id != rec["leader_id"]:
            return await interaction.response.send_message("只有團長可以審核。", ephemeral=True)
        if app["status"] != "pending":
            return await interaction.response.send_message(f"這筆應徵已處理過（{APP_STATUS[app['status']]}）。", ephemeral=True)

        app["status"] = "accepted" if self.act == "ok" else "rejected"
        db.set_application_status(app["id"], app["status"])

        note, filled_changed = None, False
        if app["status"] == "accepted":
            size = rec["data"]["size"]
            if len(app["positions"]) == 1 and app["positions"][0] != ANY and app["positions"][0] not in rec["filled"]:
                pos = app["positions"][0]
                rec["filled"].append(pos)
                db.update_filled(rec["id"], rec["filled"])
                # 位置後面自動填上應徵時的職業和應徵者名稱
                name = await member_name(interaction.client, rec["guild_id"], app["user_id"])
                rec["data"].setdefault("slots", {})[pos] = {"job": app["jobs"], "name": name, "user_id": app["user_id"]}
                db.update_recruit_data(rec["id"], rec["data"])
                filled_changed = True
                note = f"已自動把「{position_label(size, pos)}」標記為有人，並填上 {app['jobs']}｜{name}。"
            else:
                note = "應徵者選了多個／不限位置，請在招募貼文按「🧭 我的選單」→「✏️ 更新隊伍狀態」標記實際位置。"

        await interaction.response.edit_message(embed=application_embed(rec, app), view=None)
        if note:
            await interaction.followup.send(note, ephemeral=True)
        if filled_changed:
            await refresh_post(interaction.client, rec)

        # 通知應徵者
        if app["status"] == "accepted":
            leave_view = discord.ui.View(timeout=None)
            leave_view.add_item(LeaveButton(rec["id"]))
            await dm(interaction.client, app["user_id"],
                     f"你對招募「{rec['data']['title']}」的應徵（編號 `{app['id']}`）已被團長接受 ✅\n"
                     "之後如果不能參加，可以按下方「🚪 退出團隊」，會通知團長。", view=leave_view)
        else:
            await dm(interaction.client, app["user_id"],
                     f"你對招募「{rec['data']['title']}」的應徵（編號 `{app['id']}`）這次未被錄取，感謝你的應徵 🙏")
        # 接受時在招募貼文公告，@ 新成員讓他知道之後在哪裡集合
        if app["status"] == "accepted":
            size = rec["data"]["size"]
            pos = "、".join(position_label(size, p) for p in app["positions"])
            await announce(
                interaction.client, rec["thread_id"],
                f"🎉 歡迎 <@{app['user_id']}> 加入隊伍！（{pos}｜{app['jobs']}）\n"
                "之後在這篇貼文按「🧭 我的選單」可以查看成員功能；攻略和缺裝總表也都在貼文上。",
                ping=[app["user_id"]],
            )


# ---------------------------------------------------------------- 團長管理

class PartyEditButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:party:(?P<rid>\d+)"):
    def __init__(self, recruit_id: int):
        super().__init__(discord.ui.Button(
            label="更新隊伍狀態", emoji="✏️", style=discord.ButtonStyle.secondary, custom_id=f"rc:party:{recruit_id}",
        ))
        self.recruit_id = recruit_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]))

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None or not is_manager(interaction.user, rec):
            return await interaction.response.send_message("只有團長可以更新隊伍狀態。", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)  # 查成員名稱可能需要一點時間
        apps = [a for a in db.list_applications(rec["id"], status="accepted") if a["user_id"] != rec["leader_id"]]
        members = [(a["user_id"], await member_name(interaction.client, rec["guild_id"], a["user_id"]), a["jobs"])
                   for a in apps]
        view = PartyEditView(interaction, rec, members)
        await interaction.edit_original_response(content=view.content(), view=view)


class PartyEditView(AutoDeleteView):
    """團長更新隊伍狀態：勾選有人的位置，並編輯每個位置的職業／名稱。"""

    def __init__(self, origin, rec: dict, members: list[tuple[int, str, str]]):
        super().__init__(origin, idle=180)
        self.rec = rec
        self.members = members[:25]  # (user_id, 名稱, 應徵時填的職業)
        self.editing: str | None = None  # 正在編輯職業／名稱的位置
        self.render()

    # ---------- 畫面

    def _slots(self) -> dict:
        return self.rec["data"].setdefault("slots", {})

    def content(self) -> str:
        size, filled, info = self.rec["data"]["size"], self.rec["filled"], self._slots()
        lines = [f"{'✅' if k in filled else '⬜'} {label}" + (slot_suffix(info.get(k)) if k in filled else "")
                 for k, label in positions_for(size)]
        text = ("✏️ **更新隊伍狀態**（只有你看得到）\n"
                "① 第一個選單勾選**已經有人**的位置（取消勾選＝改回招募中）\n"
                "② 第二個選單選一個位置，再從已錄取成員帶入，或手動輸入職業／名稱\n\n" + "\n".join(lines))
        if self.editing:
            text += f"\n\n正在編輯：**{position_label(size, self.editing)}**"
        return text

    def render(self) -> None:
        self.clear_items()
        size, filled, info = self.rec["data"]["size"], self.rec["filled"], self._slots()
        slots = positions_for(size)

        filled_sel = discord.ui.Select(
            placeholder="① 已經有人的位置（可複選，可全部取消）", min_values=0, max_values=len(slots), row=0,
            options=[discord.SelectOption(label=label, value=k, default=k in filled) for k, label in slots],
        )
        filled_sel.callback = lambda i: self.on_filled(i, filled_sel.values)
        self.add_item(filled_sel)

        filled_slots = [(k, label) for k, label in slots if k in filled]
        edit_sel = discord.ui.Select(
            placeholder="② 選擇要編輯職業／名稱的位置" if filled_slots else "② 先在上面勾選有人的位置", row=1,
            options=[discord.SelectOption(label=label, value=k, default=k == self.editing,
                                          description=slot_suffix(info.get(k)).lstrip("｜")[:100] or "（尚未填寫）")
                     for k, label in filled_slots] or [discord.SelectOption(label="（無）", value="_")],
            disabled=not filled_slots,
        )
        edit_sel.callback = lambda i: self.on_edit_pick(i, edit_sel.values[0])
        self.add_item(edit_sel)

        if not self.editing:
            return
        if self.members:
            member_sel = discord.ui.Select(
                placeholder="從已錄取成員帶入（自動填入職業＋名稱）", row=2,
                options=[discord.SelectOption(label=name[:100], value=str(uid), description=f"職業：{jobs}"[:100])
                         for uid, name, jobs in self.members],
            )
            member_sel.callback = lambda i: self.on_member_pick(i, int(member_sel.values[0]))
            self.add_item(member_sel)
        manual = discord.ui.Button(label="手動輸入", emoji="⌨️", style=discord.ButtonStyle.primary, row=3)
        manual.callback = self.on_manual
        self.add_item(manual)
        clear = discord.ui.Button(label="清除這格的職業／名稱", emoji="🧹", row=3,
                                  disabled=self.editing not in info)
        clear.callback = self.on_clear
        self.add_item(clear)

    async def refresh(self, interaction: discord.Interaction, save: bool = True) -> None:
        if save:
            db.update_filled(self.rec["id"], self.rec["filled"])
            db.update_recruit_data(self.rec["id"], self.rec["data"])
        self.render()
        await interaction.response.edit_message(content=self.content(), view=self)
        if save:
            await refresh_post(interaction.client, self.rec)

    # ---------- 操作

    async def on_filled(self, interaction: discord.Interaction, values: list[str]):
        self.rec = db.get_recruit(self.rec["id"])
        self.rec["filled"] = list(values)
        info = self._slots()
        for k in [k for k in info if k not in values]:  # 改回招募中的位置，清掉職業／名稱
            info.pop(k)
        if self.editing not in values:
            self.editing = None
        await self.refresh(interaction)

    async def on_edit_pick(self, interaction: discord.Interaction, key: str):
        self.editing = key if key != "_" else None
        await self.refresh(interaction, save=False)

    async def on_member_pick(self, interaction: discord.Interaction, uid: int):
        name, jobs = next((n, j) for u, n, j in self.members if u == uid)
        info = self._slots()
        for k in [k for k, v in info.items() if v.get("user_id") == uid]:  # 一位成員只佔一格
            info.pop(k)
        info[self.editing] = {"job": jobs, "name": name, "user_id": uid}
        await self.refresh(interaction)

    async def on_manual(self, interaction: discord.Interaction):
        await self.open_modal(interaction, SlotModal(self))

    async def on_clear(self, interaction: discord.Interaction):
        self._slots().pop(self.editing, None)
        await self.refresh(interaction)


class SlotModal(discord.ui.Modal):
    def __init__(self, view: PartyEditView):
        size = view.rec["data"]["size"]
        super().__init__(title=f"編輯 {position_label(size, view.editing)}"[:45], timeout=900)
        self.view_ref = view
        current = view._slots().get(view.editing) or {}
        self.job = discord.ui.TextInput(label="職業", required=False, max_length=30,
                                        default=current.get("job") or None, placeholder="例如：忍者")
        self.name = discord.ui.TextInput(label="名稱", required=False, max_length=40,
                                         default=current.get("name") or None, placeholder="例如：遊戲角色名或暱稱")
        self.add_item(self.job)
        self.add_item(self.name)

    async def on_submit(self, interaction: discord.Interaction):
        view = self.view_ref
        view.touch()
        info = view._slots()
        job, name = self.job.value.strip(), self.name.value.strip()
        if not job and not name:
            info.pop(view.editing, None)
        else:
            old = info.get(view.editing) or {}
            # 名稱沒改就保留原本對應的成員（退出／踢出時才能自動清空這格）
            uid = old.get("user_id") if old.get("name") == name else None
            info[view.editing] = {"job": job, "name": name, "user_id": uid}
        await view.refresh(interaction)


class CloseButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:close:(?P<rid>\d+)"):
    """關閉招募；已關閉時同一顆按鈕變成「重啟招募」（按下時依資料庫目前狀態決定做哪一個）。"""

    def __init__(self, recruit_id: int, closed: bool = False):
        super().__init__(discord.ui.Button(
            label="重啟招募" if closed else "關閉招募", emoji="🔓" if closed else "🔒",
            style=discord.ButtonStyle.success if closed else discord.ButtonStyle.danger,
            custom_id=f"rc:close:{recruit_id}",
        ))
        self.recruit_id = recruit_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]))

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None or not is_manager(interaction.user, rec):
            return await interaction.response.send_message("只有團長可以關閉或重啟招募。", ephemeral=True)
        if rec["status"] == "disbanded":
            return await interaction.response.send_message("這個團隊已經解散了。", ephemeral=True)
        if rec["status"] == "closed":
            return await self.reopen(interaction, rec)
        db.set_recruit_status(rec["id"], "closed")
        rec["status"] = "closed"
        # 按鈕可能是在開頭訊息或最下面的快捷按鈕列上按的，兩邊都由 refresh_post 更新
        await interaction.response.defer()
        await refresh_post(interaction.client, rec)
        await interaction.followup.send(
            "已停止招募。貼文會保留，團長選單的出團投票、缺裝登記、掉落分配照常可用；"
            "不再需要時可以自行封存或刪除貼文。", ephemeral=True,
        )
        # 在貼文公告並 @ 已加入的成員
        slots = positions_for(rec["data"]["size"])
        have = sum(k in rec["filled"] for k, _ in slots)
        members = [u for u in db.accepted_user_ids(rec["id"]) if u != interaction.user.id]
        await announce(
            interaction.client, rec["thread_id"],
            f"🔒 團長 {interaction.user.display_name} 已停止招募「{rec['data']['title']}」"
            f"（目前隊伍 {have} / {len(slots)}）。\n出團投票、缺裝總表、攻略等功能照常可用。\n"
            + " ".join(f"<@{u}>" for u in members),
            ping=members,
        )
        # 通知還在等審核的應徵者
        for app in db.list_applications(rec["id"], status="pending"):
            db.set_application_status(app["id"], "rejected")
            await dm(interaction.client, app["user_id"],
                     f"招募「{rec['data']['title']}」已經停止招募，你的應徵（編號 `{app['id']}`）未被錄取，感謝你的應徵 🙏")

    async def reopen(self, interaction: discord.Interaction, rec: dict) -> None:
        db.set_recruit_status(rec["id"], "open")
        rec["status"] = "open"
        await interaction.response.defer()
        await refresh_post(interaction.client, rec)  # 「🙋 應徵」重新啟用、拿掉［已關閉］
        slots = positions_for(rec["data"]["size"])
        missing = [label for k, label in slots if k not in rec["filled"]]
        await interaction.followup.send(
            "🔓 已重啟招募，貼文上的「🙋 應徵」重新開放。" +
            ("" if missing else "\n⚠️ 目前隊伍是滿的，請先到「✏️ 更新隊伍狀態」取消已空出來的位置，別人才能應徵。"),
            ephemeral=True,
        )
        # 在貼文公告並 @ 已加入的成員
        members = [u for u in db.accepted_user_ids(rec["id"]) if u != interaction.user.id]
        await announce(
            interaction.client, rec["thread_id"],
            f"🔓 團長 {interaction.user.display_name} 重新開放招募「{rec['data']['title']}」"
            f"（缺 {len(missing)} / {len(slots)}：{'、'.join(missing) or '目前無'}）。\n"
            + " ".join(f"<@{u}>" for u in members),
            ping=members,
        )


# ---------------------------------------------------------------- 團隊工具

TOOLS = {
    # 公開貼文上（所有人）
    "guide": ("攻略", "📖"),
    "table": ("缺裝總表", "📊"),
    # 團長選單裡
    "poll": ("發起出團投票", "📅"),
    "pollclose": ("結束出團投票", "🔒"),
    "gear": ("缺裝登記", "📋"),
    "loot": ("掉落分配", "🎁"),
    "tpub": ("公開缺裝總表", "📢"),
    "guide_edit": ("設定攻略", "✏️"),
}


async def open_tool(interaction: discord.Interaction, act: str, rec: dict) -> None:
    """招募貼文工具的共用入口（貼文按鈕、發佈後的選填步驟都走這裡）。

    團長專屬的功能只會出現在團長選單裡；這裡再檢查一次權限（舊貼文上可能還留著舊按鈕）。
    缺裝總表、攻略所有人都能看。成員仍然可以在團長發起的投票裡投票。
    """
    thread_id = rec["thread_id"]
    leader_only = {"poll", "pollclose", "gear", "loot", "tpub", "guide_edit"}
    if act in leader_only and not is_manager(interaction.user, rec):
        return await interaction.response.send_message(
            f"只有團長 <@{rec['leader_id']}> 可以使用「{TOOLS[act][0]}」。",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )
    if act == "pollclose":
        polls = db.open_polls(thread_id)
        if not polls:
            return await interaction.response.send_message("目前沒有進行中的出團投票。", ephemeral=True)
        if len(polls) == 1:
            await interaction.response.send_message(f"🔒 已結束投票「{polls[0]['title']}」，並通知投票成員。",
                                                    ephemeral=True)
            return await close_poll(interaction.client, polls[0], interaction.user)
        return await interaction.response.send_message("選擇要結束的投票：", view=PollCloseSelectView(interaction, polls),
                                                       ephemeral=True)
    if act == "tpub":
        await interaction.response.send_message("✅ 已把缺裝總表公開到貼文並通知成員。", ephemeral=True)
        return await publish_table(interaction.client, thread_id, interaction.user)
    if act == "poll":
        await interaction.response.send_modal(PollModal(thread_id))
    elif act == "gear":
        view = GearRegisterView(interaction, thread_id)
        await interaction.response.send_message(view.content(), view=view, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())
    elif act == "loot":
        view = LootView(interaction, thread_id)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)
        await view.announce_start()
    elif act == "table":
        # 所有人都能看；團長多一個「公開到貼文並通知成員」按鈕
        if is_manager(interaction.user, rec):
            await interaction.response.send_message(embed=table_embed(thread_id), ephemeral=True,
                                                    view=TablePublishView(interaction, thread_id))
        else:
            await interaction.response.send_message(embed=table_embed(thread_id), ephemeral=True)
    elif act == "guide":
        # 所有人都能看；團長多一個「設定攻略」按鈕
        rec = db.get_recruit(rec["id"])
        view = GuideView(interaction, rec)
        await interaction.response.send_message(embed=guide_embed(rec), view=view, ephemeral=True)
    elif act == "guide_edit":
        await interaction.response.send_modal(GuideModal(db.get_recruit(rec["id"])))


class ToolButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"rc:(?P<act>poll|pollclose|gear|loot|table|tpub|guide|guide_edit):(?P<rid>\d+)"):
    def __init__(self, recruit_id: int, act: str, row: int | None = None):
        label, emoji = TOOLS[act]
        super().__init__(discord.ui.Button(
            label=label, emoji=emoji, style=discord.ButtonStyle.secondary, row=row, custom_id=f"rc:{act}:{recruit_id}",
        ))
        self.recruit_id, self.act = recruit_id, act

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]), match["act"])

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None:
            return await interaction.response.send_message("找不到這個招募。", ephemeral=True)
        await open_tool(interaction, self.act, rec)


# ---------------------------------------------------------------- 退出團隊

class LeaveButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:leave:(?P<rid>\d+)"):
    def __init__(self, recruit_id: int):
        super().__init__(discord.ui.Button(
            label="退出團隊", emoji="🚪", style=discord.ButtonStyle.secondary, row=0, custom_id=f"rc:leave:{recruit_id}",
        ))
        self.recruit_id = recruit_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]))

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None:
            return await interaction.response.send_message("找不到這個招募。", ephemeral=True)
        if interaction.user.id == rec["leader_id"]:
            return await interaction.response.send_message(
                "團長不能退出自己的團隊；不再招募請在「🧭 我的選單」按「🔒 關閉招募」。", ephemeral=True)
        app = db.get_user_application(rec["id"], interaction.user.id)
        if app is None or app["status"] != "accepted":
            return await interaction.response.send_message("你目前不是這個團隊的成員。", ephemeral=True)
        await interaction.response.send_message(
            f"確定要退出「{rec['data']['title']}」嗎？\n退出後會通知團長，並把你移出這個討論串。",
            view=LeaveConfirmView(interaction, rec, app), ephemeral=True,
        )


class LeaveConfirmView(AutoDeleteView):
    def __init__(self, origin, rec: dict, app: dict):
        super().__init__(origin)
        self.rec, self.app = rec, app
        ok = discord.ui.Button(label="確定退出", emoji="🚪", style=discord.ButtonStyle.danger)
        ok.callback = self.on_confirm
        cancel = discord.ui.Button(label="取消", style=discord.ButtonStyle.secondary)
        cancel.callback = self.on_cancel
        self.add_item(ok)
        self.add_item(cancel)

    async def on_cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="已取消，你仍在團隊中。", view=None)
        self.touch(5)

    async def on_confirm(self, interaction: discord.Interaction):
        self.stop()
        rec = db.get_recruit(self.rec["id"])
        app = db.get_user_application(rec["id"], interaction.user.id)
        if app is None or app["status"] != "accepted":
            return await interaction.response.edit_message(content="你目前不是這個團隊的成員。", view=None)
        await interaction.response.edit_message(content=f"🚪 你已退出「{rec['data']['title']}」，已通知團長。", view=None)
        self.touch(10)
        await leave_team(interaction.client, rec, app, interaction.user)


async def remove_member(client: discord.Client, rec: dict, app: dict, uid: int, status: str) -> str:
    """成員離開（退出或被踢出）的共用處理；回傳空出位置的說明。"""
    thread_id, size = rec["thread_id"], rec["data"]["size"]
    db.set_application_status(app["id"], status)

    # 位置改回招募中：優先看位置上記錄的成員；沒記錄時，只選一個位置的人才知道他佔哪一格
    slots = rec["data"].setdefault("slots", {})
    seats = [k for k, v in slots.items() if v.get("user_id") == uid]
    pos = app["positions"]
    if not seats and len(pos) == 1 and pos[0] != ANY and pos[0] in rec["filled"]:
        seats = [pos[0]]
    for k in seats:
        slots.pop(k, None)
        if k in rec["filled"]:
            rec["filled"].remove(k)
    if seats:
        db.update_filled(rec["id"], rec["filled"])
        db.update_recruit_data(rec["id"], rec["data"])
        seat = "、".join(f"「{position_label(size, k)}」" for k in seats) + "已自動改回招募中。"
    else:
        seat = "他當初選了多個／不限位置，請在「🧭 我的選單」→「✏️ 更新隊伍狀態」調整空出來的位置。"
    await refresh_post(client, rec)

    # 從進行中的出團投票、缺裝總表移除
    for poll in db.open_polls(thread_id):
        if uid in poll["members"]:
            poll["members"].remove(uid)
            db.set_poll_members(poll["id"], poll["members"])
            db.delete_vote(poll["id"], uid)
            await refresh_poll(client, poll)
    db.delete_gear(thread_id, uid)

    # 移出討論串（機器人需要「管理討論串」權限）
    try:
        thread = await get_channel(client, thread_id)
        await thread.remove_user(discord.Object(uid))
    except discord.HTTPException:
        log.warning("無法把 %s 移出招募 #%s 的討論串", uid, rec["id"])
    return seat


async def leave_team(client: discord.Client, rec: dict, app: dict, user: discord.abc.User) -> None:
    uid, thread_id, size = user.id, rec["thread_id"], rec["data"]["size"]
    seat = await remove_member(client, rec, app, uid, "left")

    # 通知團長（私訊；團長關閉私訊時改在貼文 @）
    pos_text = "、".join(position_label(size, p) for p in app["positions"])
    text = (f"🚪 {user.display_name}（<@{uid}>｜{pos_text}）退出了你的團隊「{rec['data']['title']}」。\n{seat}\n"
            f"招募貼文：https://discord.com/channels/{rec['guild_id']}/{thread_id}")
    dm_ok = await dm(client, rec["leader_id"], text)
    await announce(
        client, thread_id,
        f"🚪 {user.display_name} 已退出隊伍（{pos_text}）。" + ("" if dm_ok else f"\n<@{rec['leader_id']}> {seat}"),
        ping=[] if dm_ok else [rec["leader_id"]],
    )


# ---------------------------------------------------------------- 解散團隊（團長）

class DisbandButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:disband:(?P<rid>\d+)"):
    def __init__(self, recruit_id: int):
        super().__init__(discord.ui.Button(
            label="解散團隊", emoji="💥", style=discord.ButtonStyle.danger, custom_id=f"rc:disband:{recruit_id}",
        ))
        self.recruit_id = recruit_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]))

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None or not is_manager(interaction.user, rec):
            return await interaction.response.send_message("只有團長可以解散團隊。", ephemeral=True)
        if rec["status"] == "disbanded":
            return await interaction.response.send_message("這個團隊已經解散了。", ephemeral=True)
        members = db.accepted_user_ids(rec["id"])
        await interaction.response.send_message(
            f"⚠️ 確定要解散「{rec['data']['title']}」嗎？**這個動作無法復原。**\n"
            f"・通知 {len(members)} 位已錄取成員和還在等審核的應徵者\n"
            "・把成員移出討論串\n・結束進行中的出團投票，停用所有按鈕\n・封存並鎖定貼文",
            view=DisbandConfirmView(interaction, rec), ephemeral=True,
        )


class DisbandConfirmView(AutoDeleteView):
    def __init__(self, origin, rec: dict):
        super().__init__(origin)
        self.rec = rec
        ok = discord.ui.Button(label="確定解散", emoji="💥", style=discord.ButtonStyle.danger)
        ok.callback = self.on_confirm
        cancel = discord.ui.Button(label="取消", style=discord.ButtonStyle.secondary)
        cancel.callback = self.on_cancel
        self.add_item(ok)
        self.add_item(cancel)

    async def on_cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="已取消，團隊照常進行。", view=None)
        self.touch(5)

    async def on_confirm(self, interaction: discord.Interaction):
        self.stop()
        rec = db.get_recruit(self.rec["id"])
        if rec["status"] == "disbanded":
            return await interaction.response.edit_message(content="這個團隊已經解散了。", view=None)
        await interaction.response.edit_message(content=f"💥 已解散「{rec['data']['title']}」，正在通知成員……", view=None)
        n = await disband_team(interaction.client, rec, interaction.user)
        await interaction.edit_original_response(content=f"💥 已解散「{rec['data']['title']}」，已通知 {n} 位成員並封存貼文。")
        self.touch(10)


async def disband_team(client: discord.Client, rec: dict, leader: discord.abc.User) -> int:
    """解散團隊；回傳通知的成員人數。"""
    title, thread_id = rec["data"]["title"], rec["thread_id"]
    db.set_recruit_status(rec["id"], "disbanded")
    rec["status"] = "disbanded"

    # 結束進行中的出團投票
    for poll in db.open_polls(thread_id):
        db.set_poll_status(poll["id"], "closed")
        poll["status"] = "closed"
        await refresh_poll(client, poll)

    # 還在等審核的應徵者 → 未錄取
    for app in db.list_applications(rec["id"], status="pending"):
        db.set_application_status(app["id"], "rejected")
        await dm(client, app["user_id"], f"招募「{title}」的團隊已解散，你的應徵（編號 `{app['id']}`）未被錄取，感謝你的應徵 🙏")

    # 已錄取成員：私訊＋貼文 @
    members = [a for a in db.list_applications(rec["id"], status="accepted") if a["user_id"] != leader.id]
    for app in members:
        db.set_application_status(app["id"], "disbanded")
        await dm(client, app["user_id"], f"💥 團長 {leader.display_name} 已解散團隊「{title}」，感謝你一起參與 🙏")
    ids = [a["user_id"] for a in members]
    await announce(
        client, thread_id,
        f"💥 團長 {leader.display_name} 已解散團隊「{title}」，感謝大家的參與 🙏\n"
        "成員將被移出討論串，貼文會封存並鎖定。\n" + " ".join(f"<@{u}>" for u in ids),
        ping=ids,
    )

    # 停用所有按鈕（開頭訊息與最下面的招募資訊）
    await refresh_post(client, rec)

    # 移出成員並封存、鎖定貼文（機器人需要「管理討論串」權限）
    try:
        thread = await get_channel(client, thread_id)
        for uid in ids:
            try:
                await thread.remove_user(discord.Object(uid))
            except discord.HTTPException:
                log.warning("無法把 %s 移出招募 #%s 的討論串", uid, rec["id"])
        await thread.edit(archived=True, locked=True)
    except discord.HTTPException:
        log.warning("無法封存招募 #%s 的討論串（機器人需要「管理討論串」權限）", rec["id"])
    return len(ids)


# ---------------------------------------------------------------- 踢出成員（團長）

class KickButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:kick:(?P<rid>\d+)"):
    def __init__(self, recruit_id: int):
        super().__init__(discord.ui.Button(
            label="踢出成員", emoji="👢", style=discord.ButtonStyle.secondary, custom_id=f"rc:kick:{recruit_id}",
        ))
        self.recruit_id = recruit_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]))

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None or not is_manager(interaction.user, rec):
            return await interaction.response.send_message("只有團長可以踢出成員。", ephemeral=True)
        apps = [a for a in db.list_applications(rec["id"], status="accepted") if a["user_id"] != rec["leader_id"]]
        if not apps:
            return await interaction.response.send_message("目前沒有已錄取的成員可以踢出。", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)  # 查成員名稱可能需要一點時間
        names = await _member_names(interaction, [a["user_id"] for a in apps])
        view = KickView(interaction, rec, apps, names)
        await interaction.followup.send("👢 選擇要踢出的成員（只有你看得到）：", view=view, ephemeral=True)


async def _member_names(interaction: discord.Interaction, ids: list[int]) -> dict[int, str]:
    names = {}
    for uid in ids:
        member = interaction.guild.get_member(uid) if interaction.guild else None
        if member is None and interaction.guild:
            try:
                member = await interaction.guild.fetch_member(uid)
            except discord.HTTPException:
                member = None
        names[uid] = member.display_name if member else f"（已離開伺服器 {uid}）"
    return names


class KickView(AutoDeleteView):
    def __init__(self, origin, rec: dict, apps: list[dict], names: dict[int, str]):
        super().__init__(origin)
        self.rec, self.names = rec, names
        self.apps = {a["user_id"]: a for a in apps}
        size = rec["data"]["size"]
        self.select = discord.ui.Select(
            placeholder="選擇要踢出的成員",
            options=[discord.SelectOption(
                label=f"{names[a['user_id']]}｜{'、'.join(position_label(size, p) for p in a['positions'])}"[:100],
                description=f"職業：{a['jobs']}"[:100], value=str(a["user_id"]),
            ) for a in apps[:25]],
        )
        self.select.callback = self.on_pick
        self.add_item(self.select)

    async def on_pick(self, interaction: discord.Interaction):
        uid = int(self.select.values[0])
        await self.open_modal(interaction, KickModal(self, uid, self.names[uid]))


class KickModal(discord.ui.Modal):
    def __init__(self, view: KickView, uid: int, name: str):
        super().__init__(title=f"踢出 {name}"[:45], timeout=900)
        self.view_ref, self.uid, self.name = view, uid, name
        self.reason = discord.ui.TextInput(
            label="原因（選填，會私訊告知對方）", style=discord.TextStyle.paragraph, required=False, max_length=300,
            placeholder="按「提交」就會把對方踢出團隊並移出討論串",
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        view = self.view_ref
        rec = db.get_recruit(view.rec["id"])
        app = db.get_user_application(rec["id"], self.uid)
        if app is None or app["status"] != "accepted":
            return await interaction.response.edit_message(content=f"{self.name} 已經不是這個團隊的成員了。", view=None)
        view.stop()
        await interaction.response.edit_message(content=f"👢 正在把 {self.name} 移出團隊……", view=None)
        reason = self.reason.value.strip()
        seat = await remove_member(interaction.client, rec, app, self.uid, "kicked")

        title = rec["data"]["title"]
        await dm(interaction.client, self.uid,
                 f"👢 你已被團長移出團隊「{title}」。" + (f"\n原因：{reason}" if reason else ""))
        pos_text = "、".join(position_label(rec["data"]["size"], p) for p in app["positions"])
        await announce(interaction.client, rec["thread_id"],
                       f"👢 {self.name} 已被團長移出隊伍（{pos_text}）。")
        await interaction.edit_original_response(content=f"👢 已把 {self.name} 移出團隊並通知對方。\n{seat}")
        view.touch(15)


# ---------------------------------------------------------------- 我的選單（依身分顯示）

def _is_member(rec: dict, user_id: int) -> bool:
    app = db.get_user_application(rec["id"], user_id)
    return app is not None and app["status"] == "accepted"


class MenuButton(discord.ui.DynamicItem[discord.ui.Button], template=r"rc:menu:(?P<rid>\d+)"):
    def __init__(self, recruit_id: int):
        super().__init__(discord.ui.Button(
            label="我的選單", emoji="🧭", style=discord.ButtonStyle.primary, custom_id=f"rc:menu:{recruit_id}",
        ))
        self.recruit_id = recruit_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["rid"]))

    async def callback(self, interaction: discord.Interaction):
        rec = db.get_recruit(self.recruit_id)
        if rec is None:
            return await interaction.response.send_message("找不到這個招募。", ephemeral=True)
        await open_menu(interaction, rec)


async def open_menu(interaction: discord.Interaction, rec: dict) -> None:
    """團長 → 團長選單；已錄取成員 → 成員選單；其他人 → 提示應徵。都只有自己看得到。"""
    if rec["status"] == "disbanded":
        return await interaction.response.send_message("這個團隊已經解散了。", ephemeral=True)
    uid = interaction.user.id
    # 順序：團長本人 → 已錄取成員 → 伺服器管理員（可代管）
    if uid == rec["leader_id"]:
        view = LeaderMenuView(interaction, rec)
        return await interaction.response.send_message(view.content(), view=view, ephemeral=True)
    if _is_member(rec, uid):
        view = MemberMenuView(interaction, rec)
        return await interaction.response.send_message(view.content(), view=view, ephemeral=True)
    if is_manager(interaction.user, rec):
        view = LeaderMenuView(interaction, rec)
        return await interaction.response.send_message(
            view.content().replace("（只有你看得到）", "（伺服器管理員代管，只有你看得到）"), view=view, ephemeral=True)
    tip = "按貼文上的「🙋 應徵」申請加入。" if rec["status"] == "open" else "這個招募已經停止招募。"
    await interaction.response.send_message(f"你目前還不是這個團隊的成員。{tip}", ephemeral=True)


class LeaderMenuView(AutoDeleteView):
    """團長選單：所有團長專屬的功能都在這裡，成員看不到。"""

    def __init__(self, origin: discord.Interaction, rec: dict):
        super().__init__(origin, idle=180)
        rid = rec["id"]
        has_poll = bool(db.open_polls(rec["thread_id"]))
        self.closed = rec["status"] == "closed"
        rows = [
            # 隊伍（已停止招募時，「關閉招募」變成「重啟招募」）
            [PartyEditButton(rid), CloseButton(rid, closed=self.closed), ToolButton(rid, "guide_edit")],
            # 出團與裝備
            [ToolButton(rid, "poll"), ToolButton(rid, "pollclose"), ToolButton(rid, "gear"),
             ToolButton(rid, "loot"), ToolButton(rid, "tpub")],
            # 成員
            [KickButton(rid), DisbandButton(rid)],
        ]
        for row, items in enumerate(rows):
            for item in items:
                item.item.row = row
                self.add_item(item)
        rows[1][1].item.disabled = not has_poll  # 沒有進行中的投票

    def content(self) -> str:
        return (
            "👑 **團長選單**（只有你看得到）\n"
            + ("・隊伍：✏️ 更新隊伍狀態、🔓 重啟招募（目前已停止招募）、✏️ 設定攻略\n" if self.closed
               else "・隊伍：✏️ 更新隊伍狀態、🔒 關閉招募、✏️ 設定攻略\n")
            + "・出團與裝備：📅 發起／🔒 結束出團投票、📋 缺裝登記、🎁 掉落分配、📢 公開缺裝總表\n"
            "・成員：👢 踢出成員、💥 解散團隊"
        )


class MemberMenuView(AutoDeleteView):
    """成員選單：成員專屬的功能，團長看不到。"""

    def __init__(self, origin: discord.Interaction, rec: dict):
        super().__init__(origin, idle=180)
        self.rec = rec
        self.add_item(LeaveButton(rec["id"]))

    def content(self) -> str:
        return (
            f"🧑‍🤝‍🧑 **成員選單**｜{self.rec['data']['title']}（只有你看得到）\n"
            "攻略和缺裝總表在貼文上的「📖 攻略」「📊 缺裝總表」。\n"
            "如果之後不能參加，可以按「🚪 退出團隊」，會通知團長。"
        )


class PollCloseSelectView(AutoDeleteView):
    """有多個進行中的投票時，選擇要結束哪一個。"""

    def __init__(self, origin: discord.Interaction, polls: list[dict]):
        super().__init__(origin)
        self.polls = {p["id"]: p for p in polls}
        self.select = discord.ui.Select(
            placeholder="選擇要結束的投票",
            options=[discord.SelectOption(label=p["title"][:100], value=str(p["id"])) for p in polls[:25]],
        )
        self.select.callback = self.on_pick
        self.add_item(self.select)

    async def on_pick(self, interaction: discord.Interaction):
        poll = db.get_poll(int(self.select.values[0]))
        self.stop()
        if poll["status"] != "open":
            return await interaction.response.edit_message(content="這個投票已經結束了。", view=None)
        await interaction.response.edit_message(content=f"🔒 已結束投票「{poll['title']}」，並通知投票成員。", view=None)
        self.touch(5)
        await close_poll(interaction.client, poll, interaction.user)
