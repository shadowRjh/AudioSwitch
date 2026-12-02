"""音频快捷切换 AudioSwitch —— 无控制台入口（双击 / 桌面快捷方式用）。

pythonw.exe AudioSwitch.pyw
"""

import os
import sys

# 便携友好：不生成 __pycache__，保持程序目录干净（也避免打包上传时带入 .pyc）
sys.dont_write_bytecode = True

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from audio_switch.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
