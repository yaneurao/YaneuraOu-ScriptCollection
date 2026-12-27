# exp__by と Muon（Windows）

通常の `py` で起動する PyTorch 2.9 環境を使います。`--muon` は通常パラメータに AdamW、モデルが指定する行列に Muon (`match_rms_adamw`) を適用します。`--weight_decay` は両者に適用し、モデルの除外指定も尊重します。train backend 専用です。

```powershell
cd C:\shogi\YaneuraOu-ScriptCollection
py trainer/grid_search.py `
  --train-dir C:\shogi\teacher\yane\yane20261023hcpe3-suisho11plus1Mn-split20-shuffle `
  --model-root C:\shogi\model\exp__by20x256_muon `
  --network exp__by20x256 --muon --activation-checkpoint --weight_decay 0.01 --no_swa `
  --grid lr 0.0001 --grid lr_min 0.00001 --grid batchsize 128 `
  --grid batches-per-update 4 --grid val_lambda 0.0
```

新規学習の例です。既存の exp___i チェックポイントとの互換性は確認されていません。`--dry-run` はコマンドの確認用です。学習率は実験用の初期値です。

`--activation-checkpoint` は逆伝播時に中間値を再計算して GPU メモリを節約します。計算時間は増えます。BatchNorm の統計は再計算時に二重更新されません。現時点では `--use_compile` と併用できません。

# trainer.py

`trainer.py` は、`dlshogi.train` または `dlshogi.ptl` を、教師ファイル1個ずつ呼び出して学習を進めるためのラッパーです。

既定では起動場所に関係なく、`YaneuraOu-ScriptCollection` と同じ親ディレクトリにある `DeepLearningShogi` を使います。別の場所に置く場合は、`grid_search.py` と `trainer.py` のどちらでも `--dlshogi-dir D:\repos\DeepLearningShogi` のように指定できます。`--dlshogi_dir` も使用できます。

既定では `C:\shogi\teacher\yane-distill` にある `*.hcpe` / `*.hcpe3` をすべて使い、`exp___i20x256` を bfloat16 で学習します。

## 最初の教師ファイルでLRをwarmupする

`--lr-warmup` は、新規学習の最初の教師ファイル内で、LRを指定値から `--lr` まで線形に上げます。`--lr-warmup-files 4` を併用すると、最初の４教師ファイルにわたって上げます。各ファイルに warmup 区間を等分し、ファイル内は更新ごとに線形に変化します。省略すると従来どおりで、追加の教師走査やBN再計算は行いません。`--backend train` 用です。

`--lr-warmup` だけを指定すると、開始LRは `1e-7`（`0.0000001`）になります。`--lr-warmup 0.00001` のように数値を付ければ上書きできます。trainer、grid search、dlshogiのいずれも同じ指定方法です。`--grid lr-warmup` には比較する数値を明示してください。

```powershell
python trainer/trainer.py --train_dir C:\shogi\teacher\train --lr-warmup 0.00001 --lr 0.0007 --lr_min 0.00007
```

grid searchでも固定値、探索対象の両方を指定できます。

```powershell
python trainer/grid_search.py --train-dir C:\shogi\teacher\train --model-root C:\shogi\model\warmup --network exp___i15x192 --grid lr 0.0007 --grid lr-warmup 0.000001 0.00001 --grid val_lambda 0.5
```

- `0 <= lr-warmup <= lr` とします。gridではすべての組み合わせがこの条件を満たす必要があります。
- 読み込み・重複局面の集約後の件数と `batchsize`、`batches-per-update` から更新回数を計算します。最初の更新で開始LR、最後の更新で `lr` を使用します。端数の勾配蓄積も1更新として数えます。
- 更新が1回だけの場合は `lr` を使用します。完全なmini-batchが1つも作れない場合はエラーです。
- warmup 後のファイルは `lr` で開始し、残りのファイルでcosine/exponentialの減衰を行います。warmup と同数の教師ファイルなら warmup のみです。
- `--init_checkpoint` は重みのみからの新規学習なのでwarmupします。`--resume_checkpoint` による継続や2round目以降には繰り返しません。再開時にも同じ `--lr-warmup` を指定してください。
- gridの出力フォルダには指定時だけ `_warmup...` が付きます。`--summary-only` でもそのフォルダ名から復元します。

`grid_summary.csv` の `lr_start` と `lr_end` は各サブエポックについてログに記録された開始・終了学習率を示し、warmup のない場合は同じ値になります。学習率の列は通常、小数点以下10桁に丸めて揃え、小さい値や近い探索値を区別する必要がある場合は桁数を増やします。該当する情報がログにない場合は空欄です。既存のログからは `--summary-only` で再生成できます。

dlshogi側にも対応した `dlshogi/train.py` が必要です。直接実行した場合の `--lr-warmup` は、その呼び出しの最初のepochに適用されます。YOSCが初回ファイルだけに渡すことで上記の動作になります。

## 勾配クリッピング

`--clip_grad_max_norm` で勾配全体のL2ノルムの上限を指定できます。デフォルトは `10`、`0` でクリッピングを無効にします。勾配蓄積を使う場合は平均化後の勾配に適用します。負数・NaN・無限大は指定できません。

```powershell
python trainer/trainer.py --train_dir C:\shogi\teacher\train --clip_grad_max_norm 30
```

grid searchでは、通常の学習引数に次を追加して比較できます。

```powershell
--grid clip_grad_max_norm 0 10 30
```

固定値なら `--clip_grad_max_norm 30` と指定します。明示した場合のみフォルダ名に `_clip30` などが付き、CSVに `clip_grad_max_norm` 列が追加されます。`--summary-only` でも復元されます。省略した試行の上限は10です。無効化や上限の引き上げによって学習が不安定になる場合があります。

## 既定値

```txt
dlshogi_dir  = <YaneuraOu-ScriptCollection の親ディレクトリ>\DeepLearningShogi
train_dir    = C:\shogi\teacher\yane-distill
model_root   = C:\shogi\model
network      = exp___i20x256
model folder = C:\shogi\model\exp___i20x256
batchsize    = 1024
batches_per_update = 1
lr           = 0.03
lr_min       = 1e-5
lr_scheduler = cosine
amp_dtype    = bfloat16
val_lambda   = 1.0
temperature  = 1.0
hcpe_val_lambda  = val_lambda
hcpe3_val_lambda = val_lambda
start_index  = 1
use_evalfix  = True
use_swa      = True
use_compile  = False
```

LR scheduler の既定値は `cosine` です。`trainer.py` は教師ファイル1個を1 epochとして `dlshogi.train` / `dlshogi.ptl` を呼び出し、scheduler は各教師ファイルの学習後に1回進みます。
cosine では、最後の教師ファイルで `lr_min` に到達するように、周期を実質 `教師ファイル数 - 1` として扱います。

指数減衰を使う場合は `--lr-scheduler exponential` を指定します。この場合、`--lr` はround開始時のlr、`--lr_min` はround終了時のlrです。round開始時に確定している教師ファイル数から `gamma` を計算し、最後の教師ファイルの学習に使うlrが `lr_min` になるようにします。

```powershell
python .\trainer.py ^
  --lr 0.03 ^
  --lr_min 0.0001 ^
  --lr-scheduler exponential
