# GenSfen

`gensfen.py`は、教師局面の生成を行うためのスクリプトです。

USIプロトコル対応のエンジン(特にやねうら王)を用いて教師データの生成を行います。

全エンジンペアの `readyok` を待ってから対局を開始します。起動中は `Game Match`、その後は `Generate` に進捗を表示します。固定の起動間隔は設けていません。

探索時は、開始局面とそこから現在までの手順を `position startpos moves ...` または
`position sfen <開始局面> moves ...` の形でエンジンに渡します。開始局面集に含まれる
手順も保持するため、エンジンはその履歴を千日手判定に利用できます。pack・hcpe3の両方に適用し、
二段階探索でも同じ手順を渡します。開始局面までの手順を教師レコードに追加する変更ではありません。

通常の千日手は引き分け、連続王手の千日手は王手を続けた側の負けとして、その時点で対局を終了します。
pack・hcpe3とも、手数上限による引き分けより先にこの判定を行います。

教師生成中にSSH接続やエンジンとの通信が切断された場合、途中の対局は保存せず破棄します。
その対局スレッドを停止し、両エンジンを終了処理します。自動再接続・自動再起動は行いません。
メモリ不足などで切断した際に、エンジンを追加起動して負荷を増やすことを避けるためです。
ほかの正常な対局は継続します。自動実行で目標局面数に達する前に全対局が停止した場合は、エラー終了します。
終了時は`stop`・`quit`を送信して最大5秒待ち、その後も終了しない場合にローカルプロセスを強制終了します。
SSHが既に切断されている場合や強制終了した場合は、リモートプロセスの終了は保証できません。
接続切れが発生した場合は、ログとリモート側のプロセス状態を確認してください。
pack・hcpe3の両方で自動的に有効です。通信切断以外のプログラム例外は自動再試行しません。
通信が終了せず応答待ちのままになる障害に備える場合は、SSHの`ServerAliveInterval`と
`ServerAliveCountMax`も指定してください。応答待ち自体に本スクリプト独自のタイムアウトは設けていません。

探索結果にPVがある場合、`bestmove`に対応するPVの評価値を教師に使います。対応する評価値が見つからない場合や、不正・非合法な指し手が返った場合は途中の対局を破棄し、そのworkerを停止します。PVを出さずscoreだけを返すエンジンでは、そのscoreとbestmoveの対応を検証できませんが、従来の互換性のため受け付けます。`lowerbound` / `upperbound`付きの評価値も使用します。

DL系の探索部(例えば、dlshogiやふかうら王)での教師生成は考慮していません。その場合、dlshogiのselfplayを用いるのがお勧めです。


## 本スクリプトの使い方

`gensfen.py` は、どのフォルダから起動しても `GenSfen` フォルダを基準に設定・開始局面・エンジンの相対パスを解決し、教師データとログもそのフォルダ内に出力します。YOSC のルートからは `py GenSfen/gensfen.py` のように実行できます。

生成局面数を指定して自動実行する場合は、次のように起動します。

```powershell
python gensfen.py --positions 10000000
```

`g`の入力なしで生成を開始し、今回の実行で保存した教師局面数が指定値に達すると自動終了します。
pack・hcpe3ともに対応し、開始局面までの手順や破棄した対局は局面数に含めません。
勝敗が確定した対局単位で保存するため、最後に保存する1対局分だけ指定値を超える場合があります。
目標到達後、ほかの実行中の対局は停止・破棄し、出力ファイルを閉じます。
`--positions`には正の整数を指定してください。省略した場合は従来の対話モードです。

開始局面ファイルはエンジン起動前にメモリへ読み込みます。`Read Sfens` に読み込みの進捗、速度、残り時間の目安を表示します。進捗は読み込んだバイト数で示します。YBBはバイナリのまま保持し、開始局面を取り出すときにSFENに変換します。追加の巨大なシャッフル配列を作らず、重複なくランダムな順序で使用します。

複数のファイルを連続生成するには `--loop` を指定します。例えばリポジトリのルートから次のように実行すると、各500万局面以上のファイルを10個作ります。

```powershell
py GenSfen/gensfen.py --positions 5000000 --nodes 1000000 --loop 10
```

