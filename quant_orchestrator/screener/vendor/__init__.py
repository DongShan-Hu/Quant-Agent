"""KHunter 选股策略层（vendored, MIT）—— 出处与改动见 ../NOTICE.md.

这个包里的文件应当**尽量贴近上游原样**，方便日后对拍/升级。允许的改动只有两类，
且都用 `[QO 移植]` 注释标出：
  1. import 路径（绝对 → 包内相对）
  2. 替换掉对 KHunter 自有 SQLite 的调用

新逻辑一律写在 vendor 外面（adapter / registry / scan）。
"""
