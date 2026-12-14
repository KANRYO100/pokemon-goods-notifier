# ポケモングッズ新着通知（個人用）

`config.yaml` に書いたポケモン（初期設定：ニャオハ）のグッズ発売・予約・新商品の記事を、
30分ごとにGoogleニュースで確認し、見つかったら iPhone に通知します。

- 情報源：Googleニュースのキーワード検索RSS（ニュースサイト・プレスリリースを横断）
- 判定：ポケモン名 ＋「グッズ・ぬいぐるみ・発売・予約・ポケモンセンター…」などの語を含む記事のみ
- 実行場所：GitHub Actions（無料・PCの電源は不要）
- 通知：ntfy アプリ（無料・登録不要）

> ポケモンセンターオンラインは利用規約でクローリング・スクレイピングが禁止されているため、
> サイトを直接は見に行きません。ポケセンの新商品はニュースサイトが記事にするので、そちら経由で拾います。

---

## セットアップ（初回だけ・約15分）

### 1. iPhone に ntfy を入れる
1. App Store で「**ntfy**」をインストールし、通知を許可する
2. 右上の「＋」→ Topic name に下の文字列を入力 → Subscribe
   ```
   nyaoha-9f069ed2582fc93a
   ```
   ※ このトピック名を知っている人は誰でも通知を送れる・読めるので、他人には教えないでください。
   別の名前にしたい場合は、推測されにくいランダムな文字列にしてください。

### 2. GitHub にリポジトリを作ってファイルを入れる（PCのブラウザ推奨）
1. https://github.com にログイン（パスワードを忘れた場合は「Forgot password?」から再設定）
2. 右上「＋」→「New repository」
   - Repository name：`pokemon-goods-notifier`（任意）
   - **Public** を推奨（Actionsの実行時間が無制限で無料。トピック名は Secrets に入れるので公開されません）
   - 「Create repository」
3. 「uploading an existing file」をクリックし、このフォルダの中身を**フォルダごと**ドラッグ＆ドロップ
   → 「Commit changes」
   - `.github/workflows/check.yml` が入っていることを確認してください
     （Macでは `.github` が隠しフォルダで見えないことがあります。`Cmd + Shift + .` で表示できます）
   - うまく入らない場合：「Add file」→「Create new file」で名前欄に `.github/workflows/check.yml` と打ち、中身を貼り付け

### 3. トピック名を Secrets に登録
1. リポジトリの「Settings」→ 左メニュー「Secrets and variables」→「Actions」
2. 「New repository secret」
   - Name：`NTFY_TOPIC`
   - Secret：手順1のトピック名（`nyaoha-9f069ed2582fc93a`）
3. 「Add secret」

### 4. 動作確認
1. リポジトリの「Actions」タブ → 有効化を求められたら「I understand…enable」
2. 左の「ポケモングッズ新着チェック」→ 右の「Run workflow」→「Run workflow」
3. 1〜2分で iPhone に「**テスト通知**」と「**グッズ監視を開始しました**」が届けば完了です
   - 以後は30分ごとに自動で動きます。新しい記事があれば「【ニャオハ】グッズ情報」が届き、タップすると記事が開きます

---

## 使い方

### 監視するポケモンを変える・増やす（iPhoneからでも可）
1. Safari で github.com のリポジトリを開く → `config.yaml` → 鉛筆アイコン（Edit）
2. `pokemon:` の下を書き換える
   ```yaml
   pokemon:
     - ニャオハ
     - ピカチュウ
   ```
3. 「Commit changes」
   - 追加したポケモンは、次の実行時に「監視を開始しました」が届き、それ以降の新着から通知されます

### よくある調整
| やりたいこと | 方法 |
|---|---|
| ゲーム・アニメのニュースも含めて全部知りたい | `goods_filter: false` |
| 判定語を増やす／減らす | `goods_words` を編集 |
| 確認間隔を変える | `.github/workflows/check.yml` の `cron`（例：1時間ごと `"7 * * * *"`） |
| 一時停止 | Actions →「ポケモングッズ新着チェック」→ 右上「…」→「Disable workflow」 |

---

## 知っておいてほしい限界
- **速報性**：ニュースサイトが記事にしてから届くため、公式発表から数十分〜数時間遅れることがあります。
  また GitHub の定期実行は混雑時に遅延・スキップされることがあります。
  抽選・予約開始の「その瞬間」を確実に知りたい商品は、ポケセン公式の情報も併用してください。
- **取りこぼし／誤検知**：記事の見出しと概要だけで判定するため、見出しにポケモン名がない
  詰め合わせ商品などは拾えないことがあります。逆に「ニャオハのイベント開催」などが届くこともあります。
- **長期停止の防止**：GitHub は更新のないリポジトリの定期実行を止めることがあるため、
  月1回 `state/heartbeat.txt` を自動更新する仕組みを入れています。通知が来なくなったら
  Actions タブで実行履歴とエラーを確認してください。

## ファイル構成
```
config.yaml                    監視設定（ここだけ触ればOK）
check.py                       本体（RSS取得・判定・通知）
requirements.txt               使用ライブラリ
.github/workflows/check.yml    30分ごとの自動実行設定
state/                         通知済み記録（自動更新・編集不要）
```