出力名は `hcpe3_日時_ノード数-目標局面数pos-part番号.hcpe3` の形式です（例: `hcpe3_20261028110157_1000000-5Mpos-part54.hcpe3`）。`M` は100万局面を表し、100万の整数倍でない場合は局面数をそのまま表示します。pack形式は `.pack` になります。

対局の途中ではファイルを分けないため、各ファイルの局面数は指定値を多少超えることがあります。ファイル切り替え時にエンジンは再起動しません。Ctrl+C で生成を停止できます。完了した対局は保存され、対局途中のデータは破棄されます。開始局面ファイルはエンジン起動前に確認し、見つかったパスを表示します。


`--positions`指定時は `Generate` バーにファイルごとの保存済み局面数、速度と残り時間の目安を表示します。対局途中の局面は保存済み局面数に含まれません。workerが途中で停止した場合はログに理由を表示します。ETAは現在のファイルの保存済み局面数と経過時間から求めた平均速度で計算します。序盤はデータが少ないため変動します。ファイルが切り替わるとバーは次のファイルの進捗に切り替わります。

探索ノード数とMultiPV数も指定できます（以下は通常のhcpe3生成の例です）。

```powershell
python gensfen.py --positions 10000000 --nodes 1000000 --multipv 4
```

`--nodes`は設定ファイルの`NODES`、`--multipv`は`MULTIPV`を今回の実行だけ上書きします。
どちらも正の整数を指定し、省略した項目は設定ファイルに従います。設定ファイル自体は変更しません。
`--positions`なしの対話モードでも使えます。pack形式では従来どおりMultiPVは1です。
二段階探索の設定は変更しないため、通常のMultiPV探索には設定ファイルの`HCPE3_POLICY_NODES`を0にしてください。

自動実行・対話モードともに、エンジン起動前に実際に使用する`NODES`と`MULTIPV`などを表示します。
コマンドライン指定を省略した場合も、設定ファイルまたは既定値から確定した値を表示します。
二段階探索では通常の`MULTIPV`ではなく、`BEST_MULTIPV = 1`と事前探索のノード数・MultiPV数を表示します。

スクリプト起動後に
- `g`コマンド(`gensfen`)で教師棋譜の生成を開始します。
- `q`コマンド(`quit`)で終了します。このとき教師データは自動保存されます。
- `p`コマンド(`pause`)で生成を一時停止します。(完全に一時停止状態になるのに現在の局面の探索が終了する必要があるので、数分かかることがあります。) スクリプトは終了しません。CPU負荷が一時的に0%近くになります。再度`p`コマンドを実行すると教師生成を再開します。

既定では、ここで生成した教師データはpack形式となります。`kif`フォルダに保存されていきます。

このpack形式は、`../teacher/convert_teacher.py`スクリプトによってhcpe形式に変換することができ、dlshogiの学習スクリプトである`train.py`でそのまま用いることができます。

`settings/gensfen-settings.json5`で`"OUTPUT_FORMAT": "hcpe3"`を指定すると、MultiPV探索の候補手からHCPE3の`MoveVisits`を作り、`.hcpe3`ファイルへ直接保存できます。

## 本スクリプトの設定

`settings/gensfen-settings.json5`の設定に従って教師を生成します。

最初に`settings/gensfen-settings-sample.json5`を`settings/gensfen-settings.json5`にコピーし、自分の環境に合わせて編集してください。`gensfen-settings.json5`はローカル実設定なのでGit管理対象外です。

思考エンジンのPATHや、教師生成の時の探索ノード数などはここに書きます。

思考エンジンのエンジンオプションは、(やねうら王系であるなら)思考エンジンの実行ファイルと同じフォルダに`engine_options.txt`を配置し、そこに書くことで済ませておいてください。

以下、`engine_options.txt`の例。(やねうら王V9.00の場合)

