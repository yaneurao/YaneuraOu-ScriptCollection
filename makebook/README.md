# makebook-script

YaneuraOu の旧 `makebook` コマンドのうち、速度要求が比較的低い定跡DB変換・整形処理を Python スクリプトとして外部化したものです。

やねうら王本体には、速度とメモリ効率が重要な `makebook peta_shock` だけを残します。

## 必要なもの

- Python 3
- `cshogi`
- `numpy`

`numpy` は `convert_from_apery.py` で Apery定跡を読むため、および `.ybb` 変換時に `cshogi.PackedSfen` を扱うために使います。

## スクリプト一覧

| スクリプト | 旧 makebook コマンド | 用途 |
| --- | --- | --- |
| [`from_sfen.py`](from_sfen.py) | `makebook from_sfen` | SFEN棋譜列から、やねうら王定跡DBを生成します。`.db` / `.ybb` 出力に対応しています。 |
| [`merge.py`](merge.py) | `makebook merge` | 2つのやねうら王定跡DBを統合します。`.db` / `.ybb` 入出力に対応しています。 |
| [`merge_largebook.py`](merge_largebook.py) | `makebook merge` | 巨大な2つのやねうら王定跡DBを、一時ファイルを使って統合します。`.db` / `.ybb` 入出力に対応しています。 |
| [`sort.py`](sort.py) | `makebook sort` | やねうら王定跡DBを正規化してソートします。`.db` / `.ybb` 入出力に対応しています。 |
| [`sort_largebook.py`](sort_largebook.py) | `makebook sort` | 巨大なやねうら王定跡DBを、一時ファイルを使って正規化・ソートします。`.db` / `.ybb` 入出力に対応しています。 |
| [`convert_db_to_ybb.py`](convert_db_to_ybb.py) | - | やねうら王定跡DB `.db` を やねうら王 バイナリ定跡DB `.ybb` へ、少ないメモリで変換します。 |
| [`convert_ybb_to_db.py`](convert_ybb_to_db.py) | - | やねうら王 バイナリ定跡DB `.ybb` を やねうら王定跡DB `.db` へ、少ないメモリで変換します。 |
| [`book_to_think_sfens.py`](book_to_think_sfens.py) | - | やねうら王定跡DBのleaf局面を、BookMiner用の `think_sfens.txt` 形式で列挙します。`.db` / `.ybb` 入力に対応しています。 |
| [`book_with_master_to_think_sfens.py`](book_with_master_to_think_sfens.py) | - | 開始局面不明の定跡からleafを探し、マスター定跡で開始局面までの手順を補います。両入力とも `.db` / `.ybb` に対応します。 |
| [`convert_ybb_db-gui.py`](convert_ybb_db-gui.py) | - | GUI から `.db` と `.ybb` を相互変換します。 |
| [`peta_shock-gui.py`](peta_shock-gui.py) | `makebook peta_shock` | GUI から `.db` / `.ybb` をペタショック化し、`.db` 入力の場合は続けて `.ybb` へ変換します。 |
| [`convert_to_apery.py`](convert_to_apery.py) | `makebook convert_to_apery` | やねうら王定跡DBを Apery定跡へ変換します。`.db` / `.ybb` 入力に対応しています。 |
| [`convert_from_apery.py`](convert_from_apery.py) | `makebook convert_from_apery` | Apery定跡をやねうら王定跡DBへ変換します。`.db` / `.ybb` 出力に対応しています。 |

[`YaneuraOuBookLib.py`](../CommonLib/YaneuraOuBookLib.py) は共通ライブラリです。直接実行するスクリプトではありません。

## やねうら王定跡DB

このディレクトリで「やねうら王定跡DB」と呼ぶものは、テキスト形式の `.db` とバイナリ形式の `.ybb` です。

`.db` は以下のヘッダを持つテキストファイルです。

```text
#YANEURAOU-DB2016 1.00
```

本文は局面ごとに `sfen` 行があり、その下に候補手を並べます。

```text
sfen <sfen>
<move> <ponder> <value> <depth> <move_count>
```

## やねうら王 バイナリ定跡DB `.ybb`

やねうら王 バイナリ定跡DB `.ybb` は、BookMinerCpp と、やねうら王本体の on-the-fly 定跡 probe 用のバイナリ定跡形式です。

```text
user_book.ybb
```

