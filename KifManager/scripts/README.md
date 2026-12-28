# scripts

floodgate、WCSC、電竜戦の棋譜から、定跡候補として掘る対局を抽出し、USI の `position` コマンドで指定できる形式に変換するスクリプト群です。

`*-kif-downloader.py` はコマンドラインから直接実行する入口です。GUIやCLIから呼び出される実装本体は `*_kif_downloader_core.py` に置いています。

出力は 1 対局 1 行です。

```text
startpos moves 7g7f 3c3d ...
startpos moves 2g2f 8c8d ...
```

同じ `startpos moves ...` 行が複数回現れた場合は、初出だけを出力します。出力順は、重複除去前の初出順を保ちます。

## 必要なもの

Python 3 と `cshogi` が必要です。`.7z` アーカイブを入力フォルダに置いて抽出する場合は `py7zr` も必要です。

Windowsでは、Python Launcher の `py` を使うのが一般的です。

```bat
py -m pip install cshogi py7zr
```

Linux/macOSでは、環境に合わせて `python3` などを使ってください。

```bash
python3 -m pip install cshogi
python3 -m pip install py7zr
```

WCSC16以前の公式棋譜アーカイブは `.lzh` 形式です。展開には `lhafile` を使います。

Windows:

```bat
py -m pip install lhafile
```

Linux/macOS:

```bash
python3 -m pip install lhafile
```

ただし、古い圧縮方式の一部は `lhafile` だけでは展開できません。その場合は外部コマンドとして 7-Zip、bsdtar、unar のいずれかを使います。

Windowsでは、7-Zip が標準のインストール先に入っていれば `C:\Program Files\7-Zip\7z.exe` または `C:\Program Files (x86)\7-Zip\7z.exe` を自動検出します。PATH に `7z` を追加していなくても構いません。

## 対象ファイル

各スクリプトに入力フォルダを指定すると、そのフォルダ以下を再帰的に走査します。

対象拡張子:

- `.csa`
- `.csv`
- `.kif`
- `.kifu`

入力フォルダ内に `.zip` または `.7z` がある場合は、`tmp` に一時展開してから、その中の棋譜も対象にします。抽出後、一時展開フォルダは削除します。

`.zip` は Python 標準ライブラリで展開します。`.7z` は `py7zr` で展開します。

現在の出力形式は `startpos moves ...` なので、平手開始局面以外の棋譜はスキップされます。

## player list

プレイヤー名によるフィルタは、2 種類のリストを同時に指定できます。

`--both-player-list PATH`

先手と後手の両方が、このリスト内のいずれかの正規表現に一致した棋譜だけを抽出します。

`--either-player-list PATH`

先手または後手の少なくとも片方が、このリスト内のいずれかの正規表現に一致した棋譜だけを抽出します。

両方を指定した場合は OR 条件です。つまり、`both-player-list` の条件、または `either-player-list` の条件のどちらかを満たす棋譜を出力します。

`--reversal-threshold X`

年・プレイヤー名・rating・決勝出場ソフトなどの条件を満たした棋譜のうち、評価値コメントから逆転が確認できる棋譜だけを抽出します。片方のプレイヤー自身が出力した評価値が一度 `X` 以上、または `-X` 以下になり、その後に同じプレイヤーの評価値が0をまたいだ場合に抽出対象になります。評価値コメントがない棋譜は除外されます。

判定仕様:

- Python の正規表現として、大文字・小文字を区別せずに `re.search()` で判定します。
- 正規表現の構文はそのまま保持します。必要なら `(?-i:...)` で部分的に大文字・小文字を区別できます。
- 空行と `#` で始まる行は無視します。リストを指定しなければ絞り込まず、指定したファイルに有効な式がない場合は一致しません。

例:

```text
# yane で始まる名前
^yane.*

# dlshogi を含む名前
dlshogi
```

## floodgate-kif-extractor.py

floodgate の棋譜を抽出します。プレイヤー名フィルタに加えて、指定期間内に一度でも下限rating以上になったプレイヤー同士の棋譜、年範囲、日付範囲を指定できます。

