"""建立招募：看板按鈕 → 私人面板精靈（開團設定 → 選副本 → 隊伍狀態 → 填寫內容）→ 發佈到論壇 → 選填：出團投票、缺裝登記。"""
import io
import logging
import math

import discord

import config
import db
from catalog import CATALOG, CUSTOM
from common import (FREQUENCY, PARTY_TYPE, SCHEDULE, AutoDeleteView, positions_for,
                    recruit_embed)
from ui_apply import open_tool, post_view

log = logging.getLogger(__name__)
PAGE = 24  # 選單最多 25 項，第 1 項留給「其他／自行輸入」


def _opt(label: str, value: str, current) -> discord.SelectOption:
    return discord.SelectOption(label=label[:100], value=value, default=value == current)


async def start_wizard(interaction: discord.Interaction) -> None:
    if interaction.guild is None:
        return await interaction.response.send_message("請在伺服器內使用。", ephemeral=True)
    view = WizardView(interaction)
    await interaction.response.send_message(view.content(), view=view, ephemeral=True)


class WizardView(AutoDeleteView):
    def __init__(self, origin: discord.Interaction):
        super().__init__(origin)
        self.d = {
            "version": None, "category": None, "sub": None,
            "duty_id": None, "duty_name": None, "size": 8,
            "schedule": "confirmed", "frequency": "once", "party_type": "normal",
            "filled": [],
        }
        self.image: tuple[str, bytes] | None = None  # 選填的招募圖片（檔名, 內容）
        self.step = "setup"
        self.page = 0
        self.query: str | None = None
        self.render()

    # ------------------------------------------------------------ 小工具

    def _add_select(self, *, placeholder, options, row, on_pick, min_values=1, max_values=1, disabled=False):
        if not options:
            options, disabled = [discord.SelectOption(label="（請先完成上一個選項）", value="_none")], True
        sel = discord.ui.Select(
            placeholder=placeholder, options=options, row=row, disabled=disabled,
            min_values=min_values, max_values=min(max_values, len(options)),
        )

        async def callback(interaction):
            await on_pick(interaction, sel.values)
        sel.callback = callback
        self.add_item(sel)

    def _add_button(self, label, on_click, *, row, style=discord.ButtonStyle.secondary, emoji=None, disabled=False):
        btn = discord.ui.Button(label=label, style=style, emoji=emoji, row=row, disabled=disabled)

        async def callback(interaction):
            await on_click(interaction)
        btn.callback = callback
        self.add_item(btn)

    def render(self) -> None:
        self.clear_items()
        {"setup": self._build_setup, "more": self._build_more,
         "duty": self._build_duty, "party": self._build_party}[self.step]()

    def content(self) -> str:
        return {"setup": self._text_setup, "more": self._text_more,
                "duty": self._text_duty, "party": self._text_party}[self.step]()

    async def refresh(self, interaction: discord.Interaction) -> None:
        self.render()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def goto(self, interaction: discord.Interaction, step: str) -> None:
        self.step = step
        await self.refresh(interaction)

    def _clear_duty(self) -> None:
        self.d.update(duty_id=None, duty_name=None, filled=[])

    # ------------------------------------------------------------ 步驟 1：開團設定

    def _text_setup(self) -> str:
        d = self.d
        return (
            "依序完成 3 個必要選項，再按下一步。\n"
            f"目前預設：{SCHEDULE[d['schedule']]} / {FREQUENCY[d['frequency']]} / {PARTY_TYPE[d['party_type']]}\n"
            "需要修改時再按「更多設定」。\n\n"
            f"最後一次操作後，{self.idle} 秒後自動消失。"
        )

    def _build_setup(self) -> None:
        d = self.d
        self._add_select(
            placeholder="1. 選擇遊戲版本", row=0, on_pick=self._pick_version,
            options=[_opt(label, vid, d["version"]) for vid, label in CATALOG.versions.items()],
        )
        self._add_select(
            placeholder="2. 先選活動大分類", row=1, on_pick=self._pick_category,
            options=[_opt(c["label"], cid, d["category"]) for cid, c in CATALOG.categories.items()],
        )
        subs = CATALOG.categories[d["category"]]["subs"] if d["category"] else []
        self._add_select(
            placeholder="2-2. 再選活動細項", row=2, on_pick=self._pick_sub,
            options=[_opt(s["label"], s["id"], d["sub"]) for s in subs],
        )
        self._add_button("更多設定", lambda i: self.goto(i, "more"), emoji="⚙️", row=3)
        self._add_button("下一步：選擇副本", self._to_duty, style=discord.ButtonStyle.primary, row=3,
                         disabled=not (d["version"] and d["category"] and d["sub"]))

    async def _pick_version(self, interaction, values):
        self.d["version"] = values[0]
        self._clear_duty()
        await self.refresh(interaction)

    async def _pick_category(self, interaction, values):
        self.d.update(category=values[0], sub=None)
        self._clear_duty()
        await self.refresh(interaction)

    async def _pick_sub(self, interaction, values):
        self.d["sub"] = values[0]
        self._clear_duty()
        await self.refresh(interaction)

    async def _to_duty(self, interaction):
        self.page, self.query = 0, None
        await self.goto(interaction, "duty")

    # ------------------------------------------------------------ 更多設定

    def _text_more(self) -> str:
        return "⚙️ 更多設定：選好後按「返回」。"

    def _build_more(self) -> None:
        d = self.d
        for row, (key, table, ph) in enumerate([
            ("schedule", SCHEDULE, "場次"), ("frequency", FREQUENCY, "活動頻率"), ("party_type", PARTY_TYPE, "團類型"),
        ]):
            async def pick(interaction, values, key=key):
                self.d[key] = values[0]
                await self.refresh(interaction)
            self._add_select(placeholder=ph, row=row, on_pick=pick,
                             options=[_opt(label, k, d[key]) for k, label in table.items()])
        self._add_button("返回", lambda i: self.goto(i, "setup"), emoji="⬅️", row=3)

    # ------------------------------------------------------------ 步驟 2：選副本

    def _duty_list(self):
        d = self.d
        if self.query:
            return CATALOG.search(self.query, prefer_version=d["version"])
        return CATALOG.filter(d["version"], d["category"], d["sub"])

    def _text_duty(self) -> str:
        d, items = self.d, self._duty_list()
        lines = ["請直接在這張面板選擇具體副本；可翻頁或用名稱／簡稱搜尋。"]
        if self.query:
            lines.append(f"🔎 搜尋「{self.query}」：找到 {len(items)} 筆（按「清除搜尋」回到分類清單）")
        pages = max(1, math.ceil(len(items) / PAGE))
        if pages > 1:
            lines.append(f"第 {self.page + 1} / {pages} 頁")
        if d["duty_id"] == CUSTOM:
            lines.append("\n✅ 目前已選擇：**其他／自行輸入**（最後一步再填名稱）")
        elif d["duty_name"]:
            lines.append(f"\n✅ 目前已選擇：**{d['duty_name']}**")
        if d["duty_id"]:
            lines.append("確認無誤後，按「下一步：設定隊伍狀態」。")
        return "\n".join(lines)

    def _build_duty(self) -> None:
        d, items = self.d, self._duty_list()
        pages = max(1, math.ceil(len(items) / PAGE))
        self.page = min(self.page, pages - 1)
        chunk = items[self.page * PAGE:(self.page + 1) * PAGE]

        options = [discord.SelectOption(label="其他／自行輸入名稱", value=CUSTOM, emoji="✏️",
                                        default=d["duty_id"] == CUSTOM)]
        for x in chunk:
            desc = "、".join(x.aliases)
            if self.query:
                desc = f"{CATALOG.version_label(x.version)}｜{desc}"
            options.append(discord.SelectOption(label=x.name[:100], value=x.id, description=desc[:100] or None,
                                                default=x.id == d["duty_id"]))
        self._add_select(placeholder="選擇這次招募的具體副本", options=options, row=0, on_pick=self._pick_duty)

        self._add_button("搜尋副本名稱／簡稱", self._open_search, emoji="🔎", row=1)
        self._add_button("下一步：設定隊伍狀態", self._to_party, style=discord.ButtonStyle.primary, row=1,
                         disabled=d["duty_id"] is None)
        if pages > 1:
            self._add_button("上一頁", self._prev_page, emoji="◀️", row=2, disabled=self.page == 0)
            self._add_button("下一頁", self._next_page, emoji="▶️", row=2, disabled=self.page >= pages - 1)
        if self.query:
            self._add_button("清除搜尋", self._clear_search, emoji="✖️", row=2)
        self._add_button("返回開團設定", lambda i: self.goto(i, "setup"), emoji="⬅️", row=3)

    async def _pick_duty(self, interaction, values):
        d = self.d
        if values[0] == CUSTOM:
            size = CATALOG.sub_size(d["category"], d["sub"])
            d.update(duty_id=CUSTOM, duty_name=None)
        else:
            duty = CATALOG.get(values[0])
            size = duty.size
            # 搜尋可能跨版本／分類，以副本本身為準
            d.update(duty_id=duty.id, duty_name=duty.name, version=duty.version,
                     category=duty.category, sub=duty.sub)
        if size != d["size"]:
            d.update(size=size, filled=[])
        await self.refresh(interaction)

    async def _open_search(self, interaction):
        await self.open_modal(interaction, SearchModal(self))

    async def _clear_search(self, interaction):
        self.query, self.page = None, 0
        await self.refresh(interaction)

    async def _prev_page(self, interaction):
        self.page -= 1
        await self.refresh(interaction)

    async def _next_page(self, interaction):
        self.page += 1
        await self.refresh(interaction)

    async def _to_party(self, interaction):
        await self.goto(interaction, "party")

    # ------------------------------------------------------------ 步驟 3：隊伍狀態

    def _text_party(self) -> str:
        d = self.d
        slots = positions_for(d["size"])
        have = [label for k, label in slots if k in d["filled"]]
        need = [label for k, label in slots if k not in d["filled"]]
        return (
            f"副本：**{d['duty_name'] or '其他／自行輸入'}**\n"
            "請選擇隊伍中**已經有人**的位置（包含你自己），沒選的位置會顯示為招募中。\n\n"
            f"已有人：{'、'.join(have) or '（無）'}\n"
            f"招募中：{'、'.join(need) or '（無，隊伍已滿）'}\n\n"
            + (f"🖼️ 圖片：**{self.image[0]}**（會顯示在論壇卡片上）" if self.image
               else "🖼️ 圖片：未選擇（選填；有圖片時論壇卡片會顯示這張圖）")
        )

    def _build_party(self) -> None:
        d = self.d
        slots = positions_for(d["size"])
        self._add_select(
            placeholder="選擇「已經有人」的位置（可複選，可不選）", row=0, on_pick=self._pick_filled,
            min_values=0, max_values=len(slots),
            options=[discord.SelectOption(label=label, value=k, default=k in d["filled"]) for k, label in slots],
        )
        self._add_button("下一步：填寫招募內容", self._open_details, style=discord.ButtonStyle.primary, row=1,
                         disabled=len(d["filled"]) >= len(slots))
        self._add_button("返回選擇副本", lambda i: self.goto(i, "duty"), emoji="⬅️", row=1)
        self._add_button("更換圖片" if self.image else "上傳圖片（選填）", self._open_image, emoji="🖼️", row=2)
        if self.image:
            self._add_button("移除圖片", self._remove_image, emoji="🗑️", row=2)

    async def _pick_filled(self, interaction, values):
        self.d["filled"] = list(values)
        await self.refresh(interaction)

    async def _open_image(self, interaction):
        await self.open_modal(interaction, ImageModal(self))

    async def _remove_image(self, interaction):
        self.image = None
        await self.refresh(interaction)

    async def _open_details(self, interaction):
        await self.open_modal(interaction, RecruitModal(self))


MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 機器人上傳檔案上限 10 MB


class ImageModal(discord.ui.Modal):
    def __init__(self, wizard: "WizardView"):
        super().__init__(title="上傳招募圖片", timeout=900)
        self.wizard = wizard
        self.upload = discord.ui.FileUpload(max_values=1)
        self.add_item(discord.ui.Label(
            text="招募圖片", component=self.upload,
            description="PNG／JPG／GIF／WEBP，10 MB 以內；會顯示在論壇卡片和貼文上",
        ))

    async def on_submit(self, interaction: discord.Interaction):
        wizard = self.wizard
        wizard.touch()
        att = self.upload.values[0]
        if not (att.content_type or "").startswith("image/"):
            return await interaction.response.send_message("請上傳圖片檔（PNG／JPG／GIF／WEBP）。", ephemeral=True)
        if att.size > MAX_IMAGE_BYTES:
            return await interaction.response.send_message("圖片超過 10 MB，請壓縮後再上傳。", ephemeral=True)
        # 先回應（下載大圖可能超過 Discord 的 3 秒回應時限），再下載：上傳的暫存網址不會一直有效
        await interaction.response.defer()
        wizard.image = (att.filename, await att.read())
        wizard.render()
        await interaction.edit_original_response(content=wizard.content(), view=wizard)