ファイル先頭に `PackedSfen` 順に sort された固定長 index 領域を置き、その直後に各局面の指し手列を置きます。
やねうら王本体は index を二分探索して、必要な局面の指し手列だけを同じ `.ybb` の moves 領域から読みます。

現在、玉が片方でも欠けた局面は YBB の変換・読み込みに対応していません。既存の PackedSfen 化では別の局面が同じ32バイトになる例があるため、誤変換を防ぐためエラーにします。調査結果は [玉が欠けた局面の PackedSfen 調査](../BookMinerCpp/docs/09-packed-sfen-missing-king.md) を参照してください。

index 領域の header は次の形式です。

```text
magic[16] = "YANE-BINBOOK-V1\0"
record_count uint64
flags uint64
```

index record は次の形式です。

```text
packed_sfen[32]
moves_offset uint64
ply uint16
move_count uint16
```

`moves_offset` は moves 領域先頭からの相対位置です。
index 領域のサイズは `32 + record_count * 44` byte なので、moves 領域の開始位置は header だけで求まります。

`flags bit0` は、moves 領域の各指し手 record に `depth uint16` が含まれるかを表します。

```text
flags bit0 = 0:
  move16 uint16
  eval   int16

flags bit0 = 1:
  move16 uint16
  eval   int16
  depth  uint16
```

BookMinerCpp の通常バックアップは `flags bit0 = 0` で `depth` を持ちません。
ペタショック化済み `.db` など、指し手の `depth` を保持したい定跡は `flags bit0 = 1` で保存します。

`.db` / `.ybb` の相互変換スクリプトの最大の長所は、入力ファイル全体をメモリに載せず、巨大な定跡でも少ないメモリで変換できることです。
一定件数または一定byte数ごとに一時runを書き出し、最後に k-way merge します。
run が多すぎる場合は `--max-open-runs` 個ずつ段階的に merge するため、数百・数千runになっても同時にopenするファイル数を抑えます。

そのため、数GB、数十GB、さらに大きな定跡ファイルでも、必要メモリは「現在処理中の chunk + merge 中の各runの現在レコード」程度に抑えられます。

注意: `.db` / `.ybb` の相互変換スクリプトは、`--tmp-dir` を指定しない場合、実行時のカレントディレクトリに `tmp/` を作り、そこに外部sort用の一時runを書き出します。入力が巨大な場合、この `tmp/` も巨大になります。空き容量の大きいSSDなどを使いたい場合は、必ず `--tmp-dir /path/to/tmp` を指定してください。

`from_sfen.py`、`merge.py`、`merge_largebook.py`、`sort.py`、`sort_largebook.py` は、入出力ファイル名の拡張子で `.db` / `.ybb` を判定します。`.ybb` は ponder と各手の採択回数を持たない形式なので、`.ybb` を読み込んだ場合は `ponder=none`、`move_count=0`（頻度情報なし）として扱い、候補手を評価値の高い順に並べます。`.ybb` を `.db` に変換するときも `move_count=0` を書き出します。

DB→YBB変換で同一の局面ブロックに同じ指し手が複数ある場合、その指し手は一つにまとめ、最後に現れた評価値と深さを採用します。異なる局面ブロックに同じ盤面が重複する入力は、変換時にエラーになります。必要に応じて先に `sort_largebook.py` で正規化してください。

YBBを読み込むときも、同一局面に同じ指し手のレコードが複数あれば、ファイル内で最後の評価値と深さを採用してから候補手を並べ替えます。

## from_sfen.py

SFEN棋譜列から、やねうら王定跡DBを生成します。

入力ファイルの各行には、次のどちらかの形式を書けます。

```text
startpos moves 7g7f 3c3d ...
sfen <board> <turn> <hands> <ply> moves 7g7f 3c3d ...
```

基本形:

```bash
python3 from_sfen.py input.sfen output.db --moves 24
python3 from_sfen.py input.sfen output.ybb --moves 24
```

先手番用と後手番用の入力を分ける場合:

```bash
python3 from_sfen.py bw black.sfen white.sfen output.db --moves 24
python3 from_sfen.py bw black.sfen white.sfen output.ybb --moves 24
```

片側を読まない場合は `no_file` を指定できます。

```bash
python3 from_sfen.py bw black.sfen no_file output.db --moves 24
```

オプション:

