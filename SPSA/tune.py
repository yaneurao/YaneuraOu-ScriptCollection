import sys
import os
import re
import traceback
import copy
import math
import io
from dataclasses import dataclass, field
from ParamLib import *

SPSA_VALIDATION_VERSION = 1
SPSA_PARAMS_PATH_VERSION = 1

@dataclass
class Block:
    # block種別('set', 'context', 'add)
    type : str = ""

    # block名の後ろに続いていた文字列。
    params : list[str] = field(default_factory=list)

    # blockの中身
    content : list[str] = field(default_factory=list)

# .tuneファイルの1patchを表現する型
@dataclass
class TuneBlock:
    # setblockに書いてあったパラメーター。
    # `file`とか`tune`とか。
    setblock : dict[str,str] = field(default_factory=dict)

    # contextブロック
    # TuneBlockは1つのcontextブロックを持つ。
    # この内容をソースコードに対する置換対象文字列として使う。
    # ただし、数値に付与された`@`は、その数値をワイルドカード扱いにする。
    context_block : Block | None = None

    # addブロック(これは複数ありうる)
    add_blocks : list[Block] = field(default_factory=list)


def get_context_block(tune_block:TuneBlock)->Block:
    if tune_block.context_block is None:
        raise Exception(f"Error : context block not found, {tune_block}")
    return tune_block.context_block


def parse_tune_file(tune_file:str)->list[Block]:
    print(f"parse tune file, path = {tune_file}", end="")

    with open(tune_file, "r", encoding="utf-8") as f:
        filelines = f.readlines()

    # 返し値
    blocks : list[Block] = []

    # 次のブロックを取得する。
    # "#..."から次の"#..."の前の行まで
    lineNo = 0
    def get_next_block()->Block | None:
        nonlocal lineNo, filelines
        lines : list[str] = []
        block_type = ""
        block_params : list[str] = []
        while lineNo < len(filelines):
            line = filelines[lineNo]
            if line.startswith("#"):
                # すでにblock_typeが格納済みであれば、これは次のブロックの開始行だからwhileを抜ける。
                if block_type:
                    break
                # "//" 以降を無視
                line = line.split("//", 1)[0].strip()

                # 空白で分割（空要素を除外）
                parts = line.split()
                if len(parts) >= 2:
                    block_params = parts[1:]
                block_type = parts[0][1:]
            else:
                lines.append(line)
            lineNo += 1

        # ブロック名をすでに設定されてあるなら
        if block_type:
            return Block(block_type, block_params, lines)
        else:
            return None

    while True:
        block = get_next_block()
        # ブロックがなければ終了
        if not block:
            break
        blocks.append(block)

    print(f", {len(blocks)} Blocks.")

    # for block in blocks:
    #     print(block)

    return blocks


def read_tune_file(tune_file:str, blocks:list[Block] | None = None)->list[TuneBlock]:

    if blocks is None:
        blocks = parse_tune_file(tune_file)
    print(f"read tune file, path = {tune_file}", end="")

    # 返し値
    result : list[TuneBlock] = []

    # 現在の`#set`blockの保存内容
    setblock : dict[str,str] = {}

    current_block = TuneBlock()

    def append_check():
        # "#file"と"#context"とがあるとそこまでのTuneBlockを書き出す。
        nonlocal current_block
        # current_blockがすでに埋まっていれば、書き出す。
        if current_block.context_block is not None:
            # setblockの内容をコピー。これはTuneBlockを超えて設定を引き継ぐので…。
            current_block.setblock = dict(setblock)

            result.append(current_block)
            current_block = TuneBlock()

    for block in blocks:
        block_name = block.type
        if block_name.startswith("set"):
            # 新しいセクションかも知れないのでいまあるものを追記する。
            append_check()
            if len(block.params) < 2:
                raise Exception(f"Error : Insufficient parameters in set block, {block}")
            setblock[block.params[0]] = block.params[1]
        elif block_name.startswith("context"):
            # 新しいセクションなのでいまあるものを追記する。
            append_check()

            # if len(block.params) < 1:
            #     raise Exception(f"Error : Insufficient parameter in content block, {block}")
            # 📝 無名contentブロックは、置換用に使うようにした。

            current_block.context_block = block
        elif block_name.startswith("add"):
            current_block.add_blocks.append(block)

    append_check()
            
    print(f", {len(result)} TuneBlocks.")
    return result


