# やねうら王形式の定跡ファイルから互角局面を抽出するためのスクリプト
import os
from pathlib import Path
import tempfile

# この手数の局面から探す
PLY = 32

# 評価値の絶対値がこれ以下の局面を抽出する
EVAL_TH = 50

# やねうら王の定跡ファイルPATH
YANEURAOU_DB_PATH = r"C:\Users\yaneen\largefile\Shogi\Shogidokoro\Engine\tanuki-dr5_with_petabook\book\user_book1.db"

# 書き出す互角局面のファイルPATH
START_SFENS_PATH = "start_sfens.txt"


def extract_start_sfens(source_path, output_path, ply, eval_threshold):
    source_path = Path(source_path)
    output_path = Path(output_path)
    if source_path.resolve() == output_path.resolve() or (
        source_path.exists() and output_path.exists() and os.path.samefile(source_path, output_path)
    ):
        raise ValueError('source and output must be different files')
    temporary = None
    count = 0
    # 入力を開けない場合も既存の出力を変更しない。
    with open(source_path, 'r', encoding='utf-8-sig') as source:
        try:
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='\n',
                                             dir=output_path.parent, delete=False,
                                             prefix=f'.{output_path.name}.', suffix='.tmp') as output:
                temporary = Path(output.name)
                selected_sfen = None
                for line_no, line in enumerate(source, start=1):
                    stripped = line.strip()
                    if not stripped or stripped.startswith(('#', '//')):
                        continue
                    if stripped.startswith('sfen '):
                        fields = stripped.split()
                        try:
                            current_ply = int(fields[-1])
                        except (ValueError, IndexError) as exc:
                            raise ValueError(f'invalid sfen ply at {source_path}:{line_no}') from exc
                        selected_sfen = stripped if current_ply == ply else None
                        continue
                    if selected_sfen is None:
                        continue
                    fields = stripped.split()
                    try:
                        value = int(fields[2])
                    except (ValueError, IndexError) as exc:
                        raise ValueError(f'invalid bestmove at {source_path}:{line_no}') from exc
                    if abs(value) <= eval_threshold:
                        count += 1
                        output.write(selected_sfen + '\n')
                        if count % 100 == 0:
                            print(count)
                    selected_sfen = None
            os.replace(temporary, output_path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return count


if __name__ == '__main__':
    extract_start_sfens(YANEURAOU_DB_PATH, START_SFENS_PATH, PLY, EVAL_TH)