```bash
python3 floodgate-kif-extractor.py INPUT_DIR OUTPUT_TXT [--start-year YYYY] [--end-year YYYY] [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--both-player-list both.txt] [--either-player-list either.txt] [--min-rating X] [--losing-player-min-rating X] [--drawing-player-min-rating X] [--use-floodgate14-rating] [--reversal-threshold X] [--verbose]
```

例:

```bash
python3 floodgate-kif-extractor.py \
  downloaded-kif/floodgate-daily \
  floodgate-positions.txt \
  --both-player-list strong-engines.txt \
  --either-player-list target-engines.txt \
  --start-date 2025-05-01 \
  --end-date 2025-05-07 \
  --min-rating 3500
```

年別アーカイブを抽出する場合は `downloaded-kif/floodgate` を入力フォルダにして、`--start-year 2025 --end-year 2025` のように指定します。日別棋譜を抽出する場合は `downloaded-kif/floodgate-daily` を入力フォルダにして、`--start-date 2026-06-01 --end-date 2026-06-07` のように指定します。

`--start-date 2026-06-01 --end-date 2026-06-07` を指定した場合、floodgate棋譜のファイル名やパス名に含まれる対局日時から、その期間内の棋譜だけを抽出します。`YYYY/MM/DD` 形式でも指定できます。月日部分は `2026/1/1` や `2026-1-1` のように1桁でも構いません。開始日はその日の `00:00:00` より後、終了日は翌日の `00:00:00` までを対象にします。例えば `--start-date 2025 --end-date 2025` は `2025/01/01 00:00:00 < 対局時刻 <= 2026/01/01 00:00:00` として扱います。

`--min-rating 3500` を指定した場合、指定期間内に一度でも rating 3500 以上になったプレイヤー同士の棋譜だけを出力します。rating が見つからないプレイヤーはこの条件の対象になりません。

`--losing-player-min-rating 3500` を指定した場合、指定期間内に一度でも rating 3500 以上になったプレイヤーが負けた棋譜も追加します。相手の rating は問いません。

`--drawing-player-min-rating 3500` を指定した場合、指定期間内に一度でも rating 3500 以上になったプレイヤーが引き分けた棋譜も追加します。相手の rating は問いません。

`--use-floodgate14-rating` を指定すると、実行日の `players-floodgate14-YYYYMMDD.html` を参照し、棋譜内 rating と2週間推定 rating の高い方をそのプレイヤーの rating として扱います。今日の日付のページは更新される可能性があるため、キャッシュとしては使わず毎回取得します。キャッシュフォルダは、将来の過去日参照と区別できるように `downloaded-kif/floodgate14-rating/` としています。

2週間レーティングの取得に失敗した場合や、取得した内容からレーティングを読み取れない場合は抽出を中断し、既存の出力ファイルを保持します。

## floodgate_stats.py

解凍済みのfloodgate CSA棋譜から、プレイヤーの先手番・後手番ごとの戦績を集計します。
デフォルトでは `KifManager/downloaded-kif/floodgate-daily` を再帰的に走査します。

全プレイヤーを集計する場合:

```bash
python3 floodgate_stats.py
```

出力例:

```text
SoraGinko
  black 18-0-4
  white 21-1-5
TuyouraOu
  black 22-2-1
  white 32-1-10
```

指定プレイヤーだけ集計する場合:

```bash
python3 floodgate_stats.py --player TuyouraOu202607
```

入力フォルダを明示する場合:

```bash
python3 floodgate_stats.py downloaded-kif/floodgate --player TuyouraOu202607
```

指定プレイヤー時の出力例:

```text
black : 22-2-1
white : 32-1-10
```

数字は `勝ち-引き分け-負け` の順です。
`--player` 指定時のプレイヤー名は大小文字を無視して完全一致で比較します。部分一致で集計したい場合は `--contains` を指定します。
`--summary` を指定すると、走査ファイル数、parseできた対局数、対象プレイヤーが出現した対局数、parse失敗数も表示します。
進捗は標準エラーに出力します。デフォルトでは1000ファイルごとに表示し、間隔を変える場合は `--progress-interval N`、進捗を止める場合は `--no-progress` を指定します。

1ファイルに複数の対局を含むCSAは、`/` で区切られた対局ごとに集計します。途中の対局で名前や終局行が欠けていても、後続の対局は集計します。