| オプション | 既定値 | 意味 |
| --- | ---: | --- |
| `--moves N` | `16` | 各棋譜行から何手目まで読むか。ponder 用に内部では `N + 1` 手まで見ます。 |

生成される候補手は、旧 `makebook from_sfen` と同じく以下の値を持ちます。

| 項目 | 値 |
| --- | --- |
| `move` | 現局面での次の指し手 |
| `ponder` | `move` の次の相手番の指し手 |
| `value` | `0` |
| `depth` | `32` |
| `move_count` | `1` |

## merge.py

2つのやねうら王定跡DBを統合します。

```bash
python3 merge.py book1.db book2.db merged.db
python3 merge.py book1.ybb book2.db merged.ybb
python3 merge.py bw book1.db book2.db merged.db
python3 merge.py bw book1.ybb book2.db merged.ybb
```

同じ SFEN が両方のDBにある場合は、旧 `makebook merge` と同じ基準で片方の候補手リストを採用します。

1. 候補手が空でない側を採用する。
2. 先頭候補手の `depth` が深い側を採用する。
3. `depth` が同じなら候補手数が多い側を採用する。
4. それも同じなら第1引数側を採用する。

片方にしかない SFEN はそのまま出力します。

`bw` を指定した場合は、旧 `makebook merge bw` と同じく、第1引数のDBから先手番局面だけ、第2引数のDBから後手番局面だけを採用してマージします。逆に第1引数の後手番局面と第2引数の先手番局面を採用したい場合は `wb` を指定します。入力と出力は `.db` / `.ybb` のどちらでも構いません。

例えば、先手番で使いたい定跡を `black_book.db`、後手番で使いたい定跡を `white_book.db` として別々に作った場合は、次のように1本の定跡へまとめます。

```bash
python3 merge.py bw black_book.db white_book.db user_book.db
```

このとき `user_book.db` には、`black_book.db` の先手番局面と、`white_book.db` の後手番局面だけが入ります。逆に、1つ目のDBを後手番用、2つ目のDBを先手番用として使う場合は `wb` を使います。

オプション:

| オプション | 意味 |
| --- | --- |
| `--ignore-book-ply` | 入力DBを読むときに SFEN 末尾の手数を無視します。 |

`merge.py` は入力DBをオンメモリで読みます。巨大なDBを処理する場合は `merge_largebook.py` を使ってください。

## merge_largebook.py

巨大な2つのやねうら王定跡DBを統合します。

入力DBがソート済みであることは前提にしません。内部で `sort_largebook.py` を2回呼び出して、一時的なソート済みDBを作ってから、SFENブロック単位で2-way mergeします。

```bash
python3 merge_largebook.py book1.db book2.db merged.db
python3 merge_largebook.py book1.ybb book2.db merged.ybb
python3 merge_largebook.py bw book1.db book2.db merged.db
python3 merge_largebook.py bw book1.ybb book2.db merged.ybb
```

`bw` / `wb` の意味は `merge.py` と同じです。

一時ファイルの作成先を指定する場合:

```bash
python3 merge_largebook.py book1.db book2.db merged.db --tmp-dir /mnt/ssd/tmp
```

オプション:

| オプション | 既定値 | 意味 |
| --- | ---: | --- |
| `--tmp-dir DIR` | `./tmp` | 一時ファイルを作るディレクトリ。省略時はカレントディレクトリの `tmp/` を使います。 |
| `--chunk-positions N` | `500000` | 内部で `sort_largebook.py` に渡す1 runあたりの局面数。 |
| `--chunk-bytes N` | `536870912` | `.ybb` 出力時の `.db` から `.ybb` への変換で、1 runに含める概算byte数。 |
| `--max-open-runs N` | `64` | 入力のソートと `.ybb` 変換で、同時に開く一時run数の上限。 |
| `--ignore-book-ply` | なし | 入力DBを読むときに SFEN 末尾の手数を無視します。 |
| `--keep-temp` | なし | 処理後に一時ファイルを削除せず残します。デバッグ用です。 |

`merge_largebook.py` は全DBをメモリに載せません。通常時に保持するのは、入力2本の現在の SFEN ブロックと、内部 sort の chunk 分だけです。

## sort.py

やねうら王定跡DBを読み直し、SFEN正規化、局面順ソート、候補手順ソートを行って書き出します。

```bash
python3 sort.py input.db sorted.db
python3 sort.py input.ybb sorted.ybb
```

