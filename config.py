"""從 .env 讀取設定。"""
import os

from dotenv import load_dotenv

load_dotenv()

TOKEN = os.environ["DISCORD_TOKEN"]
# 填了就只同步到這個伺服器（指令立即生效）；留空則全域同步（可能要等最多 1 小時）
GUILD_ID = int(os.getenv("GUILD_ID") or 0) or None
# 招募貼文要發到的「論壇頻道」ID
FORUM_CHANNEL_ID = int(os.environ["FORUM_CHANNEL_ID"])
# 只有自己看得到的面板，最後一次操作後幾秒自動刪除
PANEL_IDLE_SECONDS = int(os.getenv("PANEL_IDLE_SECONDS") or 60)
