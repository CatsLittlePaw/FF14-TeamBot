"""缺裝總表與掉落分配。

入口都在招募貼文的按鈕上：
- 📋 缺裝登記：團長幫成員登記主職位／副職位還缺哪些部位
- 🎁 掉落分配：每次選 1 件掉落＋1 位成員，按「記錄分配」後總表立刻刷新
- 📊 缺裝總表：查看目前的總表

總表以招募貼文（討論串）為單位，一團一張表。
"""
import discord

import db
from common import AutoDeleteView, announce

ITEMS = [
    ("weapon", "武器"), ("head", "頭"), ("body", "身"), ("hands", "手"), ("legs", "腿"), ("feet", "腳"),
    ("ears", "耳"), ("neck", "頸"), ("wrist", "腕"), ("ring", "戒指"),
    ("twine", "防具強化素材"), ("glaze", "飾品強化素材"), ("solvent", "武器強化素材"),
]
ITEM_LABEL = dict(ITEMS)
SETS = {"main": "主職位", "alt": "副職位"}


def _items(keys: list[str]) -> str:
    return "、".join(ITEM_LABEL.get(k, k) for k in sorted(keys, key=list(ITEM_LABEL).index))


def _member_line(g: dict, gear_set: str) -> str:
    tag = g[f"{gear_set}_tag"]
    need, got = g[f"{gear_set}_need"], g[f"{gear_set}_got"]
    head = f"<@{g['user_id']}>" + (f"｜`{tag}`" if tag else "")
    return f"{head}\n需求：{_items(need) or '（無）'}" + (f"｜已取得：✅{_items(got)}" if got else "")


def add_table_fields(embed: discord.Embed, members: list[dict], gear_set: str) -> None:
    """把總表加到 embed；太長就拆成多個欄位（每欄上限 1024 字）。"""
    name = f"缺裝總表｜{SETS[gear_set]}"
    if not members:
        embed.add_field(name=name, value="還沒有人登記。請團長在「🧭 我的選單」→「📋 缺裝登記」幫成員登記。", inline=False)
        return
    chunk = ""
    for line in (_member_line(g, gear_set) for g in members):
        if len(chunk) + len(line) + 2 > 1024:
            embed.add_field(name=name, value=chunk, inline=False)
            name, chunk = "​", ""
        chunk += ("\n\n" if chunk else "") + line
    embed.add_field(name=name, value=chunk, inline=False)


def team_ids(channel_id: int) -> list[int]:
    """這團的成員：團長＋已接受的應徵者＋缺裝總表上的人（不重複）。"""
    rec = db.get_recruit_by_thread(channel_id)
    ids = [rec["leader_id"], *db.accepted_user_ids(rec["id"])] if rec else []
    ids += [g["user_id"] for g in db.list_gear(channel_id)]
    return list(dict.fromkeys(ids))


def _mentions(ids: list[int]) -> str:
    return " ".join(f"<@{u}>" for u in ids)


def _blank_gear(channel_id: int, user: discord.abc.User) -> dict:
    return {"channel_id": channel_id, "user_id": user.id, "name": user.display_name, "main_tag": "", "alt_tag": "",
            "main_need": [], "alt_need": [], "main_got": [], "alt_got": []}


# ---------------------------------------------------------------- 缺裝登記