主な処理:

- ヘッダ `#YANEURAOU-DB2016 1.00` を書きます。
- SFEN を `cshogi` で読み直して正規化します。
- SFEN 文字列順に局面をソートします。
- 手数違いの同一局面がある場合、手数が最小の局面だけを書きます。
- 候補手は `move_count` 降順、`value` 降順で並べます。

オプション:

| オプション | 意味 |
| --- | --- |
| `--ignore-book-ply` | 入力DBを読むときに SFEN 末尾の手数を無視します。 |

`sort.py` は入力DBをオンメモリで読みます。巨大なDBを処理する場合は `sort_largebook.py` を使ってください。

## sort_largebook.py

巨大なやねうら王定跡DBを、一時ファイルを使って正規化・ソートします。

```bash
python3 sort_largebook.py input.db sorted.db
python3 sort_largebook.py input.ybb sorted.ybb
```

一時ファイルの作成先を指定する場合:

```bash
python3 sort_largebook.py input.db sorted.db --tmp-dir /mnt/ssd/tmp
```

処理の流れ:

1. 入力DBを SFEN ブロック単位で読みます。
2. `--chunk-positions` 件ごとに、SFENを正規化してソート済みの一時runを書きます。
3. runを `--max-open-runs` 個ずつ段階的に k-way merge して、最終的なDBを書きます。
4. 手数違いの同一局面は、最終merge時に手数が最小の局面だけを書きます。

オプション:

| オプション | 既定値 | 意味 |
| --- | ---: | --- |
| `--tmp-dir DIR` | `./tmp` | 一時ファイルを作るディレクトリ。省略時はカレントディレクトリの `tmp/` を使います。 |
| `--chunk-positions N` | `500000` | 1つの一時runに含める局面数。 |
| `--chunk-bytes N` | `536870912` | `.ybb` 出力時の `.db` から `.ybb` への変換で、1 runに含める概算byte数。 |
| `--max-open-runs N` | `64` | ソートと `.ybb` 変換で、同時に開く一時run数の上限。 |
| `--ignore-book-ply` | なし | 入力DBを読むときに SFEN 末尾の手数を無視します。 |
| `--keep-temp` | なし | 処理後に一時ファイルを削除せず残します。デバッグ用です。 |

## convert_db_to_ybb.py

やねうら王定跡DB `.db` を やねうら王 バイナリ定跡DB `.ybb` へ変換します。

このスクリプトは巨大ファイル向けです。
`.db` 全体をオンメモリに読み込まず、一定量ずつ一時runへ分割して外部sortするため、ファイルが非常に大きくても少ないメモリで変換できます。

```bash
python3 convert_db_to_ybb.py input.db output
```

デフォルトでは、`.db` の指し手 `depth` も `.ybb` に保存します。
`depth` が不要で moves 領域を小さくしたい場合は `--no-depth` を指定します。

```bash
python3 convert_db_to_ybb.py input.db output --no-depth
```

出力は `.ybb` です。

```text
output.ybb
```

第2引数には、`.ybb` path または `.ybb` 拡張子なしの basename を指定します。
basename を指定した場合は `.ybb` を補います。

正しい例:

```bash
python3 convert_db_to_ybb.py input.db user_book
python3 convert_db_to_ybb.py input.db user_book.ybb
```

この場合、次のファイルが生成されます。

```text
user_book.ybb
```

処理の流れ:

1. `.db` を SFEN ブロック単位で読みます。
2. `cshogi.Board.to_psfen()` で局面を `PackedSfen` へ変換します。
3. 指し手をやねうら王の `Move16`、評価値を `int16_t` として一時runへ書きます。デフォルトでは `depth uint16` も書きます。
4. 一時runを `PackedSfen` の32 byte辞書順で k-way merge して `.ybb` を書きます。

注意: `.ybb` に保存する指し手は、cshogi の内部 `move16` ではなく、やねうら王本体の `Move16` です。cshogi で扱う場合は PSV形式の move16 がこれと同じbit配置なので、`.db` から `.ybb` へ書くときは `cshogi.move16_to_psv()`、`.ybb` から `.db` へ戻すときは `cshogi.move16_from_psv()` を使います。cshogi の内部 `move16` をそのまま保存してはいけません。

メモリ使用量は、主に `--chunk-positions` と `--chunk-bytes` で決まります。
入力 `.db` の総サイズに比例してメモリを要求する作りではありません。

