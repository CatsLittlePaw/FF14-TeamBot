"""攻略：團長在招募貼文設定攻略連結與打法說明（選填），所有人隨時按「📖 攻略」查看。

攻略存在招募資料 data["guides"]（[{title, url}]）與 data["guide_note"]，
設定後連結也會顯示在招募卡片上，可直接點開。
"""
import re

import discord

import db
from common import AutoDeleteView, announce, is_manager

MAX_GUIDES = 5  # 連結按鈕一排最多 5 個
URL_RE = re.compile(r"https?://\S+")


def parse_guides(text: str) -> tuple[list[dict], list[str]]:
    """一行一個連結；網址前後的文字當作說明，例如「零式攻略 | https://...」。回傳 (攻略, 格式錯誤的行)。"""
    guides, bad = [], []
    for line in (s.strip() for s in text.splitlines()):
        if not line:
            continue
        m = URL_RE.search(line)
        if not m:
            bad.append(line)
            continue
        title = (line[:m.start()] + line[m.end():]).strip(" |｜:：-–—\t") or f"攻略 {len(guides) + 1}"
        guides.append({"title": title[:80], "url": m.group(0)[:512]})
    return guides, bad


def guide_embed(rec: dict) -> discord.Embed:
    d = rec["data"]
    guides, note = d.get("guides") or [], d.get("guide_note") or ""
    embed = discord.Embed(title=f"📖 攻略｜{d['title']}", color=0xE6A23C)
    if not guides and not note:
        embed.description = "團長還沒有設定攻略。"
        return embed
    if guides:
        embed.add_field(name="攻略連結", value="\n".join(f"・[{g['title']}]({g['url']})" for g in guides)[:1024],
                        inline=False)
    if note:
        embed.add_field(name="打法說明", value=note[:1024], inline=False)
    return embed


class GuideView(AutoDeleteView):
    """查看攻略（所有人）；團長多一個「設定攻略」按鈕。"""

    def __init__(self, origin: discord.Interaction, rec: dict):
        super().__init__(origin, idle=300)
        self.rec = rec
        self.can_edit = is_manager(origin.user, rec)
        self.render()

    def render(self) -> None:
        self.clear_items()
        for g in (self.rec["data"].get("guides") or [])[:MAX_GUIDES]:
            self.add_item(discord.ui.Button(label=g["title"][:80], url=g["url"], emoji="🔗", row=0))
        if self.can_edit:
            edit = discord.ui.Button(label="設定攻略", emoji="✏️", style=discord.ButtonStyle.primary, row=1)
            edit.callback = self.on_edit
            self.add_item(edit)

    async def on_edit(self, interaction: discord.Interaction):
        await self.open_modal(interaction, GuideModal(db.get_recruit(self.rec["id"]), self))


class GuideModal(discord.ui.Modal):
    def __init__(self, rec: dict, view: GuideView | None = None):
        super().__init__(title="設定攻略（全部留空＝清除）", timeout=900)
        self.rec, self.view_ref = rec, view
        d = rec["data"]
        current = "\n".join(f"{g['title']} | {g['url']}" for g in d.get("guides") or [])
        self.links = discord.ui.TextInput(
            label=f"攻略連結（一行一個，最多 {MAX_GUIDES} 個）", style=discord.TextStyle.paragraph, required=False,
            max_length=2000, default=current or None,
            placeholder="零式攻略影片 | https://www.youtube.com/...\n機制圖 | https://...",
        )
        self.note = discord.ui.TextInput(
            label="打法說明（選填）", style=discord.TextStyle.paragraph, required=False, max_length=1000,
            default=d.get("guide_note") or None, placeholder="例如：採用國際主流解法，P2 分攤站位見機制圖",
        )
        self.add_item(self.links)
        self.add_item(self.note)

    async def on_submit(self, interaction: discord.Interaction):
        from ui_apply import refresh_post  # 避免循環匯入
        guides, bad = parse_guides(self.links.value)
        if bad or len(guides) > MAX_GUIDES:
            msg = (f"⚠️ 以下內容找不到網址（需以 http:// 或 https:// 開頭）：\n" + "\n".join(f"・{b}" for b in bad)
                   if bad else f"⚠️ 最多 {MAX_GUIDES} 個連結，目前有 {len(guides)} 個。")
            return await interaction.response.send_message(msg + "\n請重新按「✏️ 設定攻略」修改。", ephemeral=True)

        rec = db.get_recruit(self.rec["id"])
        rec["data"]["guides"] = guides
        rec["data"]["guide_note"] = self.note.value.strip()
        db.update_recruit_data(rec["id"], rec["data"])

        if self.view_ref:
            self.view_ref.rec = rec
            self.view_ref.render()
            self.view_ref.touch()
            await interaction.response.edit_message(content="✅ 攻略已更新。", embed=guide_embed(rec),
                                                    view=self.view_ref)
        else:
            await interaction.response.send_message("✅ 攻略已設定。之後可以在招募貼文按「📖 攻略」查看或修改。",
                                                    embed=guide_embed(rec), ephemeral=True)
        await refresh_post(interaction.client, rec)

        # 通知團員（團長自己除外）
        cleared = not guides and not rec["data"]["guide_note"]
        members = [u for u in db.accepted_user_ids(rec["id"]) if u != interaction.user.id]
        await announce(
            interaction.client, rec["thread_id"],
            (f"📖 團長 {interaction.user.display_name} 清除了攻略。" if cleared else
             f"📖 團長 {interaction.user.display_name} 更新了攻略，按貼文上的「📖 攻略」或招募卡片上的連結查看。")
            + ("\n" + " ".join(f"<@{u}>" for u in members) if members else ""),
            ping=members,
        )