```

`--network` の文字列はフォルダ名にそのまま使います。`exp___i20x256` を `exp_i20x256` に直すような置換はしません。

HCPE/HCPE3教師データのevalfixは既定で有効です。ファイルごとに勝敗結果から倍率とoffsetを推定し、`補正後eval = eval * scale + offset` として教師valueを補正します。評価値の中心の偏りも補正できます。無効にしたい場合だけ `--no_evalfix` を付けます。

HCPE3教師データのMoveVisitsからpolicy targetを作る温度は `--temperature` で指定できます。既定値はDeepLearningShogiと同じ `1.0` です。
これはGenSfenの `HCPE3_TEMPERATURE` とは別で、GenSfen側は生成時、`trainer.py`側は学習時に効きます。

### policy教師の混合

`--policy-mix`で、HCPE3の選択手とvisitNum分布を混ぜる比率を指定できます。既定値は`1.0`（従来の挙動）、範囲は`0`から`1`です。

```powershell
python trainer/trainer.py --network exp___i15x192 --temperature 0.1 --policy-mix 0.1
```

まず`--temperature`を適用してvisitNumから確率分布を作り、その後で次のように混ぜます。

```text
policy教師 = (1 - policy_mix) × 選択手だけの正解分布 + policy_mix × visitNumの確率分布
```

`0`なら選択手だけ、`1`ならvisitNum分布だけです。`0.1`なら選択手だけの分布90%とvisitNum分布10%を混ぜます。
選択手はHCPE3の`selectedMove16`を使用します。最大visitNumの手とは限らないため、一般には`--temperature 0`と`--policy-mix 0`は同義ではありません。
重複局面は各レコードで混合した後に平均します。hcpeの正解手、value教師、policyとvalueの損失の重み、テストの採点方法は変更しません。
既定の`--backend train`で使用できます。PTL backendでは`1`以外は未対応です。

**DeepLearningShogi側の更新とC++拡張の再ビルドが必要です。** 使用するPython環境とC++ビルド環境で、DeepLearningShogiフォルダから実行してください。

```powershell
python setup.py build_ext --inplace --force
```

gensfenの更新・教師データの再生成は不要です。dlshogiの既存キャッシュは選択手を保持していないため、`policy-mix != 1`と`--cache`の併用はできません。

## 勾配蓄積

`--batches-per-update` を指定すると、従来 backend の `dlshogi.train` に同名オプションを渡します。

```powershell
python .\trainer.py ^
  --batchsize 1024 ^
  --batches-per-update 4
```

この場合、GPUに載せるmini batchは1024のまま、4 batch分の勾配を蓄積してから1回optimizerを更新します。実効batchsizeは4096相当です。

`--batches-per-update` の既定値は1です。1のときは `dlshogi.train` にこの引数を渡さないので、従来のDeepLearningShogiでも従来どおり動きます。2以上を使うには、`dlshogi.train` 側が `--batches-per-update` に対応している必要があります。

この指定は `--backend train` 専用です。`--backend ptl` では使えません。

## HCPE / HCPE3 混在教師データ

`train_dir` に `*.hcpe` と `*.hcpe3` が混在している場合、通常は両方に `--val_lambda` が使われます。
形式ごとにvalue lossの重みを変えたい場合は、`--hcpe_val_lambda` / `--hcpe3_val_lambda` で上書きできます。

例えば、HCPEはvalueを使わず、HCPE3だけ `val_lambda=0.5` で学習する場合は以下のように指定します。

```powershell
python .\trainer.py ^
  --train_dir C:\shogi\teacher\mixed ^
  --val_lambda 0.5 ^
  --hcpe_val_lambda 0
```

`--hcpe3_val_lambda` を省略しているので、HCPE3には `--val_lambda 0.5` が使われます。明示するなら以下でも同じです。

```powershell
python .\trainer.py ^
  --train_dir C:\shogi\teacher\mixed ^
  --hcpe_val_lambda 0 ^
  --hcpe3_val_lambda 0.5