class SearchModal(discord.ui.Modal, title="搜尋副本"):
    query = discord.ui.TextInput(label="副本名稱或簡稱", placeholder="例如：M1S、絕伊甸、輕量級", max_length=50)

    def __init__(self, wizard: WizardView):
        super().__init__(timeout=900)
        self.wizard = wizard

    async def on_submit(self, interaction: discord.Interaction):
        self.wizard.query = self.query.value.strip() or None
        self.wizard.page = 0
        self.wizard.touch()
        await self.wizard.refresh(interaction)


class RecruitModal(discord.ui.Modal):
    def __init__(self, wizard: WizardView):
        super().__init__(title="填寫招募內容", timeout=900)
        self.wizard = wizard
        d = wizard.d
        self.custom_name = None
        if d["duty_id"] == CUSTOM:
            self.custom_name = discord.ui.TextInput(label="活動名稱", max_length=80,
                                                    placeholder="例如：絕境戰幻化農、G17 藏寶圖")
            self.add_item(self.custom_name)
        self.title_in = discord.ui.TextInput(
            label="招募標題（會成為貼文標題）", max_length=90, required=d["duty_id"] != CUSTOM,
            default=d["duty_name"] or None, placeholder="例如：M1S 開荒 週二四晚上 缺 D3 H2",
        )
        self.time_in = discord.ui.TextInput(label="活動時間", max_length=100,
                                            placeholder="例如：每週二、四 21:00–24:00；或 10/20（日）21:00")
        self.note = discord.ui.TextInput(
            label="招募說明", style=discord.TextStyle.paragraph, required=False, max_length=1000,
            placeholder="進度、要求、打法（例如：遵循國際主流解法）、注意事項……",
        )
        self.voice = discord.ui.TextInput(label="語音頻道 / 其他備註", required=False, max_length=200,
                                          placeholder="例如：本伺服器「高難語音 1」，需可開麥")
        for item in (self.title_in, self.time_in, self.note, self.voice):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        wizard = self.wizard
        d = dict(wizard.d)
        filled = d.pop("filled")
        if self.custom_name:
            d["duty_name"] = self.custom_name.value.strip()
        d.update(
            title=self.title_in.value.strip() or d["duty_name"],
            time=self.time_in.value.strip(),
            note=self.note.value.strip(),
            voice=self.voice.value.strip(),
        )
        await interaction.response.edit_message(content="⏳ 發佈中……", view=None)
        try:
            thread = await publish(interaction.client, interaction.guild_id, interaction.user.id, d, filled,
                                   image=wizard.image)
        except Exception as e:  # noqa: BLE001 — 任何失敗都回報給使用者，並讓他能重試
            log.exception("發佈招募失敗")
            wizard.touch()
            wizard.render()
            await interaction.edit_original_response(content=f"❌ 發佈失敗：{e}\n\n{wizard.content()}", view=wizard)
            return
        wizard.stop()
        extras = AfterPublishView(wizard.origin, db.get_recruit_by_thread(thread.id))
        await interaction.edit_original_response(content=extras.content(thread), view=extras)


