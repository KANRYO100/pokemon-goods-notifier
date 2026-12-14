#!/usr/bin/env python3
"""ポケモングッズ新着通知スクリプト

config.yaml に書いたポケモン名で Google ニュースの RSS を検索し、
グッズ関連の新着記事があれば ntfy 経由で iPhone に通知する。
通知済みの記事は state/seen.json に記録して重複通知を防ぐ。

環境変数:
  NTFY_TOPIC   ntfy のトピック名（必須。GitHub Secrets に登録）
  NTFY_SERVER  ntfy サーバー（省略時 https://ntfy.sh）
  TEST_NOTIFY  "true" ならテスト通知を1件送る
  DRY_RUN      "true" なら通知を送らず結果を表示するだけ
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

import feedparser
import requests
import yaml

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "state" / "seen.json"
HEARTBEAT_PATH = ROOT / "state" / "heartbeat.txt"
MAX_SEEN = 5000
USER_AGENT = "pokemon-goods-notifier/1.0 (personal use)"
JST = dt.timezone(dt.timedelta(hours=9))


def env_true(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def load_config() -> dict:
    with CONFIG_PATH.open(encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg["pokemon"] = [str(p).strip() for p in (cfg.get("pokemon") or []) if str(p).strip()]
    cfg["goods_words"] = [str(w).strip() for w in (cfg.get("goods_words") or []) if str(w).strip()]
    cfg.setdefault("goods_filter", True)
    cfg.setdefault("search_days", 2)
    cfg.setdefault("max_notifications_per_run", 8)
    cfg["extra_feeds"] = cfg.get("extra_feeds") or []
    if not cfg["pokemon"]:
        sys.exit("config.yaml の pokemon にポケモン名を1つ以上書いてください。")
    return cfg


def google_news_url(name: str, days: int) -> str:
    q = f'"{name}" when:{int(days)}d'
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q, "hl": "ja", "gl": "JP", "ceid": "JP:ja"}
    )


def build_feeds(cfg: dict) -> list[dict]:
    feeds = [
        {"name": f"Googleニュース「{p}」", "url": google_news_url(p, cfg["search_days"])}
        for p in cfg["pokemon"]
    ]
    for f in cfg["extra_feeds"]:
        if isinstance(f, dict) and f.get("url"):
            feeds.append({"name": f.get("name") or f["url"], "url": f["url"]})
    return feeds


def fetch_feed(url: str):
    """RSS を取得。失敗しても他のフィードは続けるため None を返す。"""
    if not url.startswith(("http://", "https://")):  # テスト用にローカルファイルも読めるようにする
        return feedparser.parse(url)
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
        r.raise_for_status()
        return feedparser.parse(r.content)
    except requests.RequestException as e:
        print(f"[warn] 取得失敗: {url} ({e})", file=sys.stderr)
        return None


TAG_RE = re.compile(r"<[^>]+>")


def plain(text: str) -> str:
    return html.unescape(TAG_RE.sub(" ", text or "")).strip()


def title_key(title: str) -> str:
    """同じ記事が複数の経路で出てきたときの重複判定用キー。
    Googleニュースの見出しは「見出し - サイト名」の形なのでサイト名を落とす。"""
    t = re.sub(r"\s+-\s+[^-]+$", "", title)
    return "t:" + re.sub(r"\s+", "", t)


def match(entry, cfg: dict) -> str | None:
    """条件に合えば該当したポケモン名を返す。"""
    text = plain(entry.get("title", "")) + " " + plain(entry.get("summary", ""))
    hit = next((p for p in cfg["pokemon"] if p in text), None)
    if not hit:
        return None
    if cfg["goods_filter"] and not any(w in text for w in cfg["goods_words"]):
        return None
    return hit


def load_state() -> dict | None:
    if not STATE_PATH.exists():
        return None
    with STATE_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def save_state(seen: dict, feeds: list[str]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if len(seen) > MAX_SEEN:  # 古いものから捨てる
        seen = dict(sorted(seen.items(), key=lambda kv: kv[1])[-MAX_SEEN:])
    with STATE_PATH.open("w", encoding="utf-8") as f:
        json.dump({"feeds": sorted(set(feeds)), "seen": seen}, f,
                  ensure_ascii=False, indent=0, sort_keys=True)


def write_heartbeat() -> None:
    """月に1回だけ内容が変わるファイル。リポジトリに定期的なコミットを残し、
    GitHub が長期間更新のないリポジトリの定期実行を止める仕組みを避ける。"""
    month = dt.datetime.now(JST).strftime("%Y-%m")
    HEARTBEAT_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not HEARTBEAT_PATH.exists() or HEARTBEAT_PATH.read_text().strip() != month:
        HEARTBEAT_PATH.write_text(month + "\n")


def notify(title: str, message: str, click: str | None = None, tags=None, priority: int = 3) -> None:
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    payload = {"topic": topic, "title": title, "message": message, "priority": priority}
    if click:
        payload["click"] = click
    if tags:
        payload["tags"] = tags
    if env_true("DRY_RUN") or not topic:
        print("[dry-run] 通知:", json.dumps(payload, ensure_ascii=False))
        return
    # JSON 形式で送ると日本語のタイトルもそのまま使える
    r = requests.post(server, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, timeout=30)
    r.raise_for_status()
    time.sleep(1)  # 連続送信を少し間引く


def main() -> None:
    cfg = load_config()
    if not os.environ.get("NTFY_TOPIC") and not env_true("DRY_RUN"):
        sys.exit("NTFY_TOPIC が設定されていません（GitHub の Secrets に登録してください）。")

    if env_true("TEST_NOTIFY"):
        notify("テスト通知", f"監視対象: {', '.join(cfg['pokemon'])}\n通知は正常に届いています。",
               tags=["white_check_mark"])

    state = load_state() or {}
    seen: dict = state.get("seen", {})
    known_feeds: set = set(state.get("feeds", []))
    now = int(time.time())

    new_items = []
    started = []      # 今回はじめて監視を始めたフィード
    ok_feeds = 0
    for feed in build_feeds(cfg):
        parsed = fetch_feed(feed["url"])
        if parsed is None:
            continue
        ok_feeds += 1
        is_new_feed = feed["url"] not in known_feeds
        if is_new_feed:
            started.append(feed["name"])
            known_feeds.add(feed["url"])
        for e in parsed.entries:
            eid = "id:" + (e.get("id") or e.get("link") or e.get("title", ""))
            tkey = title_key(plain(e.get("title", "")))
            if eid in seen or tkey in seen:
                continue
            seen[eid] = now
            seen[tkey] = now
            hit = match(e, cfg)
            if hit and not is_new_feed:  # 新しく追加したフィードの既存記事は通知しない
                new_items.append({"pokemon": hit, "title": plain(e.get("title", "")),
                                  "link": e.get("link"), "source": feed["name"]})

    print(f"フィード {ok_feeds} 件を確認、新着の該当記事 {len(new_items)} 件")

    if started:
        # 追加したばかりのフィードは既存記事を既読扱いにし、「開始しました」だけ送る
        notify("グッズ監視を開始しました",
               "対象: " + "、".join(started) + "\n今ある記事は既読扱いにしました。"
               "\n次回以降、新しい記事が見つかると通知します。",
               tags=["eyes"])
    limit = int(cfg["max_notifications_per_run"])
    for item in new_items[:limit]:
        notify(f"【{item['pokemon']}】グッズ情報", item["title"], click=item["link"],
               tags=["shopping"], priority=4)
    rest = new_items[limit:]
    if rest:
        notify("ほかにも新着があります",
               f"{len(rest)} 件:\n" + "\n".join("・" + i["title"] for i in rest[:15]),
               tags=["shopping"])

    save_state(seen, list(known_feeds))
    write_heartbeat()


if __name__ == "__main__":
    main()