オプション:

| オプション | 既定値 | 意味 |
| --- | ---: | --- |
| `--tmp-dir DIR` | `./tmp` | 一時ファイルを作るディレクトリ。省略時は実行時のカレントディレクトリに `tmp/` を作ります。巨大DBではこの `tmp/` も巨大になるため、空き容量の大きい場所を指定してください。 |
| `--chunk-positions N` | `500000` | 1つの一時runに含める局面数の上限。 |
| `--chunk-bytes N` | `536870912` | 1つの一時runに含める概算byte数の上限。 |
| `--max-open-runs N` | `64` | k-way mergeで同時にopenするrun数の上限。 |
| `--no-depth` | なし | `.db` の指し手 `depth` を `.ybb` に保存しません。moves 領域を小さくしたい場合に使います。 |
| `--keep-temp` | なし | 処理後に一時ファイルを削除せず残します。デバッグ用です。 |

`.ybb` は `PackedSfen` を key にするため、同一局面が複数回現れた場合はエラーにします。

## convert_ybb_db-gui.py

GUI から `.db` と `.ybb` を相互変換します。
PyInstaller で単体実行ファイル化しやすいように、この GUI 版の変換経路は `cshogi` / `numpy` に依存しません。

```bash
python3 convert_ybb_db-gui.py
```

入力ファイルの拡張子から変換方向を自動判定します。

- `.db` 入力: `.ybb` へ変換します。
- `.ybb` 入力: `.db` へ変換します。

変換中はログ欄に進捗を表示します。
一時ファイルは既定でOSの一時フォルダ配下に作り、変換後に削除します。巨大な定跡を変換する場合は、空き容量の大きいSSDなどを「一時フォルダ」に指定してください。

## peta_shock-gui.py

GUI から `YO-MATERIAL.exe` を起動して `makebook peta_shock` を実行します。

```bash
python3 peta_shock-gui.py
```

- `.db` 入力の場合: `book.db` を一時 `.db` にペタショック化し、続けて `convert_db_to_ybb.py` で `book-peta.ybb` を出力します。
- `.ybb` 入力の場合: `book.ybb` をペタショック化して `book-peta.ybb` を出力します。

`YO-MATERIAL.exe` の初期値は `../BookMiner/YO-MATERIAL.exe` です。

「スレッド数」でペタショック化の並列数を指定できます。初期値は `1` で、設定は次回起動時にも保持されます。`2` 以上の場合はエンジンに `makebook peta_shock ... threads N` を送ります。並列化に対応したやねうら王が必要です。古いエンジンでは指定が無視されることがあるため、ログの `threads` や `convergence workers` を確認してください。この設定は `.db` から `.ybb` への変換処理には適用されません。

## convert_ybb_to_db.py

やねうら王 バイナリ定跡DB `.ybb` を やねうら王定跡DB `.db` へ変換します。

このスクリプトも巨大ファイル向けです。
`.ybb` 全体をオンメモリに展開せず、`PackedSfen` から復元した SFEN ブロックを一定量ずつ一時runへ書き、最後に SFEN 文字列順で外部sortします。

```bash
python3 convert_ybb_to_db.py input output.db
```

第1引数には、`.ybb` path または `.ybb` 拡張子なしの basename を指定します。
basename を指定した場合は `.ybb` を補います。
正しい例:

```bash
python3 convert_ybb_to_db.py user_book output.db
python3 convert_ybb_to_db.py user_book.ybb output.db
```

この場合、次のファイルを入力として読みます。

```text
user_book.ybb
```

処理の流れ:

1. `.ybb` の index を順に読みます。
2. `cshogi.Board.set_psfen()` で `PackedSfen` から SFEN 文字列を復元します。
3. 指し手列を `.db` のテキストブロックへ変換します。`.ybb` に `depth` があればその値を復元し、なければ `depth=0` を書きます。
4. 一時runを SFEN 文字列順で k-way merge して `.db` を書きます。

`.ybb` 内の指し手はやねうら王の `Move16` として読み、USI文字列へ戻します。cshogi では PSV形式の move16 として扱い、`cshogi.move16_from_psv()` で内部 `move16` へ戻してから USI文字列へ変換します。

メモリ使用量は、主に `--chunk-positions` と `--chunk-bytes` で決まります。
入力 `.ybb` の総サイズに比例してメモリを要求する作りではありません。