```

## 基本の使い方

1周目を最初から実行します。

```powershell
cd C:\shogi\learner
python .\trainer.py
```

既定の backend は従来の `dlshogi.train` です。checkpoint は `checkpoint-0001.pth` のように出ます。

PyTorch Lightning 版で学習する場合は `--backend ptl` を付けます。

```powershell
python .\trainer.py --backend ptl
```

PTL 版の checkpoint は `checkpoint-0001.ckpt` のように出ます。PTL 版では accuracy / loss / lr が、各 checkpoint 番号ごとに以下のようなCSVへ書き出されます。

```txt
C:\shogi\model\exp___i20x256_round2\metrics\train-0022\metrics.csv
```

## PTL とは

PTL は PyTorch Lightning のことです。PyTorch そのものとは別のライブラリで、モデルの計算部分は PyTorch のまま使い、学習ループ、checkpoint保存、ログ出力、AMP、GPU設定、分散学習などの周辺処理を整理して扱うための枠組みです。

通常の PyTorch では、以下のような処理を学習スクリプト側で細かく書きます。

- データを読む
- forward / loss計算をする
- backward する
- optimizer を進める
- scheduler を進める
- validation する
- checkpoint を保存する
- 中断から再開する
- loss や accuracy をログに出す

PyTorch Lightning では、この「学習の進行管理」を Lightning 側に任せます。dlshogi の `ptl.py` は、この Lightning 形式で書かれた学習スクリプトです。

### PTL のメリット

このラッパーで PTL を使う主なメリットは以下です。

- `metrics.csv` に train / validation の loss や accuracy を残しやすい
- checkpoint が Lightning 形式になり、学習状態をまとめて保存しやすい
- AMP や bfloat16 の指定が整理される
- `torch.compile` との組み合わせを設定ファイル経由で扱いやすい
- 将来的に複数GPUや分散学習へ広げやすい
- 学習ループの細かい処理を Lightning 側に寄せられるので、設定変更に強い

一方で、PTL 版の checkpoint は `.ckpt` になり、従来の `train.py` 版の `.pth` とは形式が違います。このラッパーでは、train.py 版で1周完了した `.pth` をモデル初期値として読み、2周目から PTL 版へ移れるようにしています。

### train.py 版と PTL 版の使い分け

従来の `train.py` backend は、dlshogi の古くからある学習方式です。ログ形式や checkpoint 形式がこれまでの運用と近く、単純に動かすにはわかりやすいです。

PTL backend は、ログや checkpoint 管理をきれいにしたい場合、`torch.compile` を試したい場合、今後の拡張性を重視したい場合に向いています。

このラッパーでは、既定は従来の `train.py` backend のままです。PTL を使いたいときだけ `--backend ptl` を付けます。

## 途中中断からの再開

基本的には同じコマンドをもう一度実行するだけです。

```powershell
python .\trainer.py
```

最新の周が途中なら、その周の次の未完了教師ファイルから再開します。すでに checkpoint がある教師ファイルは `already done` として飛ばします。

最新の周が完了していれば、自動で次の round フォルダを作り、lr を `0.03` から再スタートします。例えば1周目が `C:\shogi\model\exp___i20x256` で完了していれば、2周目は自動で以下になります。

```txt
C:\shogi\model\exp___i20x256_round2
```

round が変わると、教師ファイルの読み込み位置は現在指定している `--train_dir` の1個目に戻ります。つまり、round2 以降で `--train_dir` を別フォルダに変更した場合、その新しい教師セットを先頭から使います。

`--rounds` 実行中に、次の round フォルダだけが作られた状態で停止した場合も、その空の round フォルダを次の開始地点として扱います。例えば `exp___i20x256_round7` が空で存在し、`round6` に最後の checkpoint がある場合、次回起動時は `round7` に対して現在の `--train_dir` の1個目から学習します。

## まとめて複数 round 回す

`--rounds N` を指定すると、`trainer.py` を `N` 回連続で呼ぶのと同じ動きをします。1回の起動で round を `N` 周進めるので、毎回手で再実行する必要がありません。

例えば round3 まで完了している状態から、追加で3周回したい場合:

```powershell
python .\trainer.py --rounds 3
```

これで round4 → round5 → round6 の3周分が順に走ります。途中の round が中断していた場合は、最初の round でその続きから再開し、残りを新しい round フォルダで進めます。

`--rounds` を省略した場合の挙動は従来と同じ（1周だけ実行）です。

注意点:

- `--resume_checkpoint`、`--init_checkpoint` は **最初の round にだけ** 適用されます。2周目以降は `--out_dir` を指定していればその試行、未指定なら `--model_root` と `--network` から自動検出した出力先 (`..._round{N+1}`) へ進みます
- 出力先やcheckpointを指定しない自動検出モードでは、途中で失敗した場合は同じコマンドをもう一度実行すれば未完了の round / 教師ファイルから再開します。`--init_checkpoint` は新規学習用なので、既存checkpointへの上書き再開はしません

## train.py 版の1周目から PTL 版の2周目へ移る

`C:\shogi\model\exp___i20x256` に train.py 版の1周目 checkpoint があり、全教師ファイル分が完了している状態で以下を実行します。

```powershell
python .\trainer.py --backend ptl
```

この場合、最新の `.pth` checkpoint をモデル初期値として使い、optimizer / scheduler は初期化して、`C:\shogi\model\exp___i20x256_round2` から始めます。

## 手動で checkpoint を指定する

特定 checkpoint から学習状態ごと再開して新しい周を始めたい場合は `--resume_checkpoint` を使います。
モデル重みだけでなく、optimizer / scheduler / checkpoint番号も再開対象です。

```powershell
python .\trainer.py ^
  --resume_checkpoint C:\shogi\model\exp___i20x256\checkpoint-0021.pth ^
  --reset_optimizer ^
  --reset_scheduler
```

既存の出力先を手動指定したい場合だけ `--out_dir` を使います。

```powershell
python .\trainer.py ^
  --out_dir C:\shogi\model\exp___i20x256_test ^
  --resume_checkpoint C:\shogi\model\exp___i20x256\checkpoint-0021.pth ^
  --reset_optimizer ^
  --reset_scheduler
```

## checkpointの重みだけ使って新規学習する

既存checkpointの重みだけを初期値にして、optimizer / scheduler / checkpoint番号 / 教師ファイル位置を新規runとして始めたい場合は `--init_checkpoint` を使います。
`--resume_checkpoint` とは同時に指定できません。

```powershell
python .\trainer.py ^
  --network exp___i15x192 ^
  --use_compile ^
  --compile_backend inductor ^
  --compile_mode reduce-overhead ^
  --train_dir C:\shogi\teacher\aobazero\aobazero20260714hcpe3_mixed-selfplay ^
  --rounds 100 ^
  --val_lambda 0.33 ^
  --init_checkpoint C:\shogi\model\old_exp_round11\checkpoint-XXXX.ckpt
```

この場合、出力先は通常通り `--model_root` と `--network` から決まり、最初のcheckpointは `checkpoint-0001.*` になります。
`--rounds` を指定している場合でも、`--init_checkpoint` が使われるのは最初のroundだけです。2周目以降は直前roundのcheckpointから通常通り継続します。
出力先フォルダに既存checkpointがある場合は、round1として新規開始できないためエラーになります。

## --start_index

`--start_index` は、その周の教師ファイルを何番目から実行するかを指定します。番号は、ソート済み教師ファイル一覧の1始まりです。

例えば `--start_index 5` なら、1から4番目の教師ファイルはこの実行では飛ばし、5番目の教師ファイルから始めます。

```powershell
python .\trainer.py --start_index 5
```

checkpoint や log の番号は詰めません。`--start_index 5` なら `train-0005.log` と `checkpoint-0005.pth` / `checkpoint-0005.ckpt` から使います。

通常の途中中断からの再開では `--start_index` は不要です。

## ログをCSVで確認する

ログ抽出も `trainer.py` だけでできます。

```powershell
python .\trainer.py --network exp___i20x256 --show_log
```

`--show_log` は学習を開始せず、`--network` から決まるモデルフォルダの `train-*.log` を読みます。同じ親フォルダに `_round2`, `_round3` などがあれば、それらもまとめて読みます。

CSVは標準出力に出し、同じ内容をカレントディレクトリの `<network>.csv` に保存します。最新ログの末尾3行も標準出力の最後にコメントとして表示します。

出力先フォルダを直接指定する場合:

```powershell
python .\trainer.py --out_dir C:\shogi\model\exp___i20x256_round2 --show_log
```

## lr / val_lambda のgrid search

`grid_search.py` を使うと、`lr` / `lr_min` / `val_lambda` / `temperature` などの全組み合わせを順に学習し、結果をCSVに集計できます。`--checkpoint` を指定するとその重みを初期値にし、省略すると各試行をランダム初期化してゼロから学習します。文字列 `none` を指定するのではなく、引数自体を省略してください。

ゼロから学習する例:

```powershell
python trainer/grid_search.py --train-dir C:\shogi\teacher\train `
  --model-root C:\shogi\model\grid_scratch --network exp___i40x512 `
  --grid lr 0.03 0.01 --grid val_lambda 0.3 0.5 --no_swa