class AfterPublishView(AutoDeleteView):
    """發佈後的選填步驟：不需要就按「完成」或直接略過。"""

    def __init__(self, origin: discord.Interaction, rec: dict):
        super().__init__(origin, idle=180)
        self.rec = rec
        for act, label, emoji in (("poll", "建立出團時間投票", "📅"), ("gear", "登記成員缺裝", "📋"),
                                  ("guide_edit", "設定攻略", "📖")):
            btn = discord.ui.Button(label=label, emoji=emoji, style=discord.ButtonStyle.primary)
            btn.callback = self._open(act)
            self.add_item(btn)
        done = discord.ui.Button(label="完成", emoji="✅", style=discord.ButtonStyle.secondary)
        done.callback = self.on_done
        self.add_item(done)

    @staticmethod
    def content(thread: discord.Thread) -> str:
        return (
            f"✅ 招募已發佈：{thread.jump_url}\n\n"
            "**以下為選填，不需要可以直接按「完成」：**\n"
            "📅 建立出團時間投票：讓團員投票選出團時間\n"
            "📋 登記成員缺裝：之後分配掉落時參考\n"
            "📖 設定攻略：放攻略連結和打法說明，團員隨時可以查看\n\n"
            "之後也可以隨時在招募貼文按「🧭 我的選單」操作。"
        )

    def _open(self, act: str):
        async def callback(interaction: discord.Interaction):
            if act in ("poll", "guide_edit"):
                self.touch(900)  # 填表期間不要刪掉
            await open_tool(interaction, act, self.rec)
        return callback

    async def on_done(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="👍 完成！", view=None)
        self.touch(5)