def read_explicit_params(tune_file:str, blocks:list[Block] | None = None)->list[Entry]:
    """
        .tuneファイルに書かれた明示パラメーターを読み込む。
        既存のUSI optionをSPSA対象にしたいが、ソースコードは置換したくない場合に使う。

        書式:
          #param name type value min max step delta
    """

    if blocks is None:
        blocks = parse_tune_file(tune_file)

    result : list[Entry] = []
    names = set()
    for block in blocks:
        if block.type != "param":
            continue

        if len(block.params) < 7:
            raise Exception(f"Error : Insufficient parameters in param block, {block}")

        name, type_, value, min_, max_, step, delta = block.params[:7]
        if type_ not in ("int", "float"):
            raise Exception(f"Error : unsupported param type, type = {type_}, name = {name}")

        key = name.casefold()
        if not name or key in names:
            raise ValueError(f"#param の名前が空欄または重複: {name}")
        names.add(key)
        entry = Entry(name, type_, float(value), float(min_), float(max_),
                      float(step), float(delta), "", False)
        numbers = (entry.v, entry.min, entry.max, entry.step, entry.delta)
        if (not all(math.isfinite(number) for number in numbers)
                or entry.min >= entry.max or not entry.min <= entry.v <= entry.max
                or entry.step <= 0 or entry.delta < 0):
            raise ValueError(f"#param {name}: 初期値・範囲・摂動幅・更新係数が不正です")
        if entry.type == 'int' and not entry.min <= round_parameter_int(entry.v) <= entry.max:
            raise ValueError(f"#param {name}: 整数に丸めた初期値が範囲外です")
        result.append(entry)

    return result


def parse_content_block(block:Block, prefix:str, ranges:dict | None = None):
    """
        blockを与えて、`123@234`のような文字列を
        removedのほうに`@`の左側の数値を格納していき、
        params_nameのほうに`@`右側の英数字から作った変数名を格納していく。
        変数名にはprefixをくっつける。
    
        # 置換対象文字列から削除された(元あった)パラメーター
        removed_numbers : list[str] = []

        modified_block : パラメーター名で置き換えたものを返す。
    """

    lines        = block.content
    param_prefix = prefix

    modified_block:list[str] = []
    removed_numbers:list[str] = []
    params_name:list[str] = []

    # 省略されたパラメーター番号(連番)
    param_no = 1

    # "123@234"のように左側の数値を集めてかつ削除する。
    def collect_and_remove(match):
        removed_numbers.append(match.group())
        return '' # 削除
    
    # "@"とその後の英数字を順番に置換。
    # "@"が省略されていれば順番に"@1","@2",...に置換。
    def replace_at(match):
        nonlocal param_no
        suffix = match.group(1) # "@"の後ろの文字。なければ空。
        bounds_text = match.group(2)
        if bounds_text is None and match.string[match.end():].startswith('{'):
            raise ValueError("閉じていないパラメーター範囲: " + match.string[match.start():])
        if not suffix:
            suffix = str(param_no)
            param_no += 1
        param_name = f"{param_prefix}_{suffix}"
        params_name.append(param_name)
        if bounds_text is not None:
            parts = bounds_text[1:-1].split(',')
            try:
                if len(parts) != 2:
                    raise ValueError()
                lower, upper = map(float, parts)
                if not math.isfinite(lower) or not math.isfinite(upper) or lower >= upper:
                    raise ValueError()
            except ValueError:
                raise ValueError(f"{param_name}: 範囲は有限数で最小値 < 最大値としてください: {bounds_text}") from None
            if ranges is not None:
                bounds = (lower, upper)
                if param_name in ranges and ranges[param_name] != bounds:
                    raise ValueError(f"{param_name}: 範囲指定が一致しません")
                ranges[param_name] = bounds
        return param_name
    
    for line in lines:
        # 数字(小数含む)を削除しつつ removed_numbers に格納
        modified = re.sub(r'-?\d+(?:\.\d+)?(?=@)', collect_and_remove, line)
        # "@"とその後の英数字を順番に置換
        modified = re.sub(r'@([A-Za-z0-9_]*)(\{[^}]*\})?', replace_at, modified)
        modified_block.append(modified)

    return modified_block, removed_numbers, params_name