```C++
option name Threads type spin default 1 min 1 max 128
option name USI_Hash type spin default 128 min 1 max 33554432
option name USI_Ponder type check default false
option name Stochastic_Ponder type check default false
option name NetworkDelay type spin default 120 min 0 max 10000
option name NetworkDelay2 type spin default 1120 min 0 max 10000
option name MinimumThinkingTime type spin default 2000 min 1000 max 100000
option name SlowMover type spin default 100 min 1 max 1000
option name MaxMovesToDraw type spin default 0 min 0 max 100000
option name DepthLimit type spin default 0 min 0 max 2147483647
option name NodesLimit type spin default 0 min 0 max 9223372036854775807
option name EvalDir type string default eval
option name GenerateAllLegalMoves type check default false
option name EnteringKingRule type combo default CSARule27 var NoEnteringKing var CSARule24 var CSARule24H var CSARule27 var CSARule27H var TryRule
option name USI_OwnBook type check default true
option name NarrowBook type check default false
option name BookMoves type spin default 16 min 0 max 10000
option name BookIgnoreRate type spin default 0 min 0 max 100
option name BookFile type combo default no_book var no_book var standard_book.db var yaneura_book1.db var yaneura_book2.db var yaneura_book3.db var yaneura_book4.db var user_book1.db var user_book2.db var user_book3.db var book.bin
option name BookDir type string default book
option name BookEvalDiff type spin default 30 min 0 max 99999
option name BookEvalBlackLimit type spin default 0 min -99999 max 99999
option name BookEvalWhiteLimit type spin default -140 min -99999 max 99999
option name BookDepthLimit type spin default 16 min 0 max 99999
option name BookOnTheFly type check default false
option name ConsiderBookMoveCount type check default false
option name BookPvMoves type spin default 8 min 1 max 246
option name IgnoreBookPly type check default false
option name FlippedBook type check default true
option name DrawValueBlack type spin default -2 min -30000 max 30000
option name DrawValueWhite type spin default -2 min -30000 max 30000
option name PvInterval type spin default 10000000 min 0 max 10000000
option name ResignValue type spin default 99999 min 0 max 99999
option name ConsiderationMode type check default false
option name OutputFailLHPV type check default true
option name FV_SCALE type spin default 36 min 1 max 128
```

⚠ 以下のオプションについて気をつけること。

- `FV_SCALE`は、評価関数ファイルに応じた値にする。
- `BookFile`は、`no_book`を指定し、定跡を用いないようにする。
- `Thread`は、`1`にしてCPUの論理スレッド数だけエンジンを起動する。(このほうが並列化効率が良い)
- `USI_Hash`は、PCの物理メモリが足りる程度に調整。(確保できる範囲でなるべく大きく確保したい)
- `MaxMovesToDraw`は、0を指定。(手数による引き分けの判定はGenSfenのスクリプト側で行うため)
- `NodesLimit`は、指定しても無視される。(USIプロトコルの`go nodes`コマンドを使うが、やねうら王では、`go`コマンドで`nodes`が指定されている時、NodesLimitを無視する)
- `PvInterval`は、大きな値(例えば`10000000`)に設定して、出力されないように抑制したほうがスクリプトの負荷が下がって良い。
- `MultiPV`は、`engine_options.txt`で設定してはならない。やねうら王V9.00以降では、このファイルで設定したオプション値はUSIプロトコルの`setoption`コマンドによって変更できないので、GenSfenのスクリプト側から`MultiPV`を変更できなくなる。pack出力では`MultiPV=1`、HCPE3直接出力では事前policy探索なしの場合に`settings/gensfen-settings.json5`の`MULTIPV`を使う。

## 出力形式

出力形式は、`GenSfen/settings/gensfen-settings.json5`に書く`OUTPUT_FORMAT`で指定します。省略時は従来どおり`pack`です。

`GenSfen/settings/gensfen-settings-sample.json5`の例:

```json5
{
    // 従来形式。kif/*.packに保存し、../teacher/convert_teacher.pyでHCPEへ変換する。
    "OUTPUT_FORMAT": "pack",

    // または、MultiPVからHCPE3を直接生成する。
    // "OUTPUT_FORMAT": "hcpe3",
}
```

`pack`出力では`MultiPV`は常に1に設定されます。強いエンジンで通常のNNUE教師局面を大量生成し、あとから`../teacher/convert_teacher.py`でHCPE化する用途に向いています。

エンジンがUSIの`score mate N`を返した場合、評価値はやねうら王本体と同じく`32000 - N`へ変換して保存します。例えば`score mate 1`は`31999`、`score mate -3`は`-31997`になります。最終的な書き出し時には従来どおり`pack`出力なら`[-32000, 32000]`、HCPE3出力なら`[-32767, 32767]`へclampされます。

