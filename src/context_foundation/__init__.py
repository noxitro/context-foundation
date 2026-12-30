"""context-foundation: コードと設計文書から、自然文の質問で根拠の箇所を探す検索の道具。

検索だけを提供する(回答の生成とコードの変更は、呼び出す側のエージェントに任せる)。
ソースの中身は手元から出さない(埋め込みも手元で計算する)。
"""
import os as _os

# 使う部品が、動作の記録(モデルの名前・処理の時間・PC の部品の種類など)を外へ送るのを止める。どちらも、部品を
# 読み込む前に決めておかないと効かないので、パッケージの頭に置く。利用者の環境変数より、こちらを優先する。
# - onnxruntime: 1.29 から(Windows 版は 1.31 から)、既定で Microsoft へ直接送る。この変数があると、送る仕組みを
#   始めない(それより前の Windows 版は、この変数を見ない。embed.py の load_onnxruntime で切る)
# - huggingface_hub: モデルの取得のときに、入っているほかの部品の版などを付けて送る
NO_TELEMETRY = {"ORT_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
_os.environ.update(NO_TELEMETRY)

# numpy の行列の計算(OpenBLAS)を 1 スレッドにする。OpenBLAS は、読み込んだだけで、スレッドの数だけ作業用のメモリを
# 割り当てる(論理 CPU 32 の Windows と numpy 2.5.5 で約 750 MB。この配布物は 24 スレッドが上限。1 スレッドなら約 10 MB)。
# 割り当てられないと、Python の例外にせずにプロセスを終わらせるので、PC のメモリの残りが少ないと、索引づくりがわけを
# 残さずに消えていた。
# 検索の点は、OpenBLAS を通らない einsum で計算する(search.py)ので、スレッドの数に左右されない。
# numpy を読み込む前に決めないと効かない。決めるのは「既定」の数で、利用者が OPENBLAS_NUM_THREADS を決めていれば、
# OpenBLAS がそちらを使う(OMP_NUM_THREADS よりは強いので、ほかの道具のための値には左右されない)
NUMPY_THREADS = {"OPENBLAS_DEFAULT_NUM_THREADS": "1"}
for _name, _value in NUMPY_THREADS.items():
    _os.environ.setdefault(_name, _value)

# Windows: この道具が異常終了しても、Windows のエラー報告を動かさない(報告に付くメモリの写しに、読んでいたファイルの
# 一部が入ることがあるため)。いまの設定に 1 つ足すだけで、ほかは変えない。子のプロセスに引き継がれるので、索引づくりと
# 検索の全部に効く(画面から開くエディターには引き継がない。webui.py の launch_detached)
if _os.name == "nt":
    import msvcrt as _msvcrt
    _msvcrt.SetErrorMode(_msvcrt.SetErrorMode(_msvcrt.SEM_NOGPFAULTERRORBOX) | _msvcrt.SEM_NOGPFAULTERRORBOX)

__version__ = "0.8.21"

# 索引の形式の版。検索で読む表の形や語の分け方を変えたら上げる(古い索引は作り直しを求める)。
# 索引づくりのときだけ読む表(file_chunking: 分割の使い回しの控え)を足すだけなら上げない。その表の無い
# 古い索引は、検索にはそのまま使え、次の索引づくりで分割を使い回さないだけ(indexer.py の _ChunkReuse)。
INDEX_SCHEMA_VERSION = 1


def command_hint(args: str) -> str:
    """文面で案内するコマンド(`<入口> index` など)。入口 ctxf.py から動いているときは、ctxf.py が環境変数
    CF_ENTRY に自分の呼び方(python -I "<…>/ctxf.py")を入れる。無ければ、今の python でこのパッケージを動かす形
    (`ctxf` は PATH に無いことが多く、プラグインの置き場の仮想環境には入っていないため)。-P を付けて、今のフォルダ
    (案内のコマンドは作業フォルダで打たれる)を sys.path に入れない(そこにある同じ名前のモジュールを読まないため)。"""
    import os
    import sys
    entry = os.environ.get("CF_ENTRY") or f'"{sys.executable}" -P -m context_foundation'
    return f"{entry} {args}"