NUMBER_WITH_AT_RE = re.compile(r'-?\d+(?:\.\d+)?@[A-Za-z0-9_]*(?:\{[^}]*\})?')
NUMBER_CAPTURE_RE = r'(-?\d+(?:\.\d+)?)'
PARAMETER_NAME_CHAR_RE = r'[A-Za-z0-9_]'


def collect_parameter_ranges(tune_blocks)->dict:
    """@{min,max}を全contextから集め、同名の矛盾も書換前に検出する。"""
    ranges = {}
    for tune_block in tune_blocks:
        block = get_context_block(tune_block)
        prefix = block.params[0] if block.params else ""
        parse_content_block(block, prefix, ranges)
    return ranges


def validate_parameter_definitions(tune_blocks:list[TuneBlock], explicit_params:list[Entry])->set[str]:
    """Reject USI option names that would also be generated from a context."""
    used = set()
    for block in tune_blocks:
        context = get_context_block(block)
        prefix = context.params[0] if context.params else ""
        if prefix:
            used.update(parse_content_block(context, prefix)[2])
    used_keys = {name.casefold() for name in used}
    overlap = sorted(p.name for p in explicit_params if p.name.casefold() in used_keys)
    if overlap:
        raise ValueError("#param と #context の両方に定義されたパラメーター: " + ", ".join(overlap))
    return used


def validate_parameter_range(param:Entry, bounds:tuple):
    """初期値と、実際にエンジンへ渡す整数丸め後の値を検査する。"""
    lower, upper = bounds
    effective = round_parameter_int(param.v) if param.type == "int" else param.v
    if (not math.isfinite(param.v) or not lower <= param.v <= upper
        or not lower <= effective <= upper):
        raise ValueError(f"{param.name}: 値 {param.v} (適用値 {effective}) は範囲 [{lower}, {upper}] 外です")


def get_target_path(filename:str, target_dir:str)->str:
    """ tuneファイル内のWindows形式パスを実行環境のパスに変換する。"""

    filename = filename.replace("\\", os.sep)
    return os.path.join(target_dir, filename)


def make_context_pattern(context:list[str])->str:
    """
    contextから空白差分を無視する正規表現を作る。

    `123@`や`123@name`のように、数値の直後に`@`がついている箇所は
    ソース照合時に数値ワイルドカードとして扱う。
    """

    context_text = "".join(context)
    tokens:list[str] = []

    def add_literal(text:str):
        text = re.sub(r'\s+', '', text)
        tokens.extend(re.escape(c) for c in text)

    last = 0
    for match in NUMBER_WITH_AT_RE.finditer(context_text):
        add_literal(context_text[last:match.start()])
        tokens.append(NUMBER_CAPTURE_RE)
        last = match.end()
    add_literal(context_text[last:])

    return r'\s*'.join(tokens)


def replace_parameter_names(lines:list[str], replacements:dict[str,str])->list[str]:
    """
    context内のSPSAパラメーター名を値に置換する。

    `foo_1` と `foo_10` のように、一方が他方の接頭辞になっていても、
    C/C++の識別子文字境界で区切られた完全なパラメーター名だけを置換する。
    """

    if not replacements:
        return list(lines)

    names = sorted(replacements, key=len, reverse=True)
    pattern = re.compile(
        rf'(?<!{PARAMETER_NAME_CHAR_RE})('
        + '|'.join(re.escape(name) for name in names)
        + rf')(?!{PARAMETER_NAME_CHAR_RE})'
    )

    return [
        pattern.sub(lambda match: replacements[match.group(1)], line)
        for line in lines
    ]


