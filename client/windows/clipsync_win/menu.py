"""菜单树是纯数据（规范 §五.2）：加功能 = 表里加一条 + 分发器加一个分支。

不依赖任何窗口类型，`build()` 可以被单独调用（离屏渲染验证也用它）。

一级菜单的名字按《程序本体设计规范》§五.3「按程序本身长出来，不套模板」：
ClipSync 的词汇是「同步 / 历史 / 选项 / 工具 / 帮助」——
不是通用的「文件 / 编辑 / 查看 / 工具」。只有「帮助」是硬性的。

每一条菜单项都必须落到界面上真实存在的操作（§五.3.3），
不发明界面上没有的功能，也不把一次性向导塞进菜单。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

# --------------------------------------------------------------------------- 命令 id
UPLOAD_CLIP = "upload-clipboard"
UPLOAD_FILE = "upload-file"
REFRESH = "refresh"
FETCH = "fetch"
SAVE_AS = "save-as"
DELETE = "delete"
CLEAR_ALL = "clear-all"
ACCOUNT = "account"
SETTINGS = "settings"
OPEN_CONFIG = "open-config"
OPEN_DATA = "open-data"
OPEN_LOGS = "open-logs"
CLEAR_CACHE = "clear-cache"
ABOUT = "about"
COPY_EMAIL = "copy-email"
QUIT = "quit"
#: 只出现在托盘菜单里的动作（主窗口已经是显示状态，不需要这一项）
SHOW_WINDOW = "show-window"

#: 可勾选项的命令 id（与设置页双向同步）
CHECK_AUTO = "opt-auto-upload"
CHECK_HISTORY_SYNC = "opt-history-sync"
CHECK_THUMB = "opt-thumbnails"
CHECK_TRAY = "opt-stay-on-tray"


@dataclass(frozen=True)
class Item:
    text: str
    command: str = ""
    icon: str = ""
    gesture: str = ""
    group: str = ""
    value: str = ""

    @property
    def is_sep(self) -> bool:
        return self.text == "-"


def Of(text: str, command: str, icon: str = "", gesture: str = "") -> Item:
    return Item(text=text, command=command, icon=icon, gesture=gesture)


def Check(text: str, command: str, group: str, value: str, icon: str = "") -> Item:
    """可勾选项：同一 group 内互斥，勾选状态由界面回填（见 Controller.sync_checks）。

    规范 §五.1：勾上时在图标列画强调色勾、**不显示该项图标**；
    没勾上时要显示自己的图标，否则图标列空着、文字看起来是缩进错位的。
    """
    return Item(text=text, command=command, icon=icon, group=group, value=value)


def Sep() -> Item:
    return Item(text="-")


Menu = Tuple[str, List[Item]]


def build(email: str) -> List[Menu]:
    """按程序本身长出来的菜单树（不是套模板）。

    同步 = 往服务端送东西；历史 = 对已取回列表里的条目做操作；
    选项 = 可勾选的行为开关；工具 = 账号、排障入口；帮助 = 关于 + 邮箱。
    """
    return [
        ("同步(&S)", [
            Of("上传剪贴板", UPLOAD_CLIP, "upload", "Ctrl+Alt+V"),
            Of("上传文件", UPLOAD_FILE, "file", "Ctrl+O"),
            Sep(),
            Of("刷新列表", REFRESH, "refresh", "F5"),
        ]),
        # 助记符不能撞车：「历史(&H)」与「帮助(&H)」都是 Alt+H（规范 §五.3），
        # 帮助保留通行的 &H，历史改用 &R（Record）
        ("历史(&R)", [
            Of("取回并复制到剪贴板", FETCH, "download", "Enter"),
            Of("另存为", SAVE_AS, "save-as", "Ctrl+S"),
            Sep(),
            Of("删除选中", DELETE, "trash", "Del"),
            Of("清空全部历史", CLEAR_ALL, "clean"),
        ]),
        ("选项(&O)", [
            # 可勾选项按规范不配自身图标：勾上时图标列画强调色勾，
            # 没勾上时图标列留空 —— 同组各行的文本因此天然左对齐。
            Check("自动上传", CHECK_AUTO, "auto", "on"),
            Check("自动同步历史", CHECK_HISTORY_SYNC, "history-sync", "on"),
            Check("显示图片缩略图", CHECK_THUMB, "thumb", "on"),
            Sep(),
            Check("关闭窗口时驻留托盘", CHECK_TRAY, "tray", "on"),
        ]),
        ("工具(&T)", [
            Of("账号 / 服务器", ACCOUNT, "server"),
            Of("设置", SETTINGS, "settings", "Ctrl+,"),
            Sep(),
            Of("打开配置目录", OPEN_CONFIG, "folder"),
            Of("打开数据目录", OPEN_DATA, "db"),
            Of("打开日志目录", OPEN_LOGS, "file-text"),
            Sep(),
            Of("清除缓存", CLEAR_CACHE, "cache"),
        ]),
        ("帮助(&H)", [
            Of("关于 ClipSync", ABOUT, "about"),
            Of(email, COPY_EMAIL, "mail"),
        ]),
    ]


def tray(email: str) -> List[Item]:
    """托盘右键菜单：常用几项 + 分隔线 + 退出（规范 §五.6）。

    不把整棵菜单树搬过去 —— 之前把五个一级菜单当子菜单塞进弹层，
    弹出来是五个「同步(&S)」式的条目，还因为自绘不剥助记符而被裁成「同步(&」。
    这里按规范只留常用 3~5 项，**条目对象直接复用 build() 里的**，
    文案/图标/命令 id 仍然只有一处来源，改菜单只动一处。
    """
    by_cmd = {it.command: it for _title, items in build(email) for it in items if it.command}
    return [
        Of("显示主窗口", SHOW_WINDOW, "window"),
        Sep(),
        by_cmd[UPLOAD_CLIP],
        by_cmd[UPLOAD_FILE],
        by_cmd[REFRESH],
        Sep(),
        by_cmd[CHECK_AUTO],
        Sep(),
        # 「退出」只放在托盘菜单：主窗口菜单栏里不该有它
        # （关窗按钮 + 托盘右键才是退出入口，菜单栏放了容易被误点）
        Of("退出", QUIT, "power", "Alt+F4"),
    ]