```

`lr` と `val_lambda` の指定は引き続き必要です。`--model-root` は出力先です。既存の出力がある場合の完了済み試行のスキップやround継続は従来どおりなので、完全に新しい実験には新しい出力先を指定してください。

比較するパラメーターは `--grid 名前 値1 値2 ...` を繰り返して指定します。
名前は原則 `trainer.py` の引数から先頭の `--` を除いたものです。複数形にはしません。`evalfix` はON/OFFを指定するgrid専用の名前です。

| 名前 | 値の範囲 |
|---|---|
| `lr` | 0以上の有限な数 |
| `lr_min` | 0以上の有限な数 |
| `val_lambda` | 0～1 |
| `temperature` | 0以上の有限な数 |
| `policy-mix` | 0～1 |
| `value-loss-min-weight` | 0～1 |
| `batchsize` | 1以上の整数 |
| `batches-per-update` | 1以上の整数 |
| `evalfix` | `true`（ON）または `false`（OFF）。省略時はON |
| `evalfix-a` | 0より大きい有限な数。指定時は自動推定せず固定係数を使用 |

固定値は `--lr 0.0007`、`--val_lambda 0.5`、`--lr_min 0.00007` のように指定できます。
`lr` と `val_lambda` は学習時に固定値か `--grid` で指定する必要があります。
同じ名前の `--grid` の重複や、固定値と `--grid` の併用はエラーです。
1つの `--grid` 内で同じ値が重複しても、同じ試行は繰り返しません。
指数減衰では全組み合わせについて `0 < lr_min <= lr` が必要です。
旧複数形オプション（`--lrs`など）は廃止しました。

evalfixのON/OFFを比較する場合は、既存のコマンドに `--grid evalfix true false` を追加します。他のgrid軸との全組み合わせを実行します。

評価値を勝率へ変換する係数を固定するには、`trainer.py --evalfix-a 600` を指定します。変換は `p = sigmoid(eval / a)` で、この固定指定ではoffsetは0です。未指定時のevalfixはファイルごとに倍率とoffsetを自動推定し、`--no_evalfix` の場合は従来の約756.086496を使用します。固定値と `--no_evalfix` の併用はエラーです。テストデータの変換係数は変更しません。

自動補正は手番側基準の勝敗（勝ち1、引き分け0.5、負け0）と補正後の期待勝率の二乗誤差を最小化します。倍率は正に制限し、ログに `a`, `scale`, `offset` を出力します。推定対象が空、または評価値がすべて同じ場合は補正をスキップします。新方式にはDeepLearningShogiのC++拡張の再ビルドが必要です。既存の教師キャッシュは補正済みvalueを保持しているため、新しい補正を使う場合は再生成してください。教師ファイル自体は変更しません。

grid searchでは `--evalfix-a 600` で固定、`--grid evalfix-a 400 600 756.086496` で比較できます。`--grid evalfix-a 600` だけでも固定係数600を使用し、`--grid evalfix true` の併記は不要です。`evalfix false` を含む指定とは併用できません。フォルダ名に `_evalfixa600` のような係数を付け、CSVに `evalfix_a` 列を追加します。`--summary-only` でもフォルダ名から係数を復元します。指定のない既存フォルダの係数欄は空欄です。

この機能は対応版のDeepLearningShogiも必要です。`dlshogi/train.py` に直接 `--evalfix-a 600` を渡す場合は `--use_evalfix` は不要です。同時指定した場合も固定係数が優先されます。YOSCのPTL backendにも固定係数を渡します。dlshogi側の `--cache` / `--patch` との併用は、別係数の変換済みvalueが混入するのを防ぐためエラーとします。

```powershell
python trainer/grid_search.py --checkpoint C:\shogi\model\checkpoint.pth `
  --train-dir C:\shogi\teacher\train --model-root C:\shogi\model\grid_evalfix `
  --network exp___i40x512 --grid lr 0.0007 --grid val_lambda 0.2 `
  --grid evalfix true false
```

固定値は `--evalfix true` / `--evalfix false` でも指定できます。既存の `--no_evalfix` は固定OFFとして使えますが、`--evalfix` または `--grid evalfix` との併用はエラーです。OFFの試行ではtrainerに `--no_evalfix` を渡し、ONではtrainerのデフォルトONを利用します。

明示指定した場合だけ、試行フォルダ名に `_evalfixtrue` / `_evalfixfalse` を付け、CSVに `evalfix` 列を出力します。`--no_evalfix` 指定時も同様にOFFのフォルダを分けます。省略時のフォルダ名・学習動作は従来どおりです。
`--summary-only` では、この印のあるフォルダを検出すると引数の再指定なしで `evalfix` 列を出力します。印のない過去のフォルダはON/OFFを断定できないため、この列は空欄になります。

各組み合わせを3round学習する場合は `--rounds 3` を追加してください（デフォルト1）。各試行の1round目のフォルダに対して、2round目は `_round2`、3round目は `_round3` を付けた兄弟フォルダに保存します。同じ試行の直前roundのcheckpointを引き継ぎ、roundの開始時にはoptimizerとlrスケジュールをリセットします。CSVには1～3roundの全epochの結果を出力します。例えば教師ファイルが10個なら、1試行につき `epoch` が1～30の30行になります。

`--rounds 1 2 3` や `--rounds 1 3` も、最大値の3roundまで一度だけ学習し、途中のroundも含めて全epochを集計します。`round` と `epoch` 列で区別でき、`out_dir` はそのroundのフォルダになります。