def get_context_matches(filename:str, context:list[str], target_dir:str):
    """ ファイルのなかのcontextに合致した箇所を取得する。"""

    path = get_target_path(filename, target_dir)
    # print(path)

    if not os.path.exists(path):
        raise Exception(f"file not found : {path}")

    with open(path, 'r', encoding='utf-8') as f:
        filetext = f.read()

    pattern = make_context_pattern(context)
    matches = list(re.finditer(pattern, filetext, flags=re.MULTILINE | re.DOTALL))

    return path, filetext, matches


def get_context_numbers(filename:str, context:list[str], target_dir:str)->list[str]:
    """ context内の`@`付き数値に対応する、現在のソースコード上の数値を取得する。"""

    _, _, matches = get_context_matches(filename, context, target_dir)

    if len(matches) != 1:
        print("target context : ")
        print(context)
        raise Exception(f"Error : matched count = {len(matches)}")

    return list(matches[0].groups())


def replace_context(filename:str, context:list[str], modified:list[str], target_dir:str):
    """ ファイルのなかのcontextに合致したところをmodifiedに置換する。"""

    path, filetext, matches = get_context_matches(filename, context, target_dir)

    if len(matches) != 1:
        print("target context : ")
        print(context)
        raise Exception(f"Error : replaced count = {len(matches)}")

    # これに置き換える。
    replaced = "".join(modified)
    match = matches[0]
    new_text = filetext[:match.start()] + replaced + filetext[match.end():]

    with open(path, 'w', encoding='utf-8') as f:
        f.write(new_text)


def validate_source_operations(operations, target_dir:str):
    """Simulate replacements and marker insertions in order before writing."""
    contents = {}
    for kind, filename, target, modified in operations:
        path = os.path.abspath(get_target_path(filename, target_dir))
        key = os.path.normcase(path)
        if key not in contents:
            with open(path, 'r', encoding='utf-8') as f:
                contents[key] = f.read()
        filetext = contents[key]
        if kind == 'add':
            lines = io.StringIO(filetext).readlines()
            for index, line in enumerate(lines):
                if target in line:
                    lines[index + 1:index + 1] = modified
                    contents[key] = ''.join(lines)
                    break
            else:
                raise Exception(f"Error : marker not found, marker = {target} , file path = {filename}")
            continue
        matches = list(re.finditer(make_context_pattern(target), filetext, flags=re.MULTILINE | re.DOTALL))
        if len(matches) != 1:
            print('target context : ')
            print(target)
            raise Exception(f"Error : replaced count = {len(matches)} , file = {path}")
        match = matches[0]
        contents[key] = filetext[:match.start()] + ''.join(modified) + filetext[match.end():]


def validate_context_replacements(patches, target_dir:str):
    validate_source_operations([('replace', filename, context, modified)
                                for filename, context, modified, _prefix in patches], target_dir)


def add_content(filename:str, marker : str, lines: list[str], target_dir:str):
    """
    ソースファイルのmarkerが書いてある行の次の行にlinesを追加する。
    """
    path = get_target_path(filename, target_dir)

    if not os.path.exists(path):
        raise Exception(f"file not found : {path}")

    # ファイルの内容を読み込む
    with open(path, 'r', encoding='utf-8') as f:
        content = f.readlines()

     # 新しい内容を格納するリスト
    new_content = []
    marker_found = False

    for line in content:
        new_content.append(line)
        if marker in line and not marker_found:
            # マーカーが見つかった次の行にlinesを挿入
            new_content.extend(lines)
            marker_found = True

    if not marker_found:
        raise Exception(f"Error : marker not found, marker = {marker} , file path = {filename}")

    # ファイルに書き戻す
    with open(path, 'w', encoding='utf-8') as f:
        f.writelines(new_content)


def print_block(block:list[str]):
    """
    blockの画面出力用
    """
    for line in block:
        print(line)