戦績集計ではCSAの `N+`, `N-`, 指し手の先後、終局行だけを軽くスキャンします。合法手parseやUSI変換は行いません。

## floodgate-kif-downloader.py

floodgate の年別棋譜アーカイブをダウンロードします。

```bash
python3 floodgate-kif-downloader.py START_YEAR [END_YEAR] [--output-dir downloaded-kif/floodgate]
```

例:

```bash
python3 floodgate-kif-downloader.py 2025 2026
```

`2008` 以降の年を指定できます。今年のものは、前日までの棋譜が含まれるアーカイブとして公開されています。

出力ファイルは指定フォルダ直下の `wdoorYYYY.7z` です。今年のアーカイブも日付を付けず、例えば `wdoor2026.7z` に保存します。サーバー上のファイルサイズと既存ファイルのサイズが同じ場合は、ダウンロードを省略します。サイズが異なる場合は `.tmp` にダウンロードしてから `wdoorYYYY.7z` に置き換えます。

## floodgate-daily-kif-downloader.py

floodgate の日別棋譜をダウンロードします。

```bash
python3 floodgate-daily-kif-downloader.py START_DATE [END_DATE] [--output-dir downloaded-kif/floodgate-daily]
```

例:

```bash
python3 floodgate-daily-kif-downloader.py 2026-06-19 2026-06-23
```

各日について `https://wdoor.c.u-tokyo.ac.jp/shogi/x/YYYY/MM/DD/` を取得し、指定フォルダ配下の `YYYYMMDD/` に `.csa` を保存します。既存ファイルとサーバー上のサイズが同じ場合は、ダウンロードを省略します。

## wcsc-kif-extractor.py

WCSC の棋譜を抽出します。rating フィルタはありません。

```bash
python3 wcsc-kif-extractor.py INPUT_DIR OUTPUT_TXT [--start-year YYYY] [--end-year YYYY] [--finalists-only] [--both-player-list both.txt] [--either-player-list either.txt] [--reversal-threshold X] [--verbose]
```

例:

```bash
python3 wcsc-kif-extractor.py \
  /path/to/wcsc-kifu \
  wcsc-positions.txt \
  --start-year 2020 \
  --end-year 2025 \
  --finalists-only \
  --either-player-list target-engines.txt
```

WCSCの年は `wcsc36` のようなフォルダ名やファイル名から判定します。旧配布フォルダの `CSA2002`（第12回）や `WCSC2003`（第13回）にも対応しています。`wcso1` は WCSC30 扱いで、2020年として扱います。

`--finalists-only` を指定すると、同じWCSC大会内の決勝棋譜から先手/後手のプレイヤー名を集め、そのどちらかが登場する棋譜だけを抽出します。`WCSC36+F3` や `WCSC23_F1_...` のように `F` が決勝、`U` が二次予選、`L` が一次予選として扱われます。第6回・第7回の配布棋譜は `HONSEN` を決勝扱いにします。

第6回のMacBinary形式の棋譜は、そのまま入力できます。管理情報を除いた本文を読み、元のファイルは変更しません。第6・7回の天野将棋の左右2列の平手棋譜と、第7回の丸山将棋の手数が付いていない棋譜にも対応しています。これらの形式では移動元が明記されている指し手と駒打ちを順に再生し、途中に非合法手がある棋譜は除外します。

第13回の一部のCSAでは、平手の初期盤面が記録されていて手番だけが省略されている場合、初手の符号から手番を読み取ります。駒打ちの移動元が `0` だけの表記（例 `-075FU`）も扱います。末尾の `+0000OU`・`-0000OU` は指し手に含めず、勝敗は推定しません。これらの補正を行った棋譜は全手を再生し、手番・駒種・合法性を確認してから抽出します。対局者名や初期盤面が欠けた棋譜はWCSC抽出の対象外です。

## denryu-kif-extractor.py

電竜戦の棋譜を抽出します。rating フィルタはありません。

```bash
python3 denryu-kif-extractor.py INPUT_DIR OUTPUT_TXT [--finalists-only] [--both-player-list both.txt] [--either-player-list either.txt] [--reversal-threshold X] [--verbose]
```