オプション:

| オプション | 既定値 | 意味 |
| --- | ---: | --- |
| `--tmp-dir DIR` | `./tmp` | 一時ファイルを作るディレクトリ。省略時は実行時のカレントディレクトリに `tmp/` を作ります。巨大DBではこの `tmp/` も巨大になるため、空き容量の大きい場所を指定してください。 |
| `--chunk-positions N` | `500000` | 1つの一時runに含める局面数の上限。 |
| `--chunk-bytes N` | `536870912` | 1つの一時runに含める概算byte数の上限。 |
| `--max-open-runs N` | `64` | k-way mergeで同時にopenするrun数の上限。 |
| `--keep-temp` | なし | 処理後に一時ファイルを削除せず残します。デバッグ用です。 |

## book_with_master_to_think_sfens.py

開始局面が分からない定跡について、入力定跡内の手のつながりから開始候補を検出し、各候補から leaf まで辿ります。マスター定跡を平手初期局面から辿って開始候補に到達できれば、その手順と入力定跡側の手順をつないで `startpos moves ...` として出力します。到達できない場合は `sfen ... moves ...` のまま出力します。

```bash
py makebook/book_with_master_to_think_sfens.py master.db input.db think_sfens.txt
py makebook/book_with_master_to_think_sfens.py master.ybb input.ybb think_sfens.txt
```

master と input は、それぞれ独立に `.db` または `.ybb` を指定できます。定跡の評価値は使わず、同一局面・先後反転局面はまとめ、leaf ごとに代表手順を一つ出します。leaf は、入力定跡内に子局面がない登録局面です。元の入力や master は変更せず、正常終了時に出力先を置き換えます。

同じ leaf に複数の開始候補から到達できる場合は、入力定跡の探索で最初に到達した候補からの手順を使います。その候補がマスターに繋がらなければ、別の候補からは繋がる場合でも `sfen` 形式になります。

手のつながりに循環があり開始候補がない部分は、その部分から代表局面を一つ選んで leaf まで辿ります。代表局面と同じ循環内のいずれかの局面がマスターから到達可能なら、その局面から代表局面へ辿る手順もつないで出力します。循環しかなく leaf に到達できない部分は出力されません。ログの `cycle seeds` とマスターでの `roots matched` / `unmatched` を確認できます。

`startpos` 手順では、盤面・持ち駒・手番が同じ局面に戻る区間を省きます。入力定跡側に循環がない場合でも、マスター側の手順と入力側の手順が重なっていれば、同じ局面を再訪する区間を省きます。最終局面は保たれますが、手数と途中の履歴は元の経路から変わります。これは同じ局面が２回現れた時点で千日手扱いする処理で、leaf に到達する前に打ち切られるのを避けるためです。

入力定跡に leaf が一つもない場合は空のファイルを出力し、マスターの読み込み・探索を省略します。この場合はマスターファイルを開けることだけを確認し、内容の検証はしません。

局面は 32 バイトの PackedSfen、指し手は 16 ビット、局面番号・辺は 32 ビットの配列でオンメモリに保持します。マスター定跡の逆辺索引を作り、開始候補から逆向きに到達できる範囲を求めてから、平手初期局面側からその範囲を探索します。全候補を扱うため、1 つの候補と接続できた時点では探索を打ち切りません。SQLite は使用しません。

逆辺索引を作るため、マスターの全登録手を調べます。開始候補に循環があり、そこから leaf を出力する場合は、循環内の候補を探すため入力定跡側にも一時的な逆辺索引を作り、マスター読み込み前に解放します。leaf を出力しない循環だけの場合、この入力側の索引は作りません。入力全体と探索用配列に加え、ソート時に一時的な配列も必要なため、巨大定跡では 64 ビット Python と十分な空きメモリが必要です。ログに逆辺ソート用配列のサイズを表示しますが、これはピークメモリ全体ではありません。`--progress-interval 0` で途中経過の表示を抑制できます。`--search-mode forward` を指定するとマスター側の逆辺索引も全辺の事前構築も行わず、マスターを平手側から片方向に辿り、訪れた局面だけ展開します。どちらが速いかは定跡の形と開始候補によって異なります。

実データでの片方向・双方向の比較は [検証結果](docs/book-with-master-benchmark.md) を参照してください。

## book_to_think_sfens.py