def _pick_tags(forum: discord.ForumChannel, d: dict) -> list[discord.ForumTag]:
    """論壇裡若有同名標籤（例如「零式」「開荒團」「7.x」）就自動套上。

    .env 的 FORUM_DEFAULT_TAG 有設定時一律加上該標籤；論壇要求「發文必須選標籤」但一個都沒對上時，
    改用預設標籤，沒設定就用論壇的第一個標籤（避免 Discord 拒絕發文）。
    """
    wanted = {
        CATALOG.category_label(d["category"]), CATALOG.sub_label(d["category"], d["sub"]),
        PARTY_TYPE[d["party_type"]], FREQUENCY[d["frequency"]], f"{d['version']}.x",
    }
    tags = [t for t in forum.available_tags if t.name in wanted]
    default = next((t for t in forum.available_tags if t.name == config.FORUM_DEFAULT_TAG), None)
    if default and default not in tags:
        tags.insert(0, default)
    if not tags and forum.flags.require_tag and forum.available_tags:
        tags = [next((t for t in forum.available_tags if not t.moderated), forum.available_tags[0])]
    return tags[:5]


async def get_forum(client: discord.Client) -> discord.ForumChannel:
    """取得招募論壇；找不到時說明具體原因。"""
    cid = config.FORUM_CHANNEL_ID
    forum = client.get_channel(cid)
    if forum is None:
        try:
            forum = await client.fetch_channel(cid)
        except discord.Forbidden:
            raise RuntimeError(f"機器人沒有權限查看頻道 {cid}：請到論壇頻道的「編輯頻道 → 權限」，"
                               "讓機器人（或它的身分組）可以「檢視頻道」") from None
        except discord.NotFound:
            raise RuntimeError(f"頻道 {cid} 不存在，或不在機器人加入的伺服器裡：請重新複製論壇頻道 ID") from None
    if isinstance(forum, discord.Thread):
        raise RuntimeError(f"{cid} 是一篇貼文／討論串的 ID，不是論壇頻道本身：請對左側頻道列表的論壇頻道按右鍵複製 ID")
    if not isinstance(forum, discord.ForumChannel):
        raise RuntimeError(f"頻道 #{forum} 不是論壇頻道（類型：{forum.type}）：請建立「論壇」類型的頻道")
    return forum