`hcpe3`出力では、各局面でMultiPV探索を行い、候補手の評価値をsoftmaxしてHCPE3の`MoveVisits.visitNum`に変換します。1局が完了するごとに1局分のHCPE3 recordを書き出し、`flush()`と`fsync()`を行います。

`HCPE3_POLICY_NODES`を指定すると、bestmoveとevalを決める通常探索とは別に、policy候補手生成用の事前MultiPV探索を行います。この場合、先に事前MultiPV探索で`MoveVisits`用の候補手を集め、そのあと`NODES`側の通常探索で`selectedMove16`と`eval`を確定します。

事前policy探索を使う場合の扱い:

- 事前policy探索でbestmoveが通常探索と異なっても、`selectedMove16`は通常探索のbestmoveのままにする。
- `eval`も通常探索のbestevalのままにする。
- 事前policy探索のbestmove/evalは、`selectedMove16`や`eval`の更新には使わない。
- 事前policy探索の候補手scoreは、通常探索のbestmoveなら通常探索のbestevalに差し替え、それ以外の手は最大でも`besteval - 1`にclipする。
- 通常探索のbestmoveが事前policy探索の候補手に含まれていない場合は、`MoveVisits`の候補手集合に追加する。
- `MoveVisits.visitNum`は、事前policy探索の候補手評価値から従来通りsoftmaxで作る。

HCPE3直接出力に関係する設定項目:

| 設定 | 既定値 | 説明 |
|---|---:|---|
| `MULTIPV` | `1` | HCPE3出力時に要求する候補手数。pack出力では無視され、1になる。`HCPE3_POLICY_NODES > 0` の場合、`NODES`側の探索はMultiPV 1になり、この値は事前policy探索なしの場合だけ使う。 |
| `HCPE3_POLICY_NODES` | `0` | 事前policy探索のノード数。0なら事前policy探索なしで、従来通り`NODES`の探索結果から`MoveVisits`を作る。 |
| `HCPE3_POLICY_MULTIPV` | `MULTIPV` | 事前policy探索時に要求する候補手数。`HCPE3_POLICY_NODES > 0` のときだけ使う。 |
| `HCPE3_VISITS_SUM` | `65535` | 1局面の候補手visit数の合計。uint16上限の65535を超えない。 |
| `HCPE3_VISIT_SMOOTHING` | `false` | `true`の場合だけ全候補に最低1visitを与える。既定では整数化で0visitになる候補もそのまま保存する。 |
| `HCPE3_TEMPERATURE` | `100.0` | 評価値softmaxの温度。0以下なら最良候補へ全visitを寄せる。smoothing有効時は他候補の最低1visitを残す。 |
| `HCPE3_MATE_SCORE` | `32000` | USIの`score mate N`を評価値へ写像するときの基準値。既定ではやねうら王本体と同じく`32000 - N`になる。 |
| `HCPE3_RESIGN_EVAL` | 未指定 | 指定時、実着手側の評価値が`-abs(value)`以下なら、その手を記録したあと投了扱いにする。 |

事前policy探索を使う設定例:

```json5
{
    "START_SFENS_PATH": "settings/startpos-sfens.txt",
    "MAX_GAME_PLY": 320,
    "NODES": 1000000,

    "OUTPUT_FORMAT": "hcpe3",
    "HCPE3_POLICY_NODES": 500000,
    "HCPE3_POLICY_MULTIPV": 30,
    "HCPE3_VISITS_SUM": 65535,
    "HCPE3_TEMPERATURE": 100.0,
    "HCPE3_MATE_SCORE": 32000,
    "HCPE3_RESIGN_EVAL": 1000,

    "ENGINE_SETTING":
    [
        {
            "path":"engines/suisho10/YO901tune.exe",
            "name":"YO901tune",
            "multi":32
        },
    ]
}
```

HCPE3直接出力の`MoveVisits`は、dlshogi本体のMCTS自己対局における実訪問回数ではありません。NNUE系USIエンジンのMultiPV評価値から作った疑似的な方策分布です。