再学習せず既存結果をround別に集計する場合:

```powershell
python trainer/grid_search.py --model-root C:\shogi\model\grid --summary-only --rounds 1 2 3
```

指定したroundに結果がなければ、その行は `status=no_log`、epochと評価指標は空欄になります。`--summary-only` で `--rounds` を省略した場合は、存在する全round・全epochを集計します。

`--rounds` は追加回数ではなく、合計の目標round数です。同じ `--model-root` と学習条件で、round1完了後に `--rounds 3` を指定すると、`continue: 1/3 rounds completed` と表示し、round2・3だけを実行します。round2まで完了していればround3だけ、round3まで完了していればスキップします。継続時は最初の `--checkpoint` に戻らず、その試行の最後に完了したroundのcheckpointを使います。完了済みroundのファイルは変更しません。未完了roundにcheckpointがある場合の途中再開は対象外で、上書きせずエラーで停止します。

同じコマンドを再実行すると、完了済みの試行は `skip completed` と表示して学習をスキップし、既存ログの全epochの結果をCSVに含めます。指定したround数と現在の教師ファイル数に対応する最終epochのログ・checkpoint・出力モデルが揃っていることを確認します。途中までのcheckpointだけでは完了扱いにせず、既存データを上書きしません。初期checkpointや教師データなどを変更して別の実験をする場合は、別の `--model-root` を指定してください。

```powershell
python .\grid_search.py ^
  --checkpoint C:\shogi\model\exp___i15x192\checkpoint-0839.pth ^
  --train-dir C:\shogi\teacher\aoba-yanennue-20260831a ^
  --network exp___i15x192 ^
  --model-root C:\shogi\model\grid_lr_val ^
  --grid lr 0.001 0.0007 0.0005 0.0003 ^
  --grid lr_min 0.00005 0.00001 ^
  --grid val_lambda 0.33 0.5 0.67 1.0 ^
  --grid temperature 1.0 0.8 ^
  --grid batchsize 1024 2048 ^
  --grid batches-per-update 1 4 ^
  --rounds 1 ^
  --use_compile --compile_backend inductor --compile_mode reduce-overhead
```

`--checkpoint` は `trainer.py` へ `--init_checkpoint` として渡します。optimizer / scheduler は引き継がず、各試行は重みだけ同じcheckpointから開始します。

各試行の出力先は以下のように自動で分かれます。

```txt
C:\shogi\model\grid_lr_val\exp___i15x192_lr0.001_val0.33_temp1
C:\shogi\model\grid_lr_val\exp___i15x192_lr0.001_lrmin0.00005_val0.33_temp1
C:\shogi\model\grid_lr_val\exp___i15x192_lr0.001_val0.33_temp0.8
C:\shogi\model\grid_lr_val\exp___i15x192_lr0.001_val0.33_temp1_bs2048_bpu4
...
```

`lr_min`, `batchsize`, `batches_per_update` も複数指定できます。grid searchの軸にせず固定値だけ指定したい場合は、`--lr_min 0.00005` / `--batchsize 4096` / `--batches-per-update 64` を使います。

集計CSVは既定では以下に出力されます。

```txt
C:\shogi\model\grid_lr_val\grid_summary.csv
```

grid searchは学習開始前に既存ログを集計し、完了済みepochをCSVへ書き出します。結果のない試行・roundだけが `no_log` になります。学習中は1秒間隔でログを確認し、epochの評価結果が出るごとに行を追加します。SWAの結果が後から出た場合は同じepochの行を更新します。学習終了・失敗時にも集計します。

CSVは一時ファイルに書いてから置き換えるため、更新途中の空ファイルを見せません。ExcelなどがCSVをロックして更新できない場合は警告を出し、学習を継続しながら再試行します。CSVを閉じれば次回更新で追いつきます。

主なCSV列の意味:

- `test_policy_accuracy`: 通常モデルのpolicy accuracy
- `test_value_accuracy`: 通常モデルのvalue / result binary accuracy
- `swa_test_policy_accuracy`: SWAモデルのpolicy accuracy
- `swa_test_value_accuracy`: SWAモデルのvalue / result binary accuracy
- `test_total_loss`: `policy loss + (1 - val_lambda) * result loss + val_lambda * value loss`
- `round`: 教師フォルダを何周目に学習したか
- `epoch`: この行のepoch番号（roundをまたぐ通算番号。旧 `final_epoch` 列から変更）

dlshogiのログに出る `test loss` は `policy_loss, result_loss, value_loss, total_loss` の順です。`grid_summary.csv` にはこのうち `total_loss` を `test_total_loss` として出力します。

各試行のaccuracy・lossは、epochごとにそのepochの値を出力します。最良epochの選別はしません。
SWAの値がまだないepochは `nan` とし、別のepochの値では埋めません。書きかけのログ行は次回の更新まで読み飛ばします。

既存ログだけを再集計したい場合:

```powershell
python .\grid_search.py ^
  --model-root C:\shogi\model\grid_lr_val ^
  --summary-only
```

`--summary-only` では `--model-root` 直下の試行フォルダを自動検出します。`*_lr0.001_val0.33_temp0.8` のようなフォルダ名から条件を復元します。古い `*_lr0.001_val0.33` 形式のフォルダは `temperature=1.0` として扱います。

`_lrmin7e-05`のような指数表記の条件も検出します。試行フォルダが1つも検出できない場合はエラーとし、既存のCSVを上書きしません。

`temperature`を固定値でも`--grid`でも指定しない場合は `1.0` だけを試します。

フォルダ名の`_temp...`は`temperature`を固定値または`--grid`で明示した場合だけ、`_pmix...`は
`policy-mix`を同様に明示した場合だけ付けます。両方省略すれば、例えば`net_lr0.001_val0.5`となります。
値が1でも明示すればタグを付けます。既存フォルダの名前は変更せず、`--summary-only`では
タグあり・なしの両形式を読み取れます。省略時の学習値はどちらも1.0のままです。

### 互角付近のvalue lossを重くする

`trainer.py --value-loss-min-weight 0.5`で、教師評価値から得た期待勝率`q`に対して
`w = a + (1 - a) * 4 * q * (1 - q)`という重みを適用します。`a`は指定値で、
範囲0～1、デフォルト1（従来通り）です。中央の重みは1、両端の重みは`a`です。
勝敗由来・評価値由来の両value lossを重み付けし、policyとテスト指標は変更しません。
evalfix有効時は補正後の教師valueを使います。対応backendは`train`です。