async def publish(client: discord.Client, guild_id: int, leader_id: int, d: dict, filled: list[str],
                  image: tuple[str, bytes] | None = None) -> discord.Thread:
    forum = await get_forum(client)
    rid = db.create_recruit(guild_id, leader_id, d, filled)
    # 圖片以附件放在開頭訊息：論壇「圖庫檢視」會拿它當卡片封面
    files = [discord.File(io.BytesIO(image[1]), filename=image[0])] if image else []
    try:
        created = await forum.create_thread(
            name=d["title"][:100], embed=recruit_embed(db.get_recruit(rid)), files=files,
            view=post_view(rid), applied_tags=_pick_tags(forum, d),
        )
    except discord.Forbidden:
        db.delete_recruit(rid)
        need = "檢視頻道、傳送訊息（論壇裡叫「建立貼文」）、在討論串中傳送訊息、嵌入連結、讀取訊息歷史"
        if files:
            need += "、附加檔案"
        raise RuntimeError(
            f"機器人沒有權限在 #{forum.name} 發文。請到該論壇頻道（和它所在的分類）的「編輯頻道 → 權限」，"
            f"讓機器人的身分組開啟：{need}"
        ) from None
    except Exception:
        db.delete_recruit(rid)
        raise
    db.set_recruit_post(rid, created.thread.id, created.message.id)
    # 釘選開頭訊息，按討論串右上角 📌 就能跳回來
    try:
        await created.message.pin()
    except discord.HTTPException:
        log.warning("無法釘選招募 #%s 的開頭訊息（機器人需要「釘選訊息」或「管理訊息」權限）", rid)
    return created.thread


# ---------------------------------------------------------------- 看板

def panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="📖 招募看板使用指南",
        description=(
            "**想找隊友（開團）**\n"
            "1. 按下方「📝 建立招募」\n"
            "2. 依序選擇版本、活動分類、具體副本\n"
            "3. 勾選已經有人的位置，填寫時間與說明\n"
            "4. 機器人會在論壇建立招募貼文\n\n"
            "**想加入隊伍（應徵）**\n"
            "在招募貼文按「🙋 應徵」→ 選擇可擔任的位置 → 填寫職業與經驗。\n"
            "資料只會私訊給團長，團長審核後機器人會通知你。\n\n"
            "**組好隊之後**\n"
            "團長在招募貼文按「🧭 我的選單」管理隊伍；成員按「🧭 我的選單」可退出團隊；所有人都能看「📖 攻略」「📊 缺裝總表」。\n\n"
            "操作面板只有你自己看得到，閒置一分鐘會自動消失。"
        ),
        color=0x5865F2,
    )
    return embed


class PanelView(discord.ui.View):
    """永久按鈕（固定 custom_id），機器人重開後依然有效。"""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="建立招募", emoji="📝", style=discord.ButtonStyle.success, custom_id="rc:panel:create")
    async def create(self, interaction: discord.Interaction, button: discord.ui.Button):
        await start_wizard(interaction)