## 探索中の局面をPSVに採集する

やねうら王を `ENABLE_SEARCH_TREE_SAMPLING` 付きでビルドし、対応する評価関数とともに配置します。採集専用の設定を `settings/gensfen-settings.json5` に記述します。通常生成用の `ENGINE_SETTING` はそのまま残せます。

```json5
{
    "START_SFENS_PATH": "settings/startpos-sfens.txt",
    "MAX_GAME_PLY": 320,
    "NODES": 1000000, // 通常のpack/hcpe3用
    "OUTPUT_FORMAT": "search_psv",
    "SEARCH_PSV_NODES": 200000, // サンプリング用の1手あたりの探索ノード数
    "SEARCH_PSV_OUTPUT_DIR": "teacher",
    "SEARCH_PSV_BASE_NAME": "searchtree",
    "SEARCH_PSV_SAMPLE_RATE": 0.0085,
    "SEARCH_PSV_POSITIONS_PER_ENGINE": 100000000,
    "SEARCH_PSV_ENGINE_SETTING": [
        { "path": "engines/sampler/YaneuraOu.exe", "name": "sampler", "multi": 16 }
    ]
}
```

`multi` は並列対局数です。1対局あたり2エンジンを起動し、それぞれ異なるファイルに出力します。上の例では32プロセス・32ファイル、各ファイル約1億局面です。サンプリング確率は `0 < p <= 1` です。SSH経由のエンジンはこのモードでは使えません。

`OUTPUT_FORMAT` を設定するか、コマンドラインで切り替えます。採集モードは自動で対局を開始し、全ファイルが目標局面数に達すると終了します。

```sh
python GenSfen/gensfen.py --output-format search_psv
# 各エンジンの目標を一時的に変更する場合
python GenSfen/gensfen.py --output-format search_psv --positions 1000000
# 採集用の1手あたりの探索ノード数を一時的に変更する場合
python GenSfen/gensfen.py --output-format search_psv --nodes 300000
# 各500万局面のPSVを合計100ファイル生成
python GenSfen/gensfen.py --positions 5000000 --nodes 10000 --loop 100 --search_psv
```

採集モードの探索ノード数には `SEARCH_PSV_NODES` を使い、通常の `NODES` とは別に設定します。開始局面には通常のgensfenと同じ `START_SFENS_PATH` を使います。YBBから末端局面と評価値による絞り込みを行いたい場合は、後述の `yanebook2startsfen.py` で開始局面集を作成してください。

出力ファイル名は `ベース名-実行開始日時-連番.psv` です。既存ファイルは上書き・追記せず、未使用の連番を選びます。ファイルサイズで局面数を監視するため、目標を多少超えます。`--search_psv` は `--output-format search_psv` と同じです。`--loop` はファイルの総数を指定し、各ファイルが `--positions` の局面数に達するよう生成します。指定しない場合はエンジンごとに1ファイル生成します。生成するファイルが残っていれば、目標に達したエンジンは新しいファイルへ切り替えます。割り当てるファイルがなくなった側は採集を停止し、対局相手が終了するまで動作します。終了時は探索を `stop` し、`bestmove` を受け取ってから `quit` して書き込みの完了を待ちます。`--multipv` はこのモードでは使えません。

出力は1局面40バイトのPSVで、評価関数の静的評価値を格納します。`move` は0、`game_result` は不明を表す仮値として0です。実際の引き分けと区別できないため、対局結果を用いた学習にはそのまま使わないでください。必要に応じて評価値をre-evalします。

## HCPE3生成の使い方

HCPE3を生成するときは、`GenSfen`フォルダをカレントディレクトリにして実行します。

```bat
cd GenSfen
python gensfen.py
```

起動したら、プロンプトで`g`を入力すると生成を開始します。停止するときは`q`を入力します。`p`で一時停止/再開できます。

```text
[Q]uit [G]ensfen [P]ause [H]elp> g
...
[Q]uit [G]ensfen [P]ause [H]elp> q
```

`OUTPUT_FORMAT`を`hcpe3`にしている場合、1局の対局シミュレーションが完了するたびに、その1局分のHCPE3 recordが`.hcpe3`ファイルへ追記されます。出力ファイル名はpack出力と同じく自動生成され、`hcpe3/hcpe3_日時_NODES.hcpe3`になります。