def validate_tune_sync(tune_blocks:list[TuneBlock]):
    """Reject simple global copies of tuning values unless isready refreshes them.

    This is intentionally a narrow check, not a C++ parser; more complex
    derived values must still be reviewed by the author of the tune file.
    """
    copy_decl = re.compile(r"\b(?:int|float|double|long|short)\s+(?!const\b)(\w+)\s*=\s*@([A-Za-z0-9_]*)(?:\{[^}]*\})?\s*;")
    for block in tune_blocks:
        ready = "\n".join(''.join(a.content) for a in block.add_blocks
                          if a.params and a.params[0] == '%%TUNE_ISREADY%%')
        ready = re.sub(r'/\*.*?\*/|//[^\n]*', '', ready, flags=re.S)
        for add in block.add_blocks:
            if not add.params or add.params[0] != '%%TUNE_DECLARATION%%':
                continue
            # Ignore C++ comments; a reference declaration is intentionally not matched.
            text = re.sub(r'/\*.*?\*/|//[^\n]*', '', ''.join(add.content), flags=re.S)
            for match in copy_decl.finditer(text):
                name, suffix = match.groups()
                assignment = rf"\b{re.escape(name)}\s*=\s*@{re.escape(suffix)}(?![A-Za-z0-9])\s*;"
                if not re.search(assignment, ready):
                    raise ValueError(f"{name}: @の値を起動時にコピーしたままです。%%TUNE_ISREADY%%で再代入するか参照にしてください")


def apply_parameters(tune_file:str , params_file : str, target_dir:str):

    try:
        params = read_parameters(params_file)
    except FileNotFoundError:
        params : list[Entry] = []

    blocks = parse_tune_file(tune_file)
    tune_blocks = read_tune_file(tune_file, blocks)
    validate_tune_sync(tune_blocks)
    parameter_ranges = collect_parameter_ranges(tune_blocks)
    explicit_params = read_explicit_params(tune_file, blocks)
    explicit = {p.name for p in explicit_params}
    used = validate_parameter_definitions(tune_blocks, explicit_params)
    skipped = sorted(p.name for p in params if not p.not_used and p.name in explicit)
    if skipped:
        print("#param は静的applyの対象外: " + ", ".join(skipped))
    extra = sorted(p.name for p in params if not p.not_used and p.name not in used and p.name not in explicit)
    if extra:
        raise ValueError(".tune に対応する箇所がなくapplyされないパラメーター: " + ", ".join(extra))
    missing = sorted(used - {p.name for p in params})
    if missing:
        raise ValueError(f"{params_file} に必要なパラメーターがありません: " + ", ".join(missing))

    # apply先を一部だけ書き換えてから失敗しないよう、先に全範囲を検査する。
    for param in params:
        if param.name in used and param.name in parameter_ranges:
            validate_parameter_range(param, parameter_ranges[param.name])

    # 全ブロックを準備し、実際の順序で照合してからソースを書き換える。
    patches = []
    for tune_block in tune_blocks:
        content_block = get_context_block(tune_block)
        prefix        = content_block.params[0] if content_block.params else ""
        modified_block , _, params_name = parse_content_block(content_block , prefix)

        # print("modified block")
        # print(modified_block)

        # contextのコピー。
        context_lines = list(modified_block)

        if prefix:
            # contextをparamの実際の値で置き換えていく。
            replacements:dict[str,str] = {}
            for param_name in dict.fromkeys(params_name):
                # このパラメーターの値
                value , type = next(((e.v, e.type) for e in params if e.name == param_name), (None,None))
                if value is None:
                    print_block(content_block.content)
                    raise Exception(f"Error! : {param_name} not found in {params_file}.")

                # print(f"replace : {param_name} -> {value}")

                # パラメーターはfloat表記で持っているので、"int"を要求しているならintに変換する必要がある。
                if type == "int":
                    value = round_parameter_int(value)

                replacements[param_name] = str(value)

            context_lines[:] = replace_parameter_names(context_lines, replacements)

        else:
            # 無名contextブロック
            # この場合、強制的に次の無名addブロックで置換する
            for add_block in tune_block.add_blocks:
                if len(add_block.params) == 0:
                    context_lines = add_block.content
                    break
                else:
                    raise Exception("置換対象となる無名addブロックが来ていない。")


        # 前者を後者で置換する。
        filename = tune_block.setblock['file']
        patches.append((filename, content_block.content, context_lines, prefix))

    validate_context_replacements(patches, target_dir)
    for filename, context, replaced, prefix in patches:
        print(f"file : {filename}")
        replace_context(filename, context, replaced, target_dir)
        print(f"Patch applied to {prefix} .. done.")

    print("All patches have been applied successfully.")