例:

```bash
python3 denryu-kif-extractor.py \
  /path/to/denryu-kifu \
  denryu-positions.txt \
  --finalists-only
```

`--finalists-only` を指定すると、同じ電竜戦本戦イベント内の決勝リーグまたはA級棋譜から先手/後手のプレイヤー名を集め、そのどちらかが登場する棋譜だけを抽出します。これにより、決勝に出場したソフトが予選で指した棋譜も抽出対象になります。

イベントは `dr6_production` のようなフォルダ名や、`dr6prd+...` / `dr6prod+...` のようなファイル名から判定します。決勝扱いの棋譜は、既存の本戦棋譜に合わせて `sr2pa`、`dr2prda`、`dr3prda`、`dr4a`、`dr5prda0`、`dr6prdf1` のようなステージ名、またはKIFの棋戦名やCSAの `$EVENT` にある `決勝`・`A級` から判定します。プレイヤー名や指し手コメントは判定に使いません。

## denryu-kif-downloader.py

電竜戦の棋譜をダウンロードします。電竜戦は1年に複数大会があるため、年ではなく大会URLまたは大会キーを指定します。

```bash
python3 denryu-kif-downloader.py SOURCE [--output-dir downloaded-kif/denryu] [--live] [--interval 10] [--overwrite]
```

例:

```bash
python3 denryu-kif-downloader.py https://denryu-sen.jp/denryusen/dr6_production/dr1_live.php
python3 denryu-kif-downloader.py dr6_tsec --live --interval 2
```

`--live` を指定しない場合は、大会ページまたは公式リンク集から一括ZIP/7zを探して展開します。一括ZIP/7zが見つからない場合は、live中継ページの `kifulist.txt` から `kifufiles/*.csa` を順に取得する方式にフォールバックします。`--live` を指定した場合は、最初からlive中継ページ経由で取得します。

ZIP/7zアーカイブはサーバー上のファイルサイズを確認し、前回正常に展開したアーカイブと同じサイズなら再ダウンロードを省略します。ダウンロードが必要な場合は `.tmp` に保存し、サイズ確認後に展開します。展開時も、既存の棋譜ファイルとアーカイブ内のファイルサイズが同じなら書き換えず、サイズが異なる場合だけ置き換えます。

アクセス間隔のデフォルトは 10 秒です。通常は 2 秒以上を指定してください。

既存大会の一覧は次のコマンドで確認できます。

```bash
python3 denryu-kif-downloader.py --list-tournaments
```

出力先は `downloaded-kif/denryu/dr6_production/` のように、指定した出力フォルダ配下の大会キーごとのフォルダです。

## 共通オプション

`--both-player-list PATH`

両対局者が正規表現リストに一致する棋譜だけを抽出します。指定しない場合、この条件では絞り込みません。

`--either-player-list PATH`

片方以上の対局者が正規表現リストに一致する棋譜だけを抽出します。指定しない場合、この条件では絞り込みません。

`--verbose`

パースできない棋譜や、平手開始局面ではない棋譜をスキップした理由を標準エラーに出力します。

## 終了時の表示

処理後に件数が表示されます。

```text
scanned=289 selected=289 skipped_year=0 skipped_date=0 skipped_finalist=0 skipped_name=0 skipped_rating=0 skipped_reversal=0 skipped_handicap=0 skipped_parse=0 skipped_duplicate=0
```

- `scanned`: 対象拡張子として見つけたファイル数
- `selected`: 出力した棋譜行数
- `skipped_year`: 開始年・終了年の条件で除外した対局数
- `skipped_date`: 開始日・終了日の条件で除外した対局数
- `skipped_finalist`: 決勝出場ソフト条件で除外した対局数
- `skipped_name`: プレイヤー名フィルタで除外した対局数
- `skipped_rating`: rating 条件で除外した対局数
- `skipped_reversal`: 逆転棋譜条件で除外した対局数
- `skipped_handicap`: 駒落ち除外条件で除外した対局数
- `skipped_parse`: パース不能、手なし、非 startpos などで除外したファイル数
- `skipped_duplicate`: 重複した position 行として除外した対局数