生成を分けて保存したいときは、`gensfen.py`を実行し直してください。実行ごとに日時つきの別ファイルが作られます。

最小限の設定例:

```json5
{
    "START_SFENS_PATH": "settings/startpos-sfens.txt",
    "MAX_GAME_PLY": 320,
    "NODES": 1000000,

    "OUTPUT_FORMAT": "hcpe3",
    "MULTIPV": 1,

    "ENGINE_SETTING":
    [
        {
            "path":"engines/suisho10/YO901tune.exe",
            "name":"YO901tune",
            "multi":16
        }
    ]
}
```

`ENGINE_SETTING[].multi`は並列に走らせる対局数です。GenSfenは1対局につき先手側・後手側の2つのengine processを起動するため、上の例ではおおむね32個のengine processが起動します。エンジン側の`Threads`は通常`1`にして、CPU論理スレッド数とメモリ量に合わせて`multi`と`USI_Hash`を調整します。

HCPE3生成時の典型的な調整項目:

- 事前policy探索を使わない場合、`MULTIPV`を増やすとpolicy候補は増えますが、探索は重くなります。
- `NODES`を増やすと評価値と候補手の質は上がりやすいですが、生成速度は落ちます。
- `HCPE3_POLICY_NODES`を指定すると、先に別ノード数・別MultiPV数でpolicy候補手だけを集め、そのあと`NODES`のMultiPV 1探索でbestmove/evalを決めます。この場合、通常の`MULTIPV`は使いません。
- `HCPE3_TEMPERATURE`を小さくすると最善候補にvisitが寄り、大きくすると候補間のvisitが平坦になります。
- 最善候補との評価値差による候補手の除外は行いません。
- `HCPE3_RESIGN_EVAL`を指定すると、評価値が負側に大きく傾いた局面で投了扱いにできます。

エンジン側の`engine_options.txt`には`MultiPV`を書かないでください。GenSfenが`OUTPUT_FORMAT`に応じて`setoption name MultiPV value ...`を送ります。

## 対局開始局面について

教師生成時の対局開始局面は、`settings/gensfen-settings.json5`に`START_SFENS_PATH`で開始局面を書いたファイルのPATHを指定します。

開始局面集には `.txt` のほか、やねうら王バイナリ定跡形式の `.ybb` も指定できます。YBBの各レコードを開始局面として使用し、指し手は使用しません。手数が0の局面は1手目として扱います。
YBBは局面と手数だけを保持し、そこまでの着手履歴は保持しません。開始局面に至る手順も千日手判定に使いたい場合は、`startpos moves ...` を記載したテキスト形式を使ってください。

BookMinerの`think_sfens.txt`も使用できます。各行のカンマ以降にある`book_extend_ply`、`eval_limit`、`game_ply_limit`などの付加情報は無視し、カンマより前の局面・手順だけを使用します。付加情報をエンジンに送信したり、教師生成の設定として適用したりはしません。

最初に`settings/startpos-sfens-sample.txt`を`settings/startpos-sfens.txt`にコピーし、開始局面集合を書き換えてください。`startpos-sfens.txt`はローカル実データなのでGit管理対象外です。

このファイルは、USIプロトコルの`position`コマンドの文字列で書くことができます。つまり、SFEN形式や`startpos`などが使えます。

例
```C++
// 平手の開始局面
startpos

// 平手の開始局面から76歩を指した局面
startpos moves 7g7f

// 平手の開始局面をSFEN形式で表現したもの。
sfen lnsgkgsnl/1r5b1/ppppppppp/9/9/9/PPPPPPPPP/1B5R1/LNSGKGSNL b - 1

// 平手の開始局面をSFEN形式で表現したものから76歩を指した局面。
sfen lnsgkgsnl/1r5b1/ppppppppp/9/9/9/PPPPPPPPP/1B5R1/LNSGKGSNL b - 1 moves 7g7f
```

## 動作に必要なモジュールのインストール

> pip install cshogi json5 tqdm

## NUMAがあるときのエンジン設定について

NUMAがあると、思考エンジンを複数立ち上げたときにそれぞれのNUMAを使ってくれるとは限りません。