class GearRegisterView(AutoDeleteView):
    def __init__(self, origin: discord.Interaction, channel_id: int):
        super().__init__(origin, idle=180)
        self.channel_id = channel_id
        self.client, self.leader = origin.client, origin.user
        self.changed: set[int] = set()  # 這次有改到的成員，結束時通知他們
        self.gear_set = "main"
        self._load(origin.user)  # 預設先登記團長自己
        self.render()

    def _load(self, user: discord.abc.User) -> None:
        self.gear = db.get_gear(self.channel_id, user.id) or _blank_gear(self.channel_id, user)
        self.gear["name"] = user.display_name

    def content(self) -> str:
        g = self.gear
        return (
            "團長在這裡幫成員登記缺裝：先在最下面選成員，再勾選他**還缺**的部位，選完就會自動儲存。\n"
            "上方按鈕切換主職位／副職位。登記完按「📢 完成並通知」，會在貼文通知被登記的成員"
            "（沒按的話，面板關閉時也會自動通知）。\n\n"
            f"**目前登記：{g['name']}**\n"
            + _member_line(g, "main").replace("需求", "主職位需求") + "\n"
            + (f"副職位 `{g['alt_tag']}` " if g["alt_tag"] else "副職位 ")
            + f"需求：{_items(g['alt_need']) or '（無）'}"
        )

    def render(self) -> None:
        self.clear_items()
        member_sel = discord.ui.UserSelect(
            placeholder=f"選擇要登記的成員（目前：{self.gear['name']}）"[:150], row=2,
            default_values=[discord.Object(self.gear["user_id"])],
        )

        async def on_member(interaction: discord.Interaction):
            user = member_sel.values[0]
            if user.bot:
                return await interaction.response.send_message("不能登記機器人。", ephemeral=True)
            self._load(user)
            await self.refresh(interaction)
        member_sel.callback = on_member
        self.add_item(member_sel)

        for key, label in SETS.items():
            btn = discord.ui.Button(label=label, row=0, style=discord.ButtonStyle.success if key == self.gear_set
                                    else discord.ButtonStyle.secondary)
            btn.callback = self._switch(key)
            self.add_item(btn)
        tag_btn = discord.ui.Button(label="設定職業／位置", emoji="🏷️", row=0)
        tag_btn.callback = self.on_tag
        self.add_item(tag_btn)
        finish = discord.ui.Button(label="完成並通知", emoji="📢", style=discord.ButtonStyle.primary, row=0,
                                   disabled=not self.changed)
        finish.callback = self.on_finish
        self.add_item(finish)

        need = self.gear[f"{self.gear_set}_need"]
        sel = discord.ui.Select(
            placeholder=f"{SETS[self.gear_set]}還缺的部位（可複選，全部取消＝都不缺）", row=1,
            min_values=0, max_values=len(ITEMS),
            options=[discord.SelectOption(label=label, value=k, default=k in need) for k, label in ITEMS],
        )

        async def on_pick(interaction: discord.Interaction):
            g = self.gear
            g[f"{self.gear_set}_need"] = list(sel.values)
            # 又標成「缺」的部位，就從已取得移除
            g[f"{self.gear_set}_got"] = [k for k in g[f"{self.gear_set}_got"] if k not in sel.values]
            db.save_gear(g)
            self.changed.add(g["user_id"])
            await self.refresh(interaction)
        sel.callback = on_pick
        self.add_item(sel)

    def _switch(self, key: str):
        async def callback(interaction: discord.Interaction):
            self.gear_set = key
            await self.refresh(interaction)
        return callback

    async def refresh(self, interaction: discord.Interaction) -> None:
        self.render()
        await interaction.response.edit_message(content=self.content(), view=self,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def on_tag(self, interaction: discord.Interaction):
        await self.open_modal(interaction, GearTagModal(self))

    async def on_finish(self, interaction: discord.Interaction):
        n = len(self.changed)
        self.stop()
        await interaction.response.edit_message(content=f"✅ 已完成登記，並在貼文通知 {n} 位成員。", view=None)
        await self._notify()
        self.touch(5)

    async def on_expire(self) -> None:
        await self._notify()

    async def _notify(self) -> None:
        if not self.changed:
            return
        ids, self.changed = sorted(self.changed), set()
        lines = []
        for uid in ids:
            g = db.get_gear(self.channel_id, uid)
            line = f"・<@{uid}>：主職位需求 {_items(g['main_need']) or '無'}"
            if g["alt_need"]:
                line += f"｜副職位需求 {_items(g['alt_need'])}"
            lines.append(line)
        await announce(
            self.client, self.channel_id,
            f"📋 團長 {self.leader.display_name} 更新了缺裝登記：\n" + "\n".join(lines),
            ping=[u for u in ids if u != self.leader.id], embed=table_embed(self.channel_id),
        )


class GearTagModal(discord.ui.Modal):
    def __init__(self, view: GearRegisterView):
        super().__init__(title=f"設定職業／位置：{view.gear['name']}"[:45], timeout=900)
        self.view_ref = view
        self.main = discord.ui.TextInput(label="主職位", required=False, max_length=20,
                                         default=view.gear["main_tag"] or None, placeholder="例如：MT 戰士")
        self.alt = discord.ui.TextInput(label="副職位", required=False, max_length=20,
                                        default=view.gear["alt_tag"] or None, placeholder="例如：ST 絕槍")
        self.add_item(self.main)
        self.add_item(self.alt)

    async def on_submit(self, interaction: discord.Interaction):
        g = self.view_ref.gear
        g.update(main_tag=self.main.value.strip(), alt_tag=self.alt.value.strip())
        db.save_gear(g)
        self.view_ref.changed.add(g["user_id"])
        self.view_ref.touch()
        await self.view_ref.refresh(interaction)


# ---------------------------------------------------------------- 掉落分配
# 權限檢查在 ui_apply.open_tool（只有團長能開啟）


class LootView(AutoDeleteView):
    def __init__(self, origin: discord.Interaction, channel_id: int):
        super().__init__(origin, idle=600)  # 分配通常要邊打邊記，給 10 分鐘
        self.channel_id = channel_id
        self.client, self.leader = origin.client, origin.user
        self.gear_set = "main"
        self.item: str | None = None
        self.target: int | None = None
        self.last_done: str | None = None
        self.session: list[tuple[str, str, int]] = []  # 這次記錄的 (部位, 主/副, 成員)，結束時彙整公告
        self.ended = False
        self.render()

    async def announce_start(self) -> None:
        ids = [u for u in team_ids(self.channel_id) if u != self.leader.id]
        await announce(
            self.client, self.channel_id,
            f"🎁 團長 {self.leader.display_name} 開始分配今天的掉落！每件分配會即時公告在這裡。\n{_mentions(ids)}",
            ping=ids,
        )

    async def _announce_end(self) -> None:
        if self.ended:
            return
        self.ended = True
        ids = [u for u in team_ids(self.channel_id) if u != self.leader.id]
        if self.session:
            lines = "\n".join(f"・{ITEM_LABEL[i]} → <@{u}>（{SETS[s]}）" for i, s, u in self.session)
        else:
            lines, ids = "本次沒有記錄任何分配。", []  # 沒分到東西就不再 @ 大家
        await announce(
            self.client, self.channel_id,
            f"🏁 今天的掉落分配結束（共 {len(self.session)} 件）：\n{lines}\n{_mentions(ids)}",
            ping=ids, embed=table_embed(self.channel_id),
        )

    async def on_expire(self) -> None:
        await self._announce_end()

    async def on_finish(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content=f"🏁 已結束分配（共 {len(self.session)} 件），並在貼文公告結果。",
                                                embed=None, view=None)
        await self._announce_end()
        self.touch(5)

    def embed(self) -> discord.Embed:
        members = db.list_gear(self.channel_id)
        s = SETS[self.gear_set]
        embed = discord.Embed(
            title=f"🎁 掉落分配｜缺裝總表（{s}）",
            description="看著缺裝總表分配今日掉落。\n每次選 1 件掉落與 1 位成員，按「記錄分配」後，"
                        "總表會立刻刷新；下一件請直接繼續選。",
            color=0xB48EAD,
        )
        add_table_fields(embed, members, self.gear_set)
        embed.add_field(
            name="目前要記錄的這一件",
            value=f"掉落項目：{ITEM_LABEL.get(self.item, '尚未選擇')}\n哪套需求：{s}\n"
                  f"分配對象：{f'<@{self.target}>' if self.target else '尚未選擇'}",
            inline=False,
        )
        if self.item:
            who = [g for g in members if self.item in g[f"{self.gear_set}_need"]]
            embed.add_field(
                name=f"目前缺「{ITEM_LABEL[self.item]}」的人",
                value=" ".join(f"<@{g['user_id']}>" for g in who) or "目前沒有人登記這個項目的需求；仍可分配給已登記團員。",
                inline=False,
            )
        if self.last_done:
            embed.add_field(name="剛剛已完成", value=self.last_done, inline=False)
        embed.set_footer(text="每次記錄 1 件；全部分完請按「🏁 結束分配」公告結果（閒置 10 分鐘也會自動結束）。")
        return embed

    def render(self) -> None:
        self.clear_items()
        members = db.list_gear(self.channel_id)

        item_sel = discord.ui.Select(
            placeholder="選擇掉落項目", row=0,
            options=[discord.SelectOption(label=label, value=k, default=k == self.item) for k, label in ITEMS],
        )

        async def pick_item(interaction):
            self.item = item_sel.values[0]
            await self.refresh(interaction)
        item_sel.callback = pick_item
        self.add_item(item_sel)

        # 需要這件的人排前面
        need_key = f"{self.gear_set}_need"
        ordered = sorted(members, key=lambda g: self.item not in g[need_key])[:25]
        options = []
        for g in ordered:
            tag = g[f"{self.gear_set}_tag"]
            needs = self.item in g[need_key]
            options.append(discord.SelectOption(
                label=(g["name"] + (f"｜{tag}" if tag else ""))[:100], value=str(g["user_id"]),
                description="需要這件" if needs else None, emoji="⭐" if needs else None,
                default=g["user_id"] == self.target,
            ))
        target_sel = discord.ui.Select(
            placeholder="選擇要分配給誰" if options else "還沒有人登記缺裝（請先用團長選單的「📋 缺裝登記」）", row=1,
            options=options or [discord.SelectOption(label="（無）", value="0")], disabled=not options,
        )

        async def pick_target(interaction):
            self.target = int(target_sel.values[0])
            await self.refresh(interaction)
        target_sel.callback = pick_target
        self.add_item(target_sel)

        for key, label in SETS.items():
            btn = discord.ui.Button(label=label, row=2, style=discord.ButtonStyle.success if key == self.gear_set
                                    else discord.ButtonStyle.secondary)
            btn.callback = self._switch(key)
            self.add_item(btn)
        record = discord.ui.Button(label="記錄分配", emoji="✅", style=discord.ButtonStyle.primary, row=2,
                                   disabled=not (self.item and self.target))
        record.callback = self.on_record
        self.add_item(record)
        finish = discord.ui.Button(label="結束分配", emoji="🏁", style=discord.ButtonStyle.danger, row=2)
        finish.callback = self.on_finish
        self.add_item(finish)

    def _switch(self, key: str):
        async def callback(interaction: discord.Interaction):
            self.gear_set, self.target = key, None
            await self.refresh(interaction)
        return callback

    async def refresh(self, interaction: discord.Interaction) -> None:
        self.render()
        await interaction.response.edit_message(content=None, embed=self.embed(), view=self)

    async def on_record(self, interaction: discord.Interaction):
        g = db.get_gear(self.channel_id, self.target)
        if g is None:
            self.target = None
            return await self.refresh(interaction)
        need, got = f"{self.gear_set}_need", f"{self.gear_set}_got"
        if self.item in g[need]:
            g[need].remove(self.item)
        if self.item not in g[got]:
            g[got].append(self.item)
        db.save_gear(g)
        db.log_loot(self.channel_id, self.item, self.gear_set, self.target, interaction.user.id)
        self.session.append((self.item, self.gear_set, self.target))
        self.last_done = f"✅ {ITEM_LABEL[self.item]} → <@{self.target}>（{SETS[self.gear_set]}）。請繼續選下一件掉落。"
        target, item, gear_set = self.target, self.item, self.gear_set
        self.target = None
        await self.refresh(interaction)
        # 在招募貼文公開記錄，並 @ 拿到的人
        left = _items(g[need]) or "已全部取得 🎉"
        await announce(
            interaction.client, self.channel_id,
            f"🎁 掉落分配：**{ITEM_LABEL[item]}** → <@{target}>（{SETS[gear_set]}）\n"
            f"　{SETS[gear_set]}剩餘需求：{left}　｜　記錄者：{interaction.user.display_name}",
            ping=[target],
        )


class TablePublishView(AutoDeleteView):
    """團長看缺裝總表時多一個按鈕：公開到貼文並通知成員。"""

    def __init__(self, origin: discord.Interaction, channel_id: int):
        super().__init__(origin)
        self.channel_id = channel_id
        btn = discord.ui.Button(label="公開到貼文並通知成員", emoji="📢", style=discord.ButtonStyle.primary)
        btn.callback = self.on_publish
        self.add_item(btn)

    async def on_publish(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="✅ 已公開到貼文並通知成員。", embed=None, view=None)
        await publish_table(interaction.client, self.channel_id, interaction.user)
        self.touch(5)


async def publish_table(client: discord.Client, channel_id: int, leader: discord.abc.User) -> None:
    """把缺裝總表公開到貼文，並 @ 全團（團長自己除外）。"""
    ids = [u for u in team_ids(channel_id) if u != leader.id]
    await announce(
        client, channel_id,
        f"📊 團長 {leader.display_name} 公布了目前的缺裝總表：\n{_mentions(ids)}",
        ping=ids, embed=table_embed(channel_id),
    )


def table_embed(channel_id: int) -> discord.Embed:
    members = db.list_gear(channel_id)
    embed = discord.Embed(title="📋 缺裝總表", color=0xB48EAD)
    add_table_fields(embed, members, "main")
    if any(g["alt_tag"] or g["alt_need"] or g["alt_got"] for g in members):
        add_table_fields(embed, [g for g in members if g["alt_tag"] or g["alt_need"] or g["alt_got"]], "alt")
    embed.set_footer(text="缺裝由團長在「🧭 我的選單」→「📋 缺裝登記」更新")
    return embed