やねうら王定跡DBから、定跡ツリーの leaf 局面を BookMiner 用の `think_sfens.txt` 形式で書き出します。

`peta next` と違い、このスクリプトは評価値を見ません。定跡DB内の全候補手を辿り、子局面が定跡DB内に1つも存在しない book leaf 局面を `startpos moves ...` 形式で出力します。そのため、入力DBが peta shock 化されている必要はありません。

デフォルトでは、leaf 局面に登録されている指し手は出力手順に含めません。leaf の各候補手を1手指した先、つまり定跡DBの外へ出た局面まで出力したい場合だけ `--include-leaf-moves` を指定します。

基本形:

```bash
python3 book_to_think_sfens.py user_book.db ../BookMiner/book/think_sfens.txt
python3 book_to_think_sfens.py user_book.ybb ../BookMiner/book/think_sfens.txt
```

出力先を省略した場合は、`../BookMiner/book/think_sfens.txt` に書き出します。

```bash
python3 book_to_think_sfens.py user_book.db
```

開始局面を指定する場合は、`--roots` に `startpos moves ...` 形式または `sfen ... moves ...` 形式のファイルを渡します。

```bash
python3 book_to_think_sfens.py user_book.db --roots roots.txt
```

通常は同一局面への重複経路を1つにまとめ、180度反転した局面も同一視して定跡DBを引きます。反転局面を同一視したくない場合は `--no-flip-lookup` を指定します。

既存の `think_sfens.txt` に追記する場合:

```bash
python3 book_to_think_sfens.py user_book.db --append
```

leaf 局面の候補手まで使う場合:

```bash
python3 book_to_think_sfens.py user_book.db --include-leaf-moves
```

オプション:

| オプション | 既定値 | 意味 |
| --- | ---: | --- |
| `--roots FILE` | なし | 開始局面ファイル。省略時は平手の `startpos` から辿ります。 |
| `--append` | off | 出力ファイルを上書きせず、末尾へ追記します。 |
| `--include-leaf-moves` | off | book leaf 局面の候補手を1手指した先の局面まで出力します。 |
| `--no-flip-lookup` | off | 180度反転したSFENでのDB lookupを行いません。 |
| `--skip-illegal` | off | DB内に非合法手があっても停止せず、その指し手を無視します。 |
| `--sfen-output FILE` | なし | leaf の ply付きSFENも別ファイルへ書き出します。 |
| `--progress-interval N` | `10000` | N局面展開ごとに進捗を表示します。`0` で無効です。 |

## convert_to_apery.py

やねうら王定跡DBを Apery定跡へ変換します。

```bash
python3 convert_to_apery.py input.db output.bin
python3 convert_to_apery.py input.ybb output.bin
```

入力:

- やねうら王定跡DB `.db` / `.ybb`

出力:

- Apery定跡 `.bin`

変換時は、各局面の `book_key` を計算し、Apery定跡のレコード形式で出力します。候補手は `move_count` 降順、`value` 降順に並べます。`move_count` が `65535` を超える場合は `65535` に丸めます。

## convert_from_apery.py

Apery定跡をやねうら王定跡DBへ変換します。

```bash
python3 convert_from_apery.py input.bin output.db
python3 convert_from_apery.py input.bin output.ybb
```

入力:

- Apery定跡 `.bin`

出力:

- やねうら王定跡DB `.db` / `.ybb`

`Apery定跡` は ponder を持たないため、変換時に次局面の定跡 bestmove を ponder として補完します。局面探索は初期局面から行い、同じ局面に複数の手順で到達した場合は、探索で見つかった最短の手数で出力します。

オプション:

| オプション | 既定値 | 意味 |
| --- | ---: | --- |
| `--unreg-depth N` | `1` | 定跡未登録局面を何手先まで探索するか。0以上を指定します。旧やねうら王実装の既定値に合わせています。 |

## 互換性確認

これらのスクリプトは、テスト用の定跡DBで旧やねうら王 `makebook` 実装と byte 単位の一致を確認しています。

- `from_sfen.py`
- `merge.py`
- `sort.py`
- `convert_to_apery.py`

`convert_from_apery.py` は、合法手生成順の差を避けるため、局面探索の合法手を USI 文字列順にソートしています。ponder は探索後に手数を除く局面で検索するため、異なる手順や循環で同じ局面に到達する場合にも補完されます。