def tune_parameters(tune_file:str, params_file : str, target_dir:str):

    print("start tune_parameters()")

    try:
        params = read_parameters(params_file)
    except FileNotFoundError:
        params : list[Entry] = []

    # いったん、全部使わないパラメーターとして、使っているものだけをFalseにする。
    for param in params:
        param.not_used = True

    blocks = parse_tune_file(tune_file)
    tune_blocks = read_tune_file(tune_file, blocks)
    validate_tune_sync(tune_blocks)
    parameter_ranges = collect_parameter_ranges(tune_blocks)
    explicit_params = read_explicit_params(tune_file, blocks)
    validate_parameter_definitions(tune_blocks, explicit_params)

    # `#param`で明示された、既存USI option用のパラメーターを追加する。
    # これはソースコード上の`@`置換とは独立しており、tune対象エンジンへ
    # `setoption name ... value ...`を送るためだけに使う。
    for explicit_param in explicit_params:
        result = next((p for p in params if p.name == explicit_param.name), None)
        if result is None:
            params.append(explicit_param)
        else:
            result.type     = explicit_param.type
            result.min      = explicit_param.min
            result.max      = explicit_param.max
            result.step     = explicit_param.step
            result.delta    = explicit_param.delta
            result.comment  = explicit_param.comment
            result.v        = min(result.max, max(result.min, result.v))
            result.not_used = False

    def check_params(tune_block:TuneBlock):
        # linesのなかから、変数(`@`)を探して、なければparamに追加。
        block = get_context_block(tune_block)
        prefix = block.params[0] if block.params else ""
        _ , _, params_name = parse_content_block(block, prefix)

        if not prefix:
            return

        filename = tune_block.setblock['file']
        source_numbers = get_context_numbers(filename, block.content, target_dir)

        if len(source_numbers) != len(params_name):
            raise Exception(f"Error : parameter count mismatch, file = {filename}, prefix = {prefix}, params = {len(params_name)}, source numbers = {len(source_numbers)}")

        for param_name, number in zip(params_name, source_numbers):
            try:
                # print(f"variable {param_name}")
                result = next((p for p in params if p.name == param_name), None)
                if result is None:
                    # 変数がなかったので、paramsに追加。
                    # print("..appended")
                    number = float(number)
                    if number > 0:
                        min_, max_ = 0.0 , number * 2
                    elif number == 0: # 0 になっとる。なんぞこれ。boolと違うか？0,1と扱う。
                        min_, max_ = 0, 1
                    else:
                        min_, max_ = number * 2 , 0.0

                    if param_name in parameter_ranges:
                        min_, max_ = parameter_ranges[param_name]

                    # stepが1未満だとint化すると同じ値になってしまうので、
                    # 少なくとも1以上でなければならない
                    step  = max((max_ - min_) / 20 , 1)

                    # deltaは固定でいいと思う。
                    # 一回のパラメーターを動かす量は step * delta なので stepのほうで調整がなされる。
                    delta = 0.0020

                    # 整数化したものと値が異なる ⇨ 小数部分がある ⇨ float
                    type = "int" if number == int(number) else "float"

                    params.append(Entry(param_name, type , number, min_, max_ , step, delta,"", False))            

                else:
                    # print(f"..found")
                    # 使っていた。
                    result.not_used = False
                result = next(p for p in params if p.name == param_name)
                if param_name in parameter_ranges:
                    bounds = parameter_ranges[param_name]
                    validate_parameter_range(result, bounds)
                    result.min, result.max = bounds
            except Exception as e:
                raise Exception(f"{e} , param_name = {param_name}")

    # 変数名を列挙する。
    for tune_block in tune_blocks:
        # content blockで使われている`@`を列挙する。
        check_params(tune_block)

    # すべての操作を準備し、照合・挿入位置を検証してから書き出す。
    operations = []
    for tune_block in tune_blocks:
        filename      = tune_block.setblock['file']
        content_block = get_context_block(tune_block)
        prefix        = content_block.params[0] if content_block.params else ""
        modified_block , _, params_name = parse_content_block(content_block, prefix)

        # 置換対象文字列
        context = content_block.content

        # add_blocksのなかに無名blockがあるなら、contextは、それで置き換えられる。
        # さもなくば、↑のmodified_blockで置き換える。

        replaced = False
        for add_block in tune_block.add_blocks:
            block_name = add_block.params[0] if len(add_block.params) >= 1 else ""
            
            modified_block2 , _, _ = parse_content_block(add_block, prefix)

            if block_name:
                print(f"add block, prefix = {prefix} , name = {block_name}")
                # block_nameをマーカーとして、その次の行に追加する
                operations.append(('add', filename, block_name, modified_block2))
            else:
                # context block名
                prefix = content_block.params[0] if content_block.params else ""
                print(f"replace block, prefix = {prefix}")

                # contextが合致する箇所を探す。
                operations.append(('replace', filename, context, modified_block2))
                replaced = True

        if not replaced:
            print(f"modified block, prefix = {prefix}")
            operations.append(('replace', filename, context, modified_block))

        # あと、ここで得られた変数を追加する。
        #  "int myValue;"" みたいな文字列と、
        #  "TUNE(SetRange(-100, 100), myValue, SetDefaultRange);"みたいな文字列を構築する。
        tune_params_to_declare : list[str] = []
        tune_params_to_options : list[str] = []
        for param_name in params_name:
            # 同じ名前があるはず..
            p = next((p for p in params if p.name == param_name), None)
            if p is None:
                raise Exception() # この可能性はないはず..
            v = round_parameter_int(p.v) if p.type == 'int' else p.v
            tune_params_to_declare.append(f"{p.type} {p.name} = {v}; {'//' + p.comment if p.comment else ''}\n")
            tune_params_to_options.append(f"TUNE(SetRange({p.min}, {p.max}), {p.name}, SetDefaultRange);\n")

        # print(tune_params_to_declare)
        # print(tune_params_to_options)
        # これらをそれぞれ
        # `#set tune`と`#set declare`で指定されたところに追加する。

        if 'declaration' in tune_block.setblock:
            operations.append(('add', filename, tune_block.setblock['declaration'], tune_params_to_declare))
        if 'options' in tune_block.setblock:
            operations.append(('add', filename, tune_block.setblock['options'], tune_params_to_options))

    validate_source_operations(operations, target_dir)
    write_parameters(params_file, params)
    for kind, filename, target, lines in operations:
        if kind == 'add':
            add_content(filename, target, lines, target_dir)
        else:
            replace_context(filename, target, lines, target_dir)

    print("end tune_parameters()")


