"""副本資料：讀取 data/duties.json，提供分類篩選與名稱／簡稱搜尋。"""
import json
import unicodedata
from dataclasses import dataclass
from pathlib import Path

CUSTOM = "__custom__"  # 「其他／自行輸入」選項


@dataclass(frozen=True)
class Duty:
    id: str
    name: str
    version: str
    category: str
    sub: str
    size: int
    aliases: tuple[str, ...] = ()


def _norm(s: str) -> str:
    # 全形轉半形、忽略大小寫與空白，讓「ｍ１ｓ」「M1S」「m 1 s」都搜得到
    return unicodedata.normalize("NFKC", s).lower().replace(" ", "")


class Catalog:
    def __init__(self, path: Path):
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.versions: dict[str, str] = {v["id"]: v["label"] for v in raw["versions"]}
        self.categories: dict[str, dict] = {c["id"]: c for c in raw["categories"]}
        self._subs = {(c["id"], s["id"]): s for c in raw["categories"] for s in c["subs"]}
        self.duties: list[Duty] = []
        for i, d in enumerate(raw["duties"]):
            sub = self._subs[(d["category"], d["sub"])]
            self.duties.append(Duty(
                id=d.get("id", f"d{i}"), name=d["name"], version=d["version"],
                category=d["category"], sub=d["sub"], size=d.get("size", sub["size"]),
                aliases=tuple(d.get("aliases", [])),
            ))
        self._by_id = {d.id: d for d in self.duties}

    def get(self, duty_id: str) -> Duty | None:
        return self._by_id.get(duty_id)

    def version_label(self, vid: str | None) -> str:
        return self.versions.get(vid, vid or "—")

    def category_label(self, cid: str | None) -> str:
        return self.categories.get(cid, {}).get("label", cid or "—")

    def sub_label(self, cid: str | None, sid: str | None) -> str:
        return self._subs.get((cid, sid), {}).get("label", sid or "—")

    def sub_size(self, cid: str, sid: str) -> int:
        return self._subs.get((cid, sid), {}).get("size", 8)

    def filter(self, version: str, category: str, sub: str) -> list[Duty]:
        return [d for d in self.duties if d.version == version and d.category == category and d.sub == sub]

    def search(self, query: str, prefer_version: str | None = None) -> list[Duty]:
        q = _norm(query)
        hits = [d for d in self.duties if q in _norm(d.name) or any(q in _norm(a) for a in d.aliases)]
        # 目前選的版本排前面
        return sorted(hits, key=lambda d: d.version != prefer_version)


CATALOG = Catalog(Path(__file__).with_name("data") / "duties.json")