そこで、次のようにする方法が考えられます。

NUMA 0で実行させるためのBATファイルを用意します。

- engine0.bat

```bat
cmd.exe /c start /B /WAIT /NODE 0 YO900_AVX2.exe
```

NUMA 1で実行させるためのBATファイルを用意します。

- engine1.bat

```bat
cmd.exe /c start /B /WAIT /NODE 1 YO900_AVX2.exe
```

それぞれのNUMAで思考エンジンを40個ずつ起動したいときは、以下のように`settings/gensfen-settings.json5`に書きます。

```json5
{
    // 対局開始を行う互角局面集のファイルPATH。
    "START_SFENS_PATH": "settings/startpos-sfens.txt",

    // 対局の最大手数
    "MAX_GAME_PLY" : 320,

    // 棋譜を生成するときの探索ノード数
    "NODES" : 1000000,

    "ENGINE_SETTING":
    [
        {
            "path":"engines/suisho10/engine0.bat",
            "name":"YO901tune",
            "multi":40
        },
        {
            "path":"engines/suisho10/engine1.bat",
            "name":"YO901tune",
            "multi":40
        },
    ]
}
```

## SSH経由でエンジンを起動するとき

`settings/gensfen-settings.json5`の`"ENGINE_SETTING"`に以下のように書いて、ssh経由で思考エンジンを使うことができます。

```json
    "ENGINE_SETTING":
    [
        {
            "path":"ssh -o ServerAliveInterval=15 9950b suisho10.bat",
            "name":"YO901tune",
            "multi":32
        },
        {
            "path":"ssh -o ServerAliveInterval=15 9950c suisho10.bat",
            "name":"YO901tune",
            "multi":32
        },
    ],
```

# packからhcpe/psvへの変換

GenSfenが出力する`.pack`をHCPEへ変換する処理は、教師データ加工用の`../teacher/convert_teacher.py`で行います。

変換方法、複数`.pack`の扱い、PSVへの変換については、[`../teacher/README.md`](../teacher/README.md) の「教師データのフォーマット変換」を参照してください。

# yanebook2startsfen

`yanebook2startsfen.py`は、やねうら王の `.db` または `.ybb` 定跡ファイルから、開始局面集を作ります。出力の拡張子が `.ybb` ならバイナリ形式、それ以外ならSFENを1行ずつ書いたテキスト形式です。

定跡局面の先端局面(定跡に登録されている局面で、定跡の指し手それぞれを指したあとの局面)を書き出します。

## yanebook2startsfenの使い方

> python yanebook2startsfen user_book1.db start-sfens.txt

YOSCのルートから実行する場合、例えば次のように指定します。

```bat
py GenSfen\yanebook2startsfen.py "book.ybb" "GenSfen\settings\startpos-sfens.ybb" --eval-limit 100
```

`--eval-limit 100` は、末端に進む直前の指し手の評価値の絶対値が100以下のものだけを採用します。省略すると評価値による制限はありません。評価値のない指し手は、絞り込みを指定した場合は採用しません。同じ末端に複数の手から到達できる場合は、1つでも条件を満たせば採用します。既に定跡に登録されている局面は末端には含めません。

先手から見た評価値の範囲を非対称に指定する場合は、`--eval-min` と `--eval-max` を使います。次の例は、先手から見て **-150以上、+100以下** の末端を出力します。

```bat
py GenSfen\yanebook2startsfen.py "book.ybb" "GenSfen\settings\startpos-sfens.ybb" --eval-min -150 --eval-max 100
```

定跡に保存された手番側の評価値を先手基準に変換して判定します。下限または上限の一方だけを指定することもできます。`--eval-limit` と `--eval-min` / `--eval-max` は同時に指定できません。

YBB入力は、まずファイル全体をメモリへ読み込んでから、メモリ上の索引で末端を判定します。読み込みと末端判定の進捗は別々に表示します。DB入力は従来通り読みながら末端を判定します。YBB出力では、局面の変換・ソート・書き出しの状況も表示します。
読み込み時は入力ファイルの絶対パスとサイズ、完了時は実際に読み込んだバイト数・局面数・経過秒数を表示します。OSのファイルキャッシュに残っているデータは、ストレージの読み出し速度より速く読み込まれることがあります。