if __name__ == "__main__":

    # 使い方
    # python tune.py [apply|tune] patch_file target_dir

    args = sys.argv
    target_dir = args[3] if len(args) >= 4 else "source"
    tune_file  = args[2] if len(args) >= 3 else "suisho10.tune"
    command    = args[1] if len(args) >= 2 else ""

    target_dir = args[3] if len(args) >= 4 else "source"
    tune_file  = args[2] if len(args) >= 3 else "param/checkshogi.tune"
    command    = args[1] if len(args) >= 2 else "apply"

    params_file = args[4] if len(args) >= 5 else os.path.splitext(tune_file)[0] + ".params"

    print(f"command     : {command}")
    print(f"tune_file   : {tune_file}")
    print(f"params_file : {params_file}")
    print(f"target_dir  : {target_dir}")

    # entries = read_parameters("suisho10.params")
    # write_parameters("suisho10-new.params", entries)

    # "suisho10.tune"   ← チューニング指示ファイル
    # "suisho10.params" ← パラメーターファイル

    try:
        if command == "apply":
            apply_parameters(tune_file, params_file, target_dir)
        elif command == "tune":
            tune_parameters(tune_file, params_file, target_dir)
        else:
            print("Usage : python tune.py [apply|tune] tune_file target_dir [params_file]")
            # tune_fileとtarget_dirのデフォルト値は、"suisho10.tune", "source"
    except Exception as e:
        error_msg = traceback.format_exc()
        print(f"Exception : {e}")
        print(error_msg)
        raise SystemExit(1)
