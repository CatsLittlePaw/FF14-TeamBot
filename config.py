"""從 .env 讀取設定。"""
import os

from dotenv import load_dotenv

load_dotenv()

TOKEN = os.environ["DISCORD_TOKEN"]
# 填了就只同步到這個伺服器（指令立即生效）；留空則全域同步（可能要等最多 1 小時）
GUILD_ID = int(os.getenv("GUILD_ID") or 0) or None
# 招募貼文要發到的「論壇頻道」ID
FORUM_CHANNEL_ID = int(os.environ["FORUM_CHANNEL_ID"])
# 招募貼文一律加上的論壇標籤名稱（選填，例如「副本」）；論壇要求必選標籤時特別有用
FORUM_DEFAULT_TAG = (os.getenv("FORUM_DEFAULT_TAG") or "").strip()
# 只有自己看得到的面板，最後一次操作後幾秒自動刪除
PANEL_IDLE_SECONDS = int(os.getenv("PANEL_IDLE_SECONDS") or 60)
