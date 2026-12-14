#!/usr/bin/env python3
"""ポケモンカードの価格・入荷通知スクリプト

cards.yaml に書いたカードを各ショップの通販サイトで探し、
「在庫あり」かつ「設定金額未満」かつ「対象の状態」の商品が見つかったら
ntfy 経由で iPhone に通知する（通知の仕組みは check.py と共通）。

同じ商品・同じ状態は、値段がさらに下がったとき、または一度在庫切れになって
再入荷したときだけ再通知する。記録は state/cards.json に保存する。

環境変数（check.py と同じ）:
  NTFY_TOPIC   ntfy のトピック名（GitHub Secrets）
  TEST_NOTIFY  "true" ならテスト通知を1件送る
  DRY_RUN      "true" なら通知を送らず結果を表示するだけ
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.robotparser
from pathlib import Path

import requests
import yaml
from bs4 import BeautifulSoup

from check import env_true, notify, write_heartbeat

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "cards.yaml"
STATE_PATH = ROOT / "state" / "cards.json"
USER_AGENT = "pokemon-card-price-notifier/1.0 (personal use; 1 request every few seconds)"
REQUEST_INTERVAL = 3.0  # 同じ実行の中でのリクエスト間隔（秒）
MAX_NOTIFICATIONS = 8

SHOP_NAMES = {
    "hareruya2": "晴れる屋2",
    "torecacamp": "トレカキャンプ",
    "fumotcg": "ふもっふトレカ",
    "clabo": "カードラボ",
    "toretoku": "トレトク",
}
SHOPIFY_BASES = {
    "hareruya2": "https://www.hareruya2.com",
    "torecacamp": "https://torecacamp-pokemon.com",
    "fumotcg": "https://www.fumotcg.com",
}

# ---------------------------------------------------------------- 通信


class Fetcher:
    """robots.txt を守り、間隔をあけて取得する。"""

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.last = 0.0

    def _wait(self) -> None:
        gap = time.time() - self.last
        if gap < REQUEST_INTERVAL:
            time.sleep(REQUEST_INTERVAL - gap)
        self.last = time.time()

    def allowed(self, url: str) -> bool:
        p = urllib.parse.urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                self._wait()
                r = self.session.get(origin + "/robots.txt", timeout=30)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                else:  # robots.txt が無い（404 等）なら制限なし
                    rp.parse([])
                self.robots[origin] = rp
            except requests.RequestException:
                self.robots[origin] = None  # 取れなければ制限なし扱い
        rp = self.robots[origin]
        return rp is None or rp.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> requests.Response:
        if not self.allowed(url):
            raise PermissionError(f"robots.txt で取得が許可されていません: {url}")
        self._wait()
        r = self.session.get(url, timeout=30)
        r.raise_for_status()
        return r


# ---------------------------------------------------------------- 文字列の整形

_Z2H = str.maketrans("ＡＢＣＤＳ＋－−ー／（）　", "ABCDS+---/() ")
COND_RE = re.compile(r"^(S|A\+|A-|A|B\+|B-|B|C|D)$")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def norm_rank(text: str) -> str | None:
    """「【状態B+】」「A-」「状態Ａ－」などを "B+" / "A-" の形にそろえる。"""
    t = (text or "").translate(_Z2H)
    t = re.sub(r"[【】〔〕\[\]()]|状態|\s", "", t)
    return t if COND_RE.match(t) else None


TITLE_COND_RE = re.compile(r"[【〔\[]\s*状態\s*([ＡＢＣＤＳABCDS][+\-＋－−ー]?)\s*[】〕\]]")


def rank_from_title(title: str) -> str | None:
    m = TITLE_COND_RE.search(title or "")
    return norm_rank(m.group(1)) if m else None


def number_pattern(number: str) -> re.Pattern:
    a, b = number.split("/")
    return re.compile(rf"(?<!\d){re.escape(a)}\s*[/／]\s*{re.escape(b)}(?!\d)")


def yen(text: str) -> int | None:
    m = re.search(r"\d[\d,]*", text or "")
    return int(m.group().replace(",", "")) if m else None


def item(shop, title, rank, label, price, in_stock, url) -> dict:
    return {"shop": shop, "title": clean(title), "rank": rank, "label": label or rank or "不明",
            "price": price, "in_stock": bool(in_stock), "url": url}


# ---------------------------------------------------------------- ショップ別の取得

def scrape_shopify(f: Fetcher, shop: str, cfg: dict) -> list[dict]:
    """Shopify のショップ（晴れる屋2・トレカキャンプ・ふもっふトレカ）。
    サイト内検索で候補を探し、商品ごとの /products/xxx.js で状態別の価格と在庫を読む。"""
    base = SHOPIFY_BASES[shop]
    num_re = number_pattern(cfg["card"]["number"])
    q = f'{cfg["card"]["search_word"]} {cfg["card"]["number"]}'
    html = f.get(f"{base}/search?" + urllib.parse.urlencode({"q": q, "type": "product"})).text

    texts: dict[str, str] = {}
    for m in re.finditer(r'<a[^>]+href="(/products/[^"?#]+)[^"]*"[^>]*>(.*?)</a>', html, re.S):
        texts[m.group(1)] = texts.get(m.group(1), "") + " " + clean(re.sub(r"<[^>]+>", " ", m.group(2)))
    handles = [h for h, t in texts.items() if num_re.search(t)]

    out = []
    for h in handles[:15]:
        data = f.get(f"{base}{h}.js").json()
        title = data.get("title", "")
        if not num_re.search(title):
            continue
        title_rank = rank_from_title(title)
        for v in data.get("variants", []):
            vt = v.get("title") or ""
            rank = norm_rank(vt) if vt != "Default Title" else None
            rank = rank or title_rank or "A"  # 状態の表記が無い商品は各店とも状態A扱い
            price = int(v.get("price", 0)) // 100  # Shopify の価格は 1/100 単位
            out.append(item(shop, title, rank, rank, price, v.get("available"), f"{base}{h}"))
    return out


def scrape_clabo(f: Fetcher, cfg: dict) -> list[dict]:
    """カードラボ。キーワード検索の一覧から商品名・価格・在庫を読む。"""
    base = "https://www.c-labo-online.jp"
    num_re = number_pattern(cfg["card"]["number"])
    html = f.get(f"{base}/product-list?" + urllib.parse.urlencode({"keyword": cfg["card"]["search_word"]})).text
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.select("li.list_item_cell"):
        name_el = li.select_one(".goods_name")
        link = li.select_one("a[href*='/product/']")
        if not name_el or not link:
            continue
        name = clean(name_el.get_text(" "))
        if not num_re.search(name):
            continue
        price_el = li.select_one(".selling_price .figure") or li.select_one(".selling_price")
        text = clean(li.get_text(" "))
        stock = re.search(r"在庫数\s*(\d+)", text)
        if "プレイ用" in name:
            rank, label = "プレイ用", "プレイ用特価品"
        elif "キズ" in name or "傷" in name:
            rank, label = "キズあり", "キズあり特価品"
        else:
            rank, label = rank_from_title(name) or "A", "中古良品"
        out.append(item("clabo", name, rank, label, yen(price_el.get_text() if price_el else ""),
                        bool(stock and int(stock.group(1)) > 0), link["href"]))
    return out


def scrape_toretoku(f: Fetcher, cfg: dict) -> list[dict]:
    """トレトク。ポケカの検索一覧（在庫のある商品だけが表示される）から読む。"""
    base = "https://www.toretoku.jp"
    num_re = number_pattern(cfg["card"]["number"])
    html = f.get(f"{base}/item?" + urllib.parse.urlencode({"kw": cfg["card"]["search_word"], "genre": 5})).text
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select("div.cardInfo"):
        model = clean(card.select_one(".modelNumber").get_text()) if card.select_one(".modelNumber") else ""
        if not num_re.search(model):
            continue
        name = clean(card.select_one(".name").get_text()) if card.select_one(".name") else ""
        rank_el = card.select_one(".rankIcon")
        price_el = card.select_one(".price")
        price_text = price_el.get_text(" ") if price_el else ""
        if rank_el:
            price_text = price_text.replace(rank_el.get_text(), "", 1)
        stock = re.search(r"在庫数\s*[:：]\s*(\d+)", card.get_text(" "))
        link = card.select_one("a[href*='/item/details/']")
        rank = norm_rank(rank_el.get_text()) if rank_el else None
        out.append(item("toretoku", f"{name} {model}", rank or "不明", rank, yen(price_text),
                        bool(stock and int(stock.group(1)) > 0), link["href"] if link else base))
    return out


def scrape(f: Fetcher, shop: str, cfg: dict) -> list[dict]:
    if shop in SHOPIFY_BASES:
        return scrape_shopify(f, shop, cfg)
    if shop == "clabo":
        return scrape_clabo(f, cfg)
    if shop == "toretoku":
        return scrape_toretoku(f, cfg)
    raise ValueError(f"未対応のショップ: {shop}")


# ---------------------------------------------------------------- 判定と通知

def load_config() -> dict:
    with CONFIG_PATH.open(encoding="utf-8") as fp:
        cfg = yaml.safe_load(fp) or {}
    cfg["allowed_conditions"] = [str(c) for c in cfg.get("allowed_conditions") or []]
    cfg["exclude_words"] = [str(w) for w in cfg.get("exclude_words") or []]
    cfg.setdefault("fail_alert_after", 6)
    return cfg


def qualifies(it: dict, cfg: dict) -> bool:
    if any(w.lower() in it["title"].lower() for w in cfg["exclude_words"]):
        return False
    return (it["in_stock"] and it["price"] is not None and it["price"] < int(cfg["price_below"])
            and it["rank"] in cfg["allowed_conditions"])


def key_of(it: dict) -> str:
    return f'{it["shop"]}|{it["url"]}|{it["rank"]}|{it["title"]}'


def load_state() -> dict:
    if STATE_PATH.exists():
        with STATE_PATH.open(encoding="utf-8") as fp:
            return json.load(fp)
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with STATE_PATH.open("w", encoding="utf-8") as fp:
        json.dump(state, fp, ensure_ascii=False, indent=1, sort_keys=True)


def main() -> None:
    cfg = load_config()
    if not os.environ.get("NTFY_TOPIC") and not env_true("DRY_RUN"):
        sys.exit("NTFY_TOPIC が設定されていません（GitHub の Secrets に登録してください）。")
    label = cfg["card"]["label"]
    if env_true("TEST_NOTIFY"):
        notify("テスト通知（カード価格）",
               f"監視対象: {label}\n条件: {int(cfg['price_below']):,}円未満・在庫あり\n通知は正常に届いています。",
               tags=["white_check_mark"])

    state = load_state()
    items_state: dict = state.get("items", {})
    fails: dict = state.get("fails", {})
    f = Fetcher()
    alerts = []
    now = int(time.time())

    for shop, enabled in (cfg.get("shops") or {}).items():
        if not enabled:
            continue
        name = SHOP_NAMES.get(shop, shop)
        try:
            found = scrape(f, shop, cfg)
        except Exception as e:  # 1店の失敗で全体を止めない
            fails[shop] = fails.get(shop, 0) + 1
            print(f"[warn] {name}: 取得失敗 {fails[shop]} 回連続 ({e})", file=sys.stderr)
            if fails[shop] == int(cfg["fail_alert_after"]):
                notify(f"{name} の価格を取得できません",
                       f"{fails[shop]} 回続けて失敗しました。サイトの仕様変更の可能性があります。\n{e}",
                       tags=["warning"])
            continue
        fails[shop] = 0
        seen_keys = set()
        for it in found:
            k = key_of(it)
            seen_keys.add(k)
            prev = items_state.get(k, {})
            ok = qualifies(it, cfg)
            last = prev.get("notified_price")
            mark = "★" if ok else " "
            print(f"{mark} {name}: {it['label']} {it['price']}円 在庫{'あり' if it['in_stock'] else 'なし'} {it['title']}")
            if ok and (last is None or it["price"] < last):
                alerts.append({**it, "shop_name": name, "prev_price": last})
                last = it["price"]
            elif not ok:
                last = None  # 条件から外れたら、次に条件を満たしたとき再通知する
            items_state[k] = {"price": it["price"], "in_stock": it["in_stock"],
                              "notified_price": last, "seen": now}
        # 一覧から消えた商品（売り切れで非表示など）は、再入荷時に通知できるようリセット
        for k, v in items_state.items():
            if k.startswith(shop + "|") and k not in seen_keys:
                v["notified_price"] = None
                v["in_stock"] = False

    alerts.sort(key=lambda a: a["price"])
    print(f"通知対象 {len(alerts)} 件")
    for a in alerts[:MAX_NOTIFICATIONS]:
        head = "値下がり" if a["prev_price"] else "在庫あり"
        body = f"状態: {a['label']}\n価格: {a['price']:,}円"
        if a["prev_price"]:
            body += f"（前回通知 {a['prev_price']:,}円）"
        body += f"\n{a['title']}"
        notify(f"【{head}】{a['shop_name']} {a['price']:,}円（{a['label']}）", body,
               click=a["url"], tags=["moneybag"], priority=4)
    rest = alerts[MAX_NOTIFICATIONS:]
    if rest:
        notify("ほかにも条件に合う商品があります",
               "\n".join(f"・{a['shop_name']} {a['label']} {a['price']:,}円" for a in rest[:15]),
               tags=["moneybag"])

    # 古い記録（90日以上見ていないもの）は捨てる
    items_state = {k: v for k, v in items_state.items() if now - v.get("seen", now) < 90 * 86400}
    save_state({"items": items_state, "fails": fails})
    write_heartbeat()


if __name__ == "__main__":
    main()
