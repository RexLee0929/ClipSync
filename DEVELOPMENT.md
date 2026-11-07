# ClipSync 开发说明

本文面向 Windows 客户端开发者。使用方法见 [README.md](README.md)，协议字段见 [协议规范](docs/02-协议规范.md)。服务端是独立项目，不在本文的维护范围内。

## 环境

- Windows 10 1809 或更新版本；Python 3.11 或更新版本。
- 客户端运行依赖见 `client/requirements.txt`：PyQt6、cryptography、requests。
- 打包主程序需要 PyInstaller；安装器使用 .NET SDK 编译，目标为 .NET Framework 4.8。
- 执行完整测试还需要 pytest；跨端互操作测试需要 Node.js，端到端测试需要单独取得兼容的服务端源码。

## 运行与构建

在仓库根目录执行：

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r client\requirements.txt
.venv\Scripts\python.exe client\windows\main.py
```

```bat
build.cmd
build-installer.cmd
```

`build.cmd` 构建程序本体，输出到 `artifacts\ClipSync\ClipSync.exe`；`build-installer.cmd` 依赖已构建的程序本体，生成带版本号的安装包。也可以执行 `python tools\build_windows.py` 完整构建，或添加 `--no-installer` 只构建本体。

构建过程会创建或更新构建虚拟环境、生成图标与版本资源。发布程序目录前会检查构建清单、文件哈希、路径及重解析点，并保留配置等受保护文件；已有产物不符合检查时会拒绝覆盖。若程序正在运行，先退出再构建。不要并行运行多次构建。

`build.cmd` 和 `build-installer.cmd` 由 `tools/write_cmd.py` 生成，使用 GBK 编码。需要改命令内容时先改生成模板，再生成脚本，避免直接用 UTF-8 覆盖。

`python tools\build_windows.py --dev` 生成独立开发版程序，输出到 `artifacts\ClipSync-Dev\`，不生成安装包。开发版由 `client/windows/dev_runtime_hook.py` 注入 `sys._clipsync_dev` 标记：配置与数据固定放在 `%LOCALAPPDATA%\ClipSync-Dev`，不注册全局热键、不写自启动，默认关闭自动同步历史；单实例标记也与正式版分开，因此两者可以并存。这些分支只对开发版生效，不要写进用户文档。

安装器的项目文件将根目录 `README.md` 作为资源嵌入；`resources/ABOUT.md` 随程序本体打包，并会经 `payload.zip` 一起进入安装包。改完 README 后，已有安装包不会自动更新，需要重新构建安装器；改完 ABOUT 后要先重新构建程序本体并重做 `payload.zip`，再重新构建安装器，否则新安装包里仍是旧的关于框文案。

### 版本号

`installer/version.props` 是桌面客户端运行时、安装器程序集、程序版本资源和安装包名的版本来源。`client/pyproject.toml` 另有独立的 Python 包版本声明，修改版本时也需检查是否一致；`--stage source` 不会检查该声明。用 `python tools\check_version.py --stage source` 检查源码版本；构建过程中还会分别检查程序与安装器。

## 代码结构

```text
client/clipsync_core/            加密、帧格式、API、TLS、凭据保管库
client/windows/main.py           客户端入口
client/windows/dev_runtime_hook.py  开发版运行时标记（仅 `--dev` 构建注入）
client/windows/clipsync_win/     主控、界面、剪贴板、热键、路径和设置
installer/version.props          客户端版本与产品元数据
installer/winforms/              安装 / 卸载向导
resources/                       程序图标和关于框文案
tools/                           构建、版本检查、同步和验证工具
tests/                           客户端及协议测试
docs/                            协议与历史说明
```

## 改动范围

| 需求 | 修改位置 |
|---|---|
| 增加菜单项 | 在 `menu.py` 的数据表增加条目，由 `menu_builder.py` 建树并计算自绘宽度，`ui.py` 的 `run_item` 分发到 `app.py` 的控制器方法 |
| 增加设置 | 在 `config.py` 定义默认值，在 `ui.py` 添加控件及保存逻辑，在 `app.py` 应用行为并补测试 |
| 修改服务器配置 | 检查设置草稿、保存、登录 / 注册立即落盘和连接切换逻辑；保留取消设置时的隔离行为 |
| 修改剪贴板行为 | 检查 `clipboard.py` 的读取顺序和写入方式，以及 `app.py` 的去重、自动接收和回环保护 |
| 修改目录 | 通过 `paths.py` 集中解析路径；同时核对配置迁移、凭据成对复制与卸载器行为 |
| 修改客户端版本 | 修改 `installer/version.props`，检查 Python 包版本声明，再运行版本检查并重新构建 |
| 修改关于框 | 编辑 `resources/ABOUT.md`，重新构建程序本体 |
| 修改安装 / 卸载 | 检查 `installer/winforms/` 中的向导和 `Program.cs`，并在隔离目录验证 |
| 修改协议 | 检查 `client/clipsync_core/` 与兼容性测试；跨端改动需另行协调服务端 |

## 图标与配色

`resources/icon/` 保存程序图标的各尺寸素材，`tools/make_icons.py` 将素材打包为 `resources/clipsync.ico`；安装器图标位于 `installer/winforms/app.ico`。界面配色由 `theme.py` 从程序图标派生；功能图标表在 `icons.py`。

## 验证

```bat
python tests\run_all.py
python tools\check_version.py --stage source
python tools\ui_render.py
```

`run_all.py` 包含协议、TLS、目录与启动、静默启动、界面、服务器配置、关窗行为、单实例、界面规范、跨端互操作和 pytest 安全闸门。部分测试依赖打包产物、Node.js、独立服务端源码或图标素材；缺少条件时应按实际结果报告，不把跳过当作通过。`ui_render.py` 用离屏渲染检查界面。`tests/` 下另有按专题组织的 pytest 用例（如 `test_history_ui_101.py`、`test_batch_controller_101.py`、`test_save_atomic_101.py`、`test_filetypes.py`、`test_dev_isolation.py`），它们不在 `run_all.py` 的清单里，需要另跑 `python -m pytest tests` 才会执行。

安装器端到端验证由 `python tools\e2e_installer.py` 执行，会进行安装、注册表 / 快捷方式检查和卸载；先检查测试使用的隔离目录及其副作用，再决定是否运行。不要把自动化测试指向真实安装目录。

程序也支持 `--version`、`--selftest`、`--env`、`--silent`、`--minimized` 等参数。`--reset` 会清除本机设置与凭据，使用前先确认目标环境；不要对正在使用的真实配置做测试。

## 实现注意事项

- 菜单的全局上传热键由系统热键注册，其他快捷键只在主窗口注册；不要为同一上传动作重复注册。
- 服务器设置先编辑草稿，保存后才切换；登录或注册成功是会立即保存的独立操作，不能把它描述成可由取消设置撤销。
- 数据目录迁移复制保管库及密钥，目标存在同名文件时拒绝覆盖；不要只移动其中一个文件。
- 自动接收以当前连接与剪贴板变化状态判断回调是否仍有效，且不保证逐条投递。修改相关逻辑时应覆盖连接切换、剪贴板竞态及回环场景。
- 明文 HTTP 调试选项目前仅检查是否开启，未校验目标是否为回环地址；不要把界面提示当成访问控制。修改时应覆盖远程地址与回环地址测试。
- 卸载器点「卸载」时才检查运行占用，用户确认后才尝试结束进程；未完全删除时不能报告成功。目前安装目录遍历删除发生在自定义数据目录保护判断之前，若数据目录嵌在安装目录中，其内容仍可能被删除；修复前不要这样配置。
- 取回文件时临时文件供剪贴板引用；清缓存时必须保护当前剪贴板引用的文件。
- 自动同步历史与自动接收是两个独立定时器；改刷新逻辑要覆盖手动刷新在途时跳过自动刷新、选区变化使预览请求失效，以及保存设置后定时器间隔即时生效。

## 同步到发布区

`tools/sync_to_code.py` 默认只预演；`--apply` 才写入目标，目标可由 `--dest` 或 `CLIPSYNC_PUBLISH_DIR` 指定。它按白名单同步，并用发布区的 `.sync-state.json` 记录上次同步的哈希；发布区文件被外部改动时会停止，当前实现不会自动创建备份，也没有 `--force` 可以绕过。首次在没有基线的非空发布区同步时才需要 `--adopt-baseline`。新增需要发布的文件时先核对 `SOURCE_FILES` / `SOURCE_DIRS` 并预演。`--prune` 会删除发布区多余文件，不要未经确认使用。