```powershell
python trainer/grid_search.py --checkpoint C:\shogi\model\checkpoint-0839.pth `
  --train-dir C:\shogi\teacher\train --model-root C:\shogi\model\grid_value_weight `
  --network exp___i15x192 --grid lr 0.0007 --grid val_lambda 0.5 `
  --grid value-loss-min-weight 0.25 0.5 0.75 1.0
```

明示指定時はフォルダ名に`_vlmw0.5`などを付け、CSVに`value_loss_min_weight`列を出力します。
省略時はこの列を出力しません。`--summary-only`でも、列を表示するには
`--grid value-loss-min-weight`または固定値の`--value-loss-min-weight`を明示してください。値は各フォルダから復元し、対象の絞り込みには使いません。
既存の`_vlmw`がない試行は1として扱います。

勾配蓄積時は各ミニバッチで別々に正規化せず、更新1回分の重み合計で正規化します。
`a<1`かつ勾配蓄積時は、更新対象の教師valueから重み平均だけをC++で先読みします。
逆伝播はミニバッチごとに1回で、value勾配用の追加バッファは不要です。
`a=1`の計算経路は従来通りです。DeepLearningShogi側のPython・C++・Cythonソースを更新し、
DeepLearningShogiフォルダで`python setup.py build_ext --inplace --force`を実行してください。
古いネイティブ拡張のまま重み付けと勾配蓄積を併用すると、学習開始前に再ビルドを案内して終了します。

### CSVの条件列

CSVの右端`out_dir`の直前に、教師フォルダを示す`train-dir`列を出力します。
学習前は`--train-dir`の指定値、学習ログから教師ファイルを取得できる場合はその親フォルダを使用します。
`--summary-only`でもログから復元します。ログにも引数にも情報がない場合は空欄です。

CSVの`temperature`列と`policy_mix`列は、それぞれを固定値または`--grid`で明示した場合だけ出力します。値が`1.0`だけでも明示すれば列が出ます。
`--summary-only`でも同じ条件です。これらの指定は再集計対象を絞り込むものではなく、
列の値には各試行フォルダから復元した実際の条件を使用します。

`--grid policy-mix 0 0.05 0.1 0.25 1`でpolicyの混合比率も全組み合わせで比較できます。省略時は`1.0`だけです。
例えば温度を固定し、次のように指定します（checkpoint等は自分のパスに置き換えてください）。

```powershell
python trainer/grid_search.py --checkpoint C:\shogi\model\checkpoint-0839.pth --train-dir C:\shogi\teacher\train --model-root C:\shogi\model\grid_policy_mix --network exp___i15x192 --grid lr 0.0007 --grid val_lambda 0.5 --grid temperature 0.1 --grid policy-mix 0 0.05 0.1 0.25 1
```

`policy-mix`を固定値または`--grid`で明示した場合だけ、出力フォルダ名に`_pmix0.1`のような混合比率を付け、`grid_summary.csv`に`policy_mix`列を出力します。
`--summary-only`でも復元できます。`_pmix`のない従来の試行フォルダは、従来挙動の`policy_mix=1.0`として集計します。

## SWA

SWA は既定で ON です。最後に書き出される `model-*` は SWA 済みになります。checkpoint にも SWA/EMA 側の状態が保存されます。

SWA を使わない場合だけ `--no_swa` を付けます。

```powershell
python .\trainer.py --no_swa
```

注意: 従来の `train.py` backend では教師1ファイルごとに別プロセスで `dlshogi.train` を呼びます。これは dlshogi 側の内部キャッシュや logging 設定が前回呼び出しから残らないようにするためです。`train.py` が最後に行う SWA の BatchNorm 更新は、最後の教師ファイルだけを使います。SWA の平均重み自体は学習全体で更新されますが、BN 更新を全教師で厳密に行いたい場合は追加の最終エクスポート処理が必要です。

## torch.compile

`torch.compile` は、PyTorch 2.x に入っている高速化機能です。通常の PyTorch は、モデルの各演算を順番に GPU へ投げます。`torch.compile` を使うと、PyTorch がモデルの計算グラフを解析し、複数の演算をまとめたり、GPU向けの効率のよいコードに変換したりします。

dlshogi の `exp___i20x256` のような ResNet + Transformer 系モデルでは、畳み込み、行列積、活性化関数、attention などの演算が大量に出ます。`torch.compile` がうまく効くと、GPUのカーネル起動回数やメモリアクセスが減り、学習 step あたりの時間が短くなる可能性があります。

ただし、最初の step はコンパイル処理が入るため遅くなります。速度を見るときは、開始直後ではなく、コンパイル後に数百 step 以上進んでから比較します。

`torch.compile` を使う場合は `--use_compile` を付けます。

```powershell
python .\trainer.py --backend ptl --use_compile
```

### backend とは

`torch.compile` は「モデルをコンパイルする入口」で、実際にどの方式で変換するかは backend が担当します。

代表的には以下があります。

- `aot_eager`: 互換性重視。Windowsでも動きやすいが、高速化は控えめになりやすい。
- `inductor`: PyTorch 標準の本命 backend。GPU向けに最適化されたコードを生成しやすく、大きな高速化が期待できる。

dlshogi は Windows で backend 未指定の場合、自動的に `aot_eager` を使います。これは安全寄りの設定です。一方で、速度を狙うなら `inductor` を試す価値があります。

### inductor と triton-windows

`inductor` は GPU向けの高速なカーネルを生成するときに Triton を使います。Linux版の PyTorch では Triton が自然に使えることが多いですが、Windowsでは追加で `triton-windows` が必要です。

つまり Windows で高速化を狙う場合の関係はこうです。

```txt
trainer.py
  -> torch.compile
      -> backend=inductor
          -> triton-windows
              -> NVIDIA GPU 向けの高速な処理