YBBの末端判定は `--threads` で並列化できます。たとえば4並列なら次のように指定します。

```bat
py GenSfen\yanebook2startsfen.py "book.ybb" "GenSfen\settings\startpos-sfens.ybb" --eval-min -150 --eval-max 100 --threads 4
```

並列処理はスレッドではなく複数プロセスで行い、入力YBBは共有メモリに1部だけ保持します。末端候補や各プロセスの作業領域にもメモリが必要です。`--threads` の既定は1で、2以上はYBB入力のみ対応します。Linuxでは共有メモリ領域 `/dev/shm` に入力ファイル全体を置ける空き容量が必要です。容量不足の場合は `--threads 1` を使うか `/dev/shm` の容量を増やしてください。
判定には盤面を180度回転して先後を反転した局面も使います。この処理は入力定跡の局面をメモリに保持するため、巨大な定跡では多くのメモリが必要です。

出力された `.ybb` を使う場合は、`settings/gensfen-settings.json5` に `"START_SFENS_PATH": "settings/startpos-sfens.ybb"` と指定してください。`.ybb` の出力では指し手を持たない通常のYBB局面レコードを使用します。

また、変換後のファイルPATHは省略できます。省略すると変換元の定跡ファイルPATHに`-startsfens.txt`をつけたものになります。


# pack形式データフォーマット

ここで紹介するpack形式は、ファイルサイズを限りなく小さくする目的でやねうらおが考案しました。

対局棋譜がほぼそのままバイナリーデータとなります。

以下では、

- `:=`は定義。左側の定義が右側に来る。
- `*`は0回以上の繰り返し
- `+`は1回以上の繰り返し
- `:` この右側に説明を書くための記号

を意味するものとします。

また、エンディアンはLE(Little Endian)であるものとします。

💡 比較的BNF記法に近い。BNF記法を参照すること。

pack形式のデータ := 対局棋譜*

対局棋譜 := 開始局面 (指し手 評価値)* 終端記号

開始局面 :=
-    0(1byte) Aperyのhcp形式の局面(32byte) game_ply(2byte) : hcp形式のデータはcshogiで直接扱える
-    1(1byte) : startpos(平手の初期局面)
-    2～(1byte) : 予約。ここは駒落ちなどの初期局面を割り当てるかも。

💡 game_plyはUSIプロトコルのpositionコマンドの末尾にあるもの。平手の開始局面ならば1。

指し手 := AperyのMove16(2byte) : cshogiで直接扱える

評価値 := 符号付き16bit整数(2byte)

終端記号 :=
- 0x0000(2byte) 終局理由(1byte) : 引き分け。
- 0x0081(2byte) 終局理由(1byte) : BLACK(先手側)の勝ち。📝 `0x0081 == (1 + (1 << 7))`
- 0x0102(2byte) 終局理由(1byte) : WHITE(後手側)の勝ち。📝 `0x0102 == (2 + (2 << 7))`

💡 指し手(Move16)としてみたときに0x0000(2byte)は将棋盤の11の駒を11に移動させる指し手なのでこのような指し手は存在しない。0x0081, 0x0102も同様。なので、指し手と区別がつく。

📝 終端記号は、hcpeのgame resultに準拠させてある。

終局理由 :=

- 0(1byte) resign : 投了。
- 1(1byte) draw : 千日手引き分け。
- 2(1byte) max moves : 最大手数による引き分け。
- 3(1byte) interrupt : (システムによる)対局の中断による引き分け。
- 4(1byte) time up : 時間切れ負け。非手番側の勝ち。
- 5(1byte) illegal move : 反則手。非手番側の勝ち。
- 6(1byte) repetition check : 連続王手の千日手による反則負け。非手番側の勝ち。

- 10(1byte) win csa24 : 入玉宣言勝ち。24点法。(31点以上)
- 11(1byte) draw csa24 : 入玉宣言による引き分け。24点法。(24点以上30点以下)
- 12(1byte) win csa27 : 入玉宣言勝ち。27点法。(先手28点、後手27点以上)
- 13(byte) win try_rule : トライルールによる宣言勝ち。

- それら以外(1byte) reserved : 予約
