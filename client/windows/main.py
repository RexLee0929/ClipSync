#!/usr/bin/env python3
"""ClipSync Windows 客户端入口。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipsync_win.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