```

`triton-windows` を入れて `inductor` を使いたい場合は、backend を明示的に指定します。

```powershell
python .\trainer.py --backend ptl --use_compile --compile_backend inductor
```

Windows では、Inductor の既定キャッシュ `%TEMP%\torchinductor_<ユーザー名>` で `FileExistsError` が出ることがあります。このラッパーは `--compile_backend inductor` のときだけ、各学習プロセスに専用の cache dir を渡して衝突を避けます。

```txt
C:\shogi\model\<network>\_ti\<短いID>\i
C:\shogi\model\<network>\_ti\<短いID>\t
```

`i` は Inductor 用、`t` は Triton 用です。モデルフォルダ配下に置きます。学習プロセスごとに分けるので、同じモデルフォルダ内でもキャッシュ競合しにくくします。このフォルダはコンパイルキャッシュなので、学習が止まっているときなら削除しても構いません。

さらに短い場所へ置きたい場合は、実行前に `DLSHOGI_INDUCTOR_CACHE_ROOT` を指定できます。

```powershell
$env:DLSHOGI_INDUCTOR_CACHE_ROOT = "D:\tmp\dlshogi-inductor-cache"
python .\trainer.py --network exp_i_a20x256 --use_compile --compile_backend inductor --compile_mode reduce-overhead
```

また、PyTorch 2.5 + Windows では Inductor の `shape_padding` 最適化でも同じ種類の `FileExistsError` が出ることがあります。このラッパーは `--compile_backend inductor` のときだけ、子プロセスに以下を渡して `shape_padding` を無効化します。

```txt
TORCHINDUCTOR_SHAPE_PADDING=0
TORCHINDUCTOR_COMPILE_THREADS=1
DLSHOGI_PATCH_TRITON_CACHE=1
```

`TORCHINDUCTOR_SHAPE_PADDING=0` は、行列積を Tensor Core に合わせてパディングする最適化を切る設定です。速度面では少し損をする可能性がありますが、Windowsでまず安定して `inductor` を通すための回避策です。

`TORCHINDUCTOR_COMPILE_THREADS=1` は、Inductor のコンパイルを並列化しない設定です。Windows の Triton キャッシュ作成で競合しにくくするために指定しています。

`DLSHOGI_PATCH_TRITON_CACHE=1` は、このラッパーの子プロセス起動時に Triton cache の書き込み処理へ小さな互換性パッチを入れるための設定です。Triton の `FileNotFoundError` 対策です。

### Triton の生成DLLがブロックされる場合

Windows の設定によっては、`inductor` / `triton-windows` が実行時に生成する `__triton_launcher` というDLLがブロックされることがあります。

代表的なエラー:

```txt
ImportError: DLL load failed while importing __triton_launcher:
アプリケーション制御ポリシーによってこのファイルがブロックされました。
```

これは dlshogi の checkpoint や教師データの問題ではありません。Triton が GPU kernel を呼び出すために一時的な拡張モジュールを生成し、それを Python が読み込もうとしたところで、Windows Defender Application Control、Smart App Control、AppLocker、会社/組織のセキュリティポリシーなどに止められています。

SmartScreen の「アプリとファイルの確認」で止められている場合は、Windows の設定から無効化できます。

```txt
「設定」（Windowsキー + I）を開きます。
「プライバシーとセキュリティ」 > 「Windows セキュリティ」を選択します。
「アプリとブラウザーのコントロール」をクリックします。
「評価ベースの保護設定」をクリックします。
「アプリとファイルの確認」を「オフ」にします。
```

この設定をオフにすると、未評価のアプリやファイルに対する Windows の確認が弱くなります。学習後に戻すかどうかは運用方針に合わせて判断してください。

SmartScreen 以外のポリシーで止められている場合、スクリプト側だけで完全に回避するのは難しいです。対処は以下のどれかです。

- `--compile_backend inductor` をやめる
- `--use_compile` だけにして、Windows既定の `aot_eager` を使う
- セキュリティポリシーで Triton cache 配下の生成DLLを許可する
- WSL2 / Linux で学習する

安全側で動かすコマンド:

```powershell
python .\trainer.py --network exp_i_a20x256 --use_compile
```

または compile なし:

```powershell
python .\trainer.py --network exp_i_a20x256
```

### fullgraph

`--compile_fullgraph` は、モデル全体を1つのグラフとしてコンパイルする指定です。うまく通ると速くなる可能性がありますが、途中に未対応の処理があるとエラーになりやすくなります。

まずは `--compile_fullgraph` なしで動作確認し、問題なければ次に試すのが安全です。

```powershell
python .\trainer.py --backend ptl --use_compile --compile_backend inductor --compile_fullgraph
```

### compile_mode

`--compile_mode` は、コンパイル時の最適化方針です。最初は無指定、または `reduce-overhead` から試すのが無難です。

`max-autotune` 系は、コンパイル時間が長くなったり、環境によっては失敗したりすることがあるため、最初の本番投入では避けるのが安全です。

```powershell
python .\trainer.py --backend ptl --use_compile --compile_backend inductor --compile_mode reduce-overhead
```

### おすすめの試し方

まず通常の PTL 学習が動くことを確認します。

```powershell
python .\trainer.py --backend ptl
```

次に `torch.compile` を有効にします。

```powershell
python .\trainer.py --backend ptl --use_compile
```

`triton-windows` を入れているなら、`inductor` を試します。

```powershell
python .\trainer.py --backend ptl --use_compile --compile_backend inductor
```

最後に、余力があれば `fullgraph` を試します。

```powershell
python .\trainer.py --backend ptl --use_compile --compile_backend inductor --compile_fullgraph
```

速度比較は `train-*.log` の step/sec や、PTL の進捗表示を見て判断します。最初の数 step はコンパイル時間を含むので、比較対象から外します。

## Windows 環境構築

以下は `C:\shogi\DeepLearningShogi` を git clone し、`C:\shogi\learner` に `trainer.py` を置いて使う構成例です。

### 1. 必要なもの

- Windows 11 64bit
- NVIDIA GPU と新しめの NVIDIA Driver
- Visual Studio 2022 Build Tools
- Python 3.11 64bit
- Git

Visual Studio Build Tools では、少なくとも以下を入れます。

- Desktop development with C++
- MSVC v143
- Windows 10/11 SDK

入れたあと、新しい PowerShell を開いて Python を確認します。

```powershell
python --version
python -c "import platform; print(platform.architecture())"
```

複数の Python が入っている場合は、どれが使われているか確認します。

```powershell
Get-Command -All python
where.exe python
```

`cl` が見つからない場合は、スタートメニューの `Developer PowerShell for VS 2022` から実行するか、通常の PowerShell で Visual Studio の開発環境を読み込みます。パスはインストール先に合わせてください。

```powershell
&"C:\Program Files\Microsoft Visual Studio\2022\BuildTools\Common7\Tools\Launch-VsDevShell.ps1" -Arch amd64
cl
```

### 2. DeepLearningShogi を取得する

```powershell
New-Item -ItemType Directory -Force C:\shogi
cd C:\shogi
git clone https://github.com/TadaoYamaoka/DeepLearningShogi.git
cd C:\shogi\DeepLearningShogi
git pull --ff-only
```

すでに clone 済みなら `git pull --ff-only` だけでよいです。

`dubious ownership` などのエラーで git が止まる場合は、Git を実行するユーザーで以下を一度だけ実行します。

```powershell
git config --global --add safe.directory C:/shogi/DeepLearningShogi
```

### 3. Python パッケージを入れる

まず pip 周りを更新します。

```powershell
python -m pip install -U pip setuptools wheel
python -m pip install -U cython numpy pyyaml
```

CUDA 12.4 版 PyTorch の例です。使用する CUDA と PyTorch の組み合わせに合わせて、公式サイトで表示されるインストールコマンドを選んでください。

```powershell
python -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu124
```

PyTorch Lightning 版を使う場合:

```powershell
python -m pip install "lightning==2.2.0.post0" "jsonargparse[signatures]"
```

確認します。

```powershell
python -c "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available()); print(torch.cuda.get_device_name(0))"
python -c "import lightning; print(lightning.__version__)"
```

### 4. 入玉特徴量つきで cppshogi をビルドする

`NYUGYOKU_FEATURES=1` を付けてビルドします。

```powershell
cd C:\shogi\DeepLearningShogi
$env:NYUGYOKU_FEATURES = "1"
python setup.py build_ext --inplace
python -m pip install -e .
```

確認します。`MAX_FEATURES2_NYUGYOKU_NUM` が 0 より大きければ、入玉特徴量つきで import できています。

```powershell
python -c "from dlshogi.common import MAX_FEATURES2_NYUGYOKU_NUM; print(MAX_FEATURES2_NYUGYOKU_NUM)"
python -c "import dlshogi.ptl; print('ptl ok')"
```

うまく反映されないときは、古いビルド生成物を消してから再ビルドします。

```powershell
cd C:\shogi\DeepLearningShogi
Remove-Item -Recurse -Force .\build -ErrorAction SilentlyContinue
$env:NYUGYOKU_FEATURES = "1"
python setup.py build_ext --inplace
python -m pip install -e .
```

### 5. triton-windows を入れて inductor を使う

`torch.compile --compile_backend inductor` を Windows で使いたい場合は `triton-windows` を入れます。

PyTorch 2.5 系では、対応する Triton は 3.1 系です。

```powershell
python -m pip uninstall -y triton
python -m pip install -U "triton-windows>=3.1,<3.2"
```

PyTorch と Triton の目安:

```txt
PyTorch 2.4 -> Triton 3.1
PyTorch 2.5 -> Triton 3.1
PyTorch 2.6 -> Triton 3.2
PyTorch 2.7 -> Triton 3.3
PyTorch 2.8 -> Triton 3.4
PyTorch 2.9 -> Triton 3.5
```

確認します。

```powershell
python -c "import torch, triton; print(torch.__version__, triton.__version__)"
python -c "import torch; f=torch.compile(lambda x: x.sin() + x.cos(), backend='inductor'); x=torch.randn(1024, device='cuda'); print(f(x)[:3])"
```

失敗する場合は、以下を確認します。

- PyTorch と triton-windows のバージョン対応が合っているか
- NVIDIA Driver が古くないか
- Visual C++ Redistributable が古くないか
- `C:\Users\<user>\.triton\cache` や `%TEMP%\torchinductor_<user>` に古いキャッシュが残っていないか

### 6. 学習を実行する

従来の train.py backend:

```powershell
cd C:\shogi\learner
python .\trainer.py
```

PTL backend:

```powershell
python .\trainer.py --backend ptl
```

PTL + torch.compile + inductor:

```powershell
python .\trainer.py --backend ptl --use_compile --compile_backend inductor
```

PTL + torch.compile + inductor + fullgraph:

```powershell
python .\trainer.py --backend ptl --use_compile --compile_backend inductor --compile_fullgraph
```

### 7. ログと出力

従来 backend:

```txt
C:\shogi\model\exp___i20x256\train-0001.log
C:\shogi\model\exp___i20x256\checkpoint-0001.pth
```

PTL backend:

```txt
C:\shogi\model\exp___i20x256_round2\train-0001.log
C:\shogi\model\exp___i20x256_round2\checkpoint-0022.ckpt
C:\shogi\model\exp___i20x256_round2\ptl-config-0022.yaml
C:\shogi\model\exp___i20x256_round2\metrics\train-0022\metrics.csv
```

`train-XXXX.log` は標準出力を保存したものです。PTL の accuracy / loss / lr は `metrics.csv` を見ます。

## 参考リンク

- DeepLearningShogi: https://github.com/TadaoYamaoka/DeepLearningShogi
- PyTorch: https://pytorch.org/
- PyTorch Lightning: https://lightning.ai/docs/pytorch/stable/
- triton-windows: https://github.com/triton-lang/triton-windows
- torch.compile: https://docs.pytorch.org/docs/stable/generated/torch.compile.html

## Ubuntu / WSL2 での実行例

Ubuntu や WSL2 では、Windows 固有の `C:\...` パスは使えません。`--dlshogi_dir`, `--train_dir`, `--test_data`, `--model_root` を Linux 側のパスで指定します。

Ubuntu のホームディレクトリ配下にデータを置いている場合:

```bash
python trainer.py \
  --network exp_i_a20x256 \
  --dlshogi_dir /home/USER/shogi/DeepLearningShogi \
  --train_dir /home/USER/shogi/teacher/yane-distill \
  --test_data /home/USER/shogi/teacher/test/test20231010_fg2021_dls5_ryfc20_ev8250k825.hcpe \
  --model_root /home/USER/shogi/model \
  --use_compile \
  --compile_backend inductor \
  --compile_mode reduce-overhead
```

WSL2 から Windows 側の `C:\shogi` を参照する場合:

```bash
python trainer.py \
  --network exp_i_a20x256 \
  --dlshogi_dir /mnt/c/shogi/DeepLearningShogi \
  --train_dir /mnt/c/shogi/teacher/yane-distill \
  --test_data /mnt/c/shogi/teacher/test/test20231010_fg2021_dls5_ryfc20_ev8250k825.hcpe \
  --model_root /mnt/c/shogi/model \
  --use_compile \
  --compile_backend inductor \
  --compile_mode reduce-overhead
```

Linux では `inductor` が本来の想定環境なので、Windows 用の `triton-windows` は不要です。CUDA 版 PyTorch と Triton が正しく入っていれば、`torch.compile --compile_backend inductor` は Windows より素直に動く可能性が高いです。
