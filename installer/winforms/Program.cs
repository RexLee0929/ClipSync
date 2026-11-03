using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace ClipSyncSetup
{
    /// <summary>安装范围。</summary>
    public enum InstallMode { PerUser, AllUsers }

    static class Program
    {
        /// <summary>程序名只用英文。</summary>
        public const string AppName = "ClipSync";
        public const string AppId = "ClipSync";
        public const string Tagline = "端到端加密的剪贴板同步";
        public const string Author = "Rex Lee";
        public const string Email = "rexlee@rexleepro.com";

        public const string AppExe = "ClipSync.exe";
        public const string ReadmeName = "README.md";

        /// <summary>配置文件：与 exe 同目录（规范 §十）。里面只有服务器地址与账号名，不含任何令牌或密钥。</summary>
        public const string SettingsName = "config.json";

        const string UninstallSubKey =
            @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ClipSync";

        const string AppPathsSubKey =
            @"Software\Microsoft\Windows\CurrentVersion\App Paths\ClipSync.exe";

        /// <summary>开机启动项（HKCU\...\Run），值名与程序内 registry.RUN_VALUE 一致。</summary>
        const string RunSubKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        const string RunValueName = "ClipSync";

        /// <summary>程序运行时写的环境备忘（数据目录可能被用户改到任意路径，卸载时据此判断）。</summary>
        const string NoteSubKey = @"Software\ClipSync";

        // ------------------------------------------------------------ 基本信息
        static string _version;

        public static string Version
        {
            get
            {
                if (_version == null)
                {
                    var asm = typeof(Program).Assembly;
                    var info = (AssemblyInformationalVersionAttribute)Attribute.GetCustomAttribute(
                        asm, typeof(AssemblyInformationalVersionAttribute));
                    if (info != null && !string.IsNullOrEmpty(info.InformationalVersion))
                    {
                        var v = info.InformationalVersion;
                        int plus = v.IndexOf('+');
                        if (plus > 0) v = v.Substring(0, plus);
                        _version = v.Trim();
                    }
                    if (string.IsNullOrEmpty(_version))
                    {
                        var nv = asm.GetName().Version;
                        _version = nv == null ? "0.0.0" : nv.Major + "." + nv.Minor + "." + nv.Build;
                    }
                }
                return _version;
            }
        }

        // ------------------------------------------------------------ 版本比较
        /// <summary>
        /// 目标目录里已装版本的对比结论。决定「选择安装位置」页的文案和「准备安装」页的操作类型。
        /// </summary>
        public enum UpgradeKind
        {
            /// <summary>目录是空的，没装过。</summary>
            Fresh,
            /// <summary>已装版本比安装包旧 —— 正常升级。</summary>
            Update,
            /// <summary>版本相同 —— 重装 / 修复。</summary>
            Same,
            /// <summary>已装版本比安装包新 —— 降级，要提醒用户。</summary>
            Downgrade,
            /// <summary>exe 在但版本读不出来（手工拷的 / 文件损坏）。</summary>
            Unknown
        }

        /// <summary>读目标目录里已安装程序的版本号，读不到返回 null。</summary>
        public static string InstalledVersion(string dir)
        {
            try
            {
                var exe = ExePathIn(dir);
                if (!File.Exists(exe)) return null;

                var vi = FileVersionInfo.GetVersionInfo(exe);
                if (!string.IsNullOrEmpty(vi.ProductVersion)) return vi.ProductVersion.Trim();
                if (!string.IsNullOrEmpty(vi.FileVersion)) return vi.FileVersion.Trim();
            }
            catch { }
            return null;
        }

        /// <summary>把 "1.2.3" / "1.2.3.0" 这类字符串解析成可比较的版本；解析失败返回 null。</summary>
        static Version ParseVersion(string s)
        {
            if (string.IsNullOrEmpty(s)) return null;

            // 只取开头的数字和点，丢掉 "1.2.3-beta" 这类后缀
            var sb = new StringBuilder();
            foreach (var c in s.Trim())
            {
                if (char.IsDigit(c) || c == '.') sb.Append(c);
                else break;
            }

            var text = sb.ToString().Trim('.');
            if (text.Length == 0) return null;

            // 一律补齐到四段再比较。不全补齐的话，"1.2.3" 与 "1.2.3.0" 会因分量个数不同
            // 被判成不相等（Version 把缺失分量当 -1），同版本被误报成更新或降级。
            var parts = text.Split('.');
            int keep = Math.Min(parts.Length, 4);
            var padded = new StringBuilder();
            for (int i = 0; i < 4; i++)
            {
                if (i > 0) padded.Append('.');
                padded.Append(i < keep ? parts[i].PadLeft(1, '0') : "0");
            }

            try { return new Version(padded.ToString()); }
            catch { return null; }
        }

        /// <summary>纯比较：已装版本 vs 本安装包版本 → 五态之一。不碰文件系统，便于单独测试。</summary>
        public static UpgradeKind ClassifyVersions(string installed, string package)
        {
            var oldV = ParseVersion(installed);
            var newV = ParseVersion(package);
            if (oldV == null || newV == null) return UpgradeKind.Unknown;

            int cmp = oldV.CompareTo(newV);
            if (cmp < 0) return UpgradeKind.Update;
            if (cmp == 0) return UpgradeKind.Same;
            return UpgradeKind.Downgrade;
        }

        /// <summary>判定本次安装属于全新安装 / 更新 / 重装 / 降级。</summary>
        public static UpgradeKind DetectUpgrade(string dir, out string installed)
        {
            installed = null;
            try
            {
                if (!File.Exists(ExePathIn(dir))) return UpgradeKind.Fresh;
            }
            catch { return UpgradeKind.Fresh; }

            installed = InstalledVersion(dir);
            return ClassifyVersions(installed, Version);
        }

        // ------------------------------------------------------------ 安装范围
        public static InstallMode Mode = InstallMode.PerUser;
        /// <summary>
        /// 提权重启后从第几页接着走（`--resume=N`，0 或未给表示正常从头开始）。
        /// 申请提权只可能发生在「选择安装模式」页，所以值通常是 2（许可协议）。
        /// 没有它的话，提权后的新实例会退回欢迎页，用户得把模式页再点一遍。
        /// </summary>
        public static int ResumePage;

        static bool? _elevated;

        /// <summary>当前进程是否已提权（管理员）。</summary>
        public static bool IsElevated
        {
            get
            {
                if (_elevated == null)
                {
                    try
                    {
                        using (var id = WindowsIdentity.GetCurrent())
                            _elevated = new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
                    }
                    catch { _elevated = false; }
                }
                return _elevated.Value;
            }
        }

        /// <summary>64 位 Program Files。</summary>
        public static string ProgramFilesDir
        {
            get
            {
                var pf = Environment.GetEnvironmentVariable("ProgramW6432");
                if (string.IsNullOrEmpty(pf))
                    pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
                return pf;
            }
        }

        /// <summary>按安装范围给不同的默认目录。</summary>
        public static string DefaultDir(InstallMode mode)
        {
            if (mode == InstallMode.AllUsers)
                return Path.Combine(ProgramFilesDir, AppId);

            return Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Programs", AppId);
        }

        public static string DefaultDir() { return DefaultDir(Mode); }

        public static string ExePathIn(string dir) { return Path.Combine(dir, AppExe); }
        public static string ReadmePathIn(string dir) { return Path.Combine(dir, ReadmeName); }

        // ------------------------------------------------------------ 本地配置
        /// <summary>配置文件：安装目录\config.json（程序的规范，与 exe 同目录）。
        /// 里面有服务器地址、账号名与行为开关，不含令牌与密钥（那些在数据目录的 vault.json）。</summary>
        public static string SettingsPathIn(string dir)
        {
            return Path.Combine(dir, SettingsName);
        }

        /// <summary>目标目录里是否已经有用户配置。</summary>
        public static bool HasConfig(string dir)
        {
            try { return File.Exists(SettingsPathIn(dir)); }
            catch { return false; }
        }

        public static bool IsUnderProgramFiles(string dir)
        {
            try
            {
                var pf = ProgramFilesDir;
                return !string.IsNullOrEmpty(pf)
                       && dir.StartsWith(pf, StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        /// <summary>
        /// 本机装在**别处**的那一份：已装位置与 <paramref name="dir"/> 不同才返回路径。
        /// 给「选择安装位置」页用 —— 已装过、这次又换了安装模式时，不能让页面看着像首次安装。
        /// </summary>
        public static string OtherInstalledDir(string dir)
        {
            try
            {
                var installed = InstalledDir();
                if (string.IsNullOrEmpty(installed)) return null;
                if (!string.IsNullOrEmpty(dir) && Path.IsPathRooted(dir)
                    && string.Equals(Path.GetFullPath(installed).TrimEnd('\\'),
                                     Path.GetFullPath(dir).TrimEnd('\\'),
                                     StringComparison.OrdinalIgnoreCase))
                    return null;
                return Directory.Exists(installed) ? installed : null;
            }
            catch { return null; }
        }

        // ------------------------------------------------------------ 数据目录
        /// <summary>
        /// 数据目录（凭据 / 日志 / 缓存）。默认 %LOCALAPPDATA%\ClipSync，
        /// 但用户可以改到任意路径 —— 优先级：
        ///   1. settings.json 里的 storage_root
        ///   2. 卸载时读不到配置，就看程序写的环境备忘 HKCU\Software\ClipSync\DataRoot
        ///   3. 都没有 → 默认位置
        /// </summary>
        public static string DataDir(string installDir)
        {
            var fromSettings = StorageRootFromSettings(installDir);
            if (!string.IsNullOrEmpty(fromSettings)) return fromSettings;

            var fromNote = ReadNote("DataRoot");
            if (!string.IsNullOrEmpty(fromNote)) return fromNote;

            var baseDir = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrEmpty(baseDir))
                baseDir = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            return Path.Combine(baseDir, AppId);
        }

        /// <summary>默认数据目录（用于判断有没有被改走）。</summary>
        public static string DefaultDataDir
        {
            get
            {
                var baseDir = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                if (string.IsNullOrEmpty(baseDir))
                    baseDir = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
                return Path.Combine(baseDir, AppId);
            }
        }

        /// <summary>settings.json 里的 storage_root（空串表示用默认位置）。</summary>
        public static string StorageRootFromSettings(string installDir)
        {
            try
            {
                var path = SettingsPathIn(installDir);
                if (!File.Exists(path)) return null;

                var json = File.ReadAllText(path, Encoding.UTF8);
                var ser = new System.Web.Script.Serialization.JavaScriptSerializer();
                var map = ser.Deserialize<Dictionary<string, object>>(json);
                if (map == null || !map.ContainsKey("storage_root")) return null;

                var raw = map["storage_root"] as string;
                if (string.IsNullOrEmpty(raw)) return null;
                return Environment.ExpandEnvironmentVariables(raw.Trim());
            }
            catch { return null; }
        }

        // ------------------------------------------------------------ 开机自启动
        /// <summary>开机启动要写的命令行：静默启动，不弹窗。</summary>
        public static string AutostartCommand(string dir)
        {
            return "\"" + ExePathIn(dir) + "\" --silent";
        }

        public static string AutostartCommandRegistered()
        {
            // 双视图都读：程序本体是 64 位（写 64 位视图），安装器是 32 位进程
            // （默认写 32 位视图）——只读一个视图会漏掉对方写的那条。
            foreach (var view in Views)
            {
                try
                {
                    using (var root = RegistryKey.OpenBaseKey(RegistryHive.CurrentUser, view))
                    using (var k = root.OpenSubKey(RunSubKey))
                    {
                        var v = k == null ? null : k.GetValue(RunValueName) as string;
                        if (!string.IsNullOrEmpty(v)) return v;
                    }
                }
                catch { }
            }
            return null;
        }

        public static bool IsAutostartEnabled()
        {
            var v = AutostartCommandRegistered();
            return !string.IsNullOrEmpty(v);
        }

        /// <summary>写入 / 取消开机启动（两个注册表视图都动）。返回是否成功。</summary>
        public static bool SetAutostart(string dir, bool on)
        {
            bool ok = false;
            // 双视图：程序本体（64 位）写的是 64 位视图，安装器默认写 32 位视图。
            // 只删自己那个视图的话，卸载后另一个视图里的那条会永远留着，
            // 用户在「任务管理器 → 启动」里还能看到一个指向已删除目录的项。
            foreach (var view in Views)
            {
                try
                {
                    using (var root = RegistryKey.OpenBaseKey(RegistryHive.CurrentUser, view))
                    using (var k = root.CreateSubKey(RunSubKey))
                    {
                        if (k == null) continue;
                        if (on) k.SetValue(RunValueName, AutostartCommand(dir));
                        else if (k.GetValue(RunValueName) != null) k.DeleteValue(RunValueName, false);
                        ok = true;
                    }
                }
                catch { }
            }
            return ok;
        }

        /// <summary>把开机项修正到指向本次安装目录（升级换了目录时必须改）。</summary>
        public static void SyncAutostart(string dir)
        {
            try
            {
                var cur = AutostartCommandRegistered();
                if (string.IsNullOrEmpty(cur)) return;
                if (!string.Equals(cur, AutostartCommand(dir), StringComparison.OrdinalIgnoreCase))
                    SetAutostart(dir, true);
            }
            catch { }
        }

        // ------------------------------------------------------------ 目录位置
        /// <summary>桌面可能被 OneDrive 重定向，必须读注册表拿真实路径。</summary>
        public static string DesktopDir(bool allUsers)
        {
            if (allUsers)
            {
                var common = Environment.GetFolderPath(Environment.SpecialFolder.CommonDesktopDirectory);
                if (!string.IsNullOrEmpty(common)) return common;
            }

            try
            {
                using (var k = Registry.CurrentUser.OpenSubKey(
                    @"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"))
                {
                    var v = k == null ? null : k.GetValue("Desktop") as string;
                    if (!string.IsNullOrEmpty(v))
                    {
                        var p = Environment.ExpandEnvironmentVariables(v);
                        if (Directory.Exists(p)) return p;
                    }
                }
            }
            catch { }

            var d = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if (!Directory.Exists(d))
            {
                try { Directory.CreateDirectory(d); } catch { }
            }
            return d;
        }

        public static string StartMenuDir(bool allUsers)
        {
            var f = allUsers
                ? Environment.SpecialFolder.CommonPrograms
                : Environment.SpecialFolder.Programs;
            return Environment.GetFolderPath(f);
        }

        // ------------------------------------------------------------ 注册表
        /// <summary>两个视图都看：本进程是 32 位，Default 会落到 Wow6432Node，
        /// 而 64 位「设置 → 应用」读的是另一侧；旧版本装出来的登记项也可能在 32 位侧。</summary>
        static readonly RegistryView[] Views = { RegistryView.Registry64, RegistryView.Registry32 };

        static RegistryKey OpenUninstallKey(bool allUsers, RegistryView view, bool writable)
        {
            var hive = allUsers ? RegistryHive.LocalMachine : RegistryHive.CurrentUser;
            var root = RegistryKey.OpenBaseKey(hive, view);
            return writable ? root.CreateSubKey(UninstallSubKey) : root.OpenSubKey(UninstallSubKey);
        }

        /// <summary>已安装的目录：先找「所有用户」，再找「当前用户」；两个注册表视图都看。</summary>
        public static string InstalledDir()
        {
            foreach (var all in new[] { true, false })
            {
                foreach (var view in Views)
                {
                    try
                    {
                        using (var k = OpenUninstallKey(all, view, false))
                        {
                            var v = k == null ? null : k.GetValue("InstallLocation") as string;
                            if (!string.IsNullOrEmpty(v)) return v;
                        }
                    }
                    catch { }
                }
            }
            return null;
        }

        public static bool InstalledForAllUsers()
        {
            foreach (var view in Views)
            {
                try
                {
                    using (var k = OpenUninstallKey(true, view, false)) if (k != null) return true;
                }
                catch { }
            }
            return false;
        }

        static void WriteUninstallEntry(string dir, InstallMode mode)
        {
            try
            {
                // 写入固定 64 位视图：无论本进程是多少位，64 位的应用列表都能读到
                using (var k = OpenUninstallKey(mode == InstallMode.AllUsers, RegistryView.Registry64, true))
                {
                    if (k == null) return;
                    k.SetValue("DisplayName", AppName);
                    k.SetValue("DisplayVersion", Version);
                    k.SetValue("Publisher", Author);
                    k.SetValue("Contact", Email);
                    k.SetValue("InstallLocation", dir);
                    k.SetValue("DisplayIcon", ExePathIn(dir));
                    k.SetValue("UninstallString", "\"" + Path.Combine(dir, "uninstall.exe") + "\"");
                    k.SetValue("QuietUninstallString",
                        "\"" + Path.Combine(dir, "uninstall.exe") + "\" --uninstall --silent");
                    k.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
                    k.SetValue("EstimatedSize", DirSizeKb(dir), RegistryValueKind.DWord);
                    k.SetValue("NoModify", 1, RegistryValueKind.DWord);
                    k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                }
            }
            catch { }
        }

        /// <summary>支持 Win+R 直接输入 ClipSync 启动。</summary>
        static void WriteAppPath(string dir, InstallMode mode)
        {
            try
            {
                var hive = mode == InstallMode.AllUsers ? RegistryHive.LocalMachine : RegistryHive.CurrentUser;
                // 写入固定 64 位视图：Win+R 的解析在 64 位系统上读的是这一侧
                using (var root = RegistryKey.OpenBaseKey(hive, RegistryView.Registry64))
                using (var k = root.CreateSubKey(AppPathsSubKey))
                {
                    if (k == null) return;
                    k.SetValue("", ExePathIn(dir));
                    k.SetValue("Path", dir);
                }
            }
            catch { }
        }

        static void RemoveAppPaths()
        {
            foreach (var all in new[] { true, false })
            {
                foreach (var view in Views)          // 旧版本可能写在 32 位视图里，一并清干净
                {
                    try
                    {
                        var hive = all ? RegistryHive.LocalMachine : RegistryHive.CurrentUser;
                        using (var root = RegistryKey.OpenBaseKey(hive, view))
                        {
                            if (root.OpenSubKey(AppPathsSubKey) != null)
                                root.DeleteSubKeyTree(AppPathsSubKey, false);
                        }
                    }
                    catch { }
                }
            }
        }

        static void RemoveUninstallEntries()
        {
            foreach (var all in new[] { true, false })
            {
                foreach (var view in Views)          // 旧版本写在 32 位视图里，一并清干净
                {
                    try
                    {
                        var hive = all ? RegistryHive.LocalMachine : RegistryHive.CurrentUser;
                        using (var root = RegistryKey.OpenBaseKey(hive, view))
                        {
                            if (root.OpenSubKey(UninstallSubKey) != null)
                                root.DeleteSubKeyTree(UninstallSubKey, false);
                        }
                    }
                    catch { }
                }
            }
        }

        static void WriteNote(string name, string value)
        {
            try
            {
                using (var k = Registry.CurrentUser.CreateSubKey(NoteSubKey))
                {
                    if (k != null) k.SetValue(name, value ?? "");
                }
            }
            catch { }
        }

        static string ReadNote(string name)
        {
            try
            {
                using (var k = Registry.CurrentUser.OpenSubKey(NoteSubKey))
                {
                    var v = k == null ? null : k.GetValue(name) as string;
                    return string.IsNullOrEmpty(v) ? null : v;
                }
            }
            catch { return null; }
        }

        static void RemoveNotes()
        {
            try { Registry.CurrentUser.DeleteSubKeyTree(NoteSubKey, false); }
            catch { }
        }

        static int DirSizeKb(string dir)
        {
            try
            {
                long sum = 0;
                foreach (var f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories))
                {
                    try { sum += new FileInfo(f).Length; } catch { }
                }
                return (int)Math.Min(int.MaxValue, sum / 1024);
            }
            catch { return 4096; }
        }

        // ------------------------------------------------------------ 入口
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool SetProcessDPIAware();

        [STAThread]
        static void Main(string[] args)
        {
            // 必须在建任何窗口前声明 DPI 感知，否则 150% 缩放下窗口会被系统按比例缩小
            try { SetProcessDPIAware(); } catch { }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            // 未捕获异常：自绘对话框兜住（规范 §二.1 —— 只能弹的场景用自绘，一律不响提示音）。
            // 挂上以后任何界面异常都不会再弹系统 .NET 异常框（那是系统框 + 提示音，明令禁止）。
            Application.ThreadException += delegate (object s, ThreadExceptionEventArgs e)
            {
                Fatal(e.Exception);
            };
            AppDomain.CurrentDomain.UnhandledException += delegate (object s, UnhandledExceptionEventArgs e)
            {
                Fatal(e.ExceptionObject as Exception);
            };

            // 卸载：先复制到临时目录，再从临时目录执行，才能真正删掉安装目录
            int runIdx = Array.IndexOf(args, "--uninstall-run");
            if (runIdx >= 0 && args.Length > runIdx + 1)
            {
                var targetDir = args[runIdx + 1];
                // 静默卸载：/S、--silent 或 --quiet 都认，用于「设置 → 应用」的静默卸载与自动化验证
                if (HasFlag(args, "--silent") || HasFlag(args, "/S") || HasFlag(args, "--quiet"))
                {
                    int code = 0;
                    try
                    {
                        RemoveAll(targetDir, true, null);   // 静默卸载保留个人设置与凭据
                    }
                    catch { code = 1; }                     // 仍被占用 / 有残留：退出码照实报
                    // 成功才连安装目录里的 uninstall.exe 一起清；失败必须保住它，
                    // 否则用户卸不掉、也没有卸载入口了（e2e 实测踩过）。
                    ScheduleCleanup(targetDir, code == 0);
                    Environment.Exit(code);
                    return;
                }
                Application.Run(new UninstallForm(targetDir));
                return;
            }

            var self = Path.GetFileNameWithoutExtension(Application.ExecutablePath);
            bool isUninstall = self.Equals("uninstall", StringComparison.OrdinalIgnoreCase)
                               || (args.Length > 0 && args[0] == "--uninstall");

            if (isUninstall)
            {
                RelaunchForUninstall(HasFlag(args, "--silent") || HasFlag(args, "/S") || HasFlag(args, "--quiet"));
                return;
            }

            // 提权重启后的实例：安装范围已经确定
            if (Array.IndexOf(args, "--all-users") >= 0) Mode = InstallMode.AllUsers;

            // 提权重启后接着走（--resume=N）：用户刚选完模式，不该再从欢迎页点一遍
            foreach (var a in args)
                if (a.StartsWith("--resume=", StringComparison.Ordinal))
                {
                    int page;
                    if (int.TryParse(a.Substring("--resume=".Length), out page)) ResumePage = page;
                }

            if (args.Length > 0 && args[0] == "--silent")
            {
                try
                {
                    // 静默安装：两个快捷方式都建；/autostart 时才登记开机启动（供自动化验证）。
                    // --dir 仅供自动化验证把程序装进临时目录（规范 §四：测试不许碰真实安装目录）。
                    var dir = SilentDirArg(args);
                    DoInstall(string.IsNullOrEmpty(dir) ? DefaultDir() : dir, Mode,
                              true, true, HasFlag(args, "/autostart"), false, null);
                    Environment.Exit(0);
                }
                catch { Environment.Exit(1); }
                return;
            }

            Application.Run(new InstallForm());
        }

        // ------------------------------------------------------------ 提权
        /// <summary>
        /// 未捕获异常的兜底三件套（规范 §二.1）：写 %TEMP% 日志 → 自绘错误框 → 「打开日志」。
        /// UI 线程异常走 Application.ThreadException，其余走 AppDomain.UnhandledException；
        /// 后者跟着崩溃线程走 —— 若不在 UI 线程，先 Invoke 切回去再建窗
        /// （WinForms 控件在 MTA 工作线程上 ShowDialog 不可靠）。
        /// </summary>
        static void Fatal(Exception ex)
        {
            string log = null;
            try
            {
                log = Path.Combine(Path.GetTempPath(), AppId + "-setup-error.log");
                File.AppendAllText(log,
                    "---- " + DateTime.Now + "  v" + Version + Environment.NewLine
                    + (ex == null ? "(未知异常)" : ex.ToString())
                    + Environment.NewLine + Environment.NewLine);
            }
            catch { log = null; }

            // 有向导开着就挂在它上面（居中在向导，别居中到屏幕）；没有就屏幕居中
            Form owner = null;
            try { if (Application.OpenForms.Count > 0) owner = Application.OpenForms[0]; } catch { }

            if (owner != null && owner.InvokeRequired)
            {
                try
                {
                    owner.BeginInvoke(new Action(delegate { ShowFatal(owner, log); }));
                    return;
                }
                catch { }    // 窗口正在关闭等竞态：退回直接弹
            }
            ShowFatal(owner, log);
        }

        static void ShowFatal(IWin32Window owner, string log)
        {
            try
            {
                MsgDialog.Error(owner,
                    log == null
                        ? "安装程序遇到没有预料到的问题，可能无法继续。\n\n"
                          + "详细信息未能写入日志文件，请把上述情况反馈给作者。"
                        : "安装程序遇到没有预料到的问题，可能无法继续。\n\n"
                          + "详细信息已写入日志文件，可以点「打开日志」查看。",
                    log);
            }
            catch { }
        }

        /// <summary>命令行里有没有这个开关（大小写不敏感）。</summary>
        static bool HasFlag(string[] args, string flag)
        {
            foreach (var a in args)
                if (string.Equals(a, flag, StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        /// <summary>静默安装的 /DIR=路径 或 --dir 路径；没有就返回 null。</summary>
        static string SilentDirArg(string[] args)
        {
            for (int i = 0; i < args.Length; i++)
            {
                var a = args[i];
                if (a.StartsWith("/DIR=", StringComparison.OrdinalIgnoreCase))
                    return a.Substring(5).Trim('"');
                if (string.Equals(a, "--dir", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                    return args[i + 1].Trim('"');
            }
            return null;
        }

        /// <summary>以管理员身份重新启动自己。用户取消 UAC 时返回 false。</summary>
        public static bool RelaunchAsAdmin(string arguments)
        {
            try
            {
                Process.Start(new ProcessStartInfo(Application.ExecutablePath, arguments)
                {
                    UseShellExecute = true,
                    Verb = "runas"
                });
                return true;
            }
            catch { return false; }
        }

        static void RelaunchForUninstall(bool silent)
        {
            var dir = InstalledDir();
            if (string.IsNullOrEmpty(dir))
                dir = Path.GetDirectoryName(Application.ExecutablePath);

            bool needAdmin = (InstalledForAllUsers() || IsUnderProgramFiles(dir)) && !IsElevated;

            try
            {
                var tmp = Path.Combine(Path.GetTempPath(),
                    "ClipSync-uninstall-" + Process.GetCurrentProcess().Id + ".exe");
                File.Copy(Application.ExecutablePath, tmp, true);

                var psi = new ProcessStartInfo(tmp,
                    "--uninstall-run \"" + dir + "\"" + (silent ? " --silent" : ""))
                {
                    UseShellExecute = true
                };
                if (needAdmin) psi.Verb = "runas";   // 删 Program Files / HKLM 需要提权

                var child = Process.Start(psi);
                // 静默卸载要等子进程删完再退出，否则父进程先走会让子进程被杀掉。
                // 退出码也要回传：子进程因「程序还在运行」拒绝卸载时，父进程不能报 0
                // （调用方/脚本据此判断成功与否，报 0 等于谎报成功）。
                if (silent && child != null)
                {
                    child.WaitForExit();
                    Environment.ExitCode = child.ExitCode;
                }
            }
            catch (Exception ex)
            {
                // 自绘对话框（规范 §二.1）：居中在安装器上、无图标、不响提示音
                var owner = Application.OpenForms.Count > 0 ? Application.OpenForms[0] : null;
                MsgDialog.Info(owner, "无法启动卸载程序：\n" + ex.Message
                    + "\n\n可以手动到安装目录里运行 uninstall.exe。");
            }
        }

        // ------------------------------------------------------------ 安装
        public static void DoInstall(string dir, InstallMode mode, bool desktopShortcut,
                                     bool startMenuShortcut, bool autostart, Action<int, string> progress)
        {
            DoInstall(dir, mode, desktopShortcut, startMenuShortcut, autostart, false, progress);
        }

        /// <param name="resetConfig">
        /// true = 用户勾了「覆盖现有配置」，装完删掉旧 config.json 让程序重建默认；
        /// false（默认）= 完全不动配置文件，不读不写不改时间戳。
        /// 注意凭据在数据目录的 vault.json 里，任何情况下都不由安装程序碰。
        /// </param>
        public static void DoInstall(string dir, InstallMode mode, bool desktopShortcut,
                                     bool startMenuShortcut, bool autostart, bool resetConfig,
                                     Action<int, string> progress)
        {
            // 执行函数开头只复查、不静默杀（规范 §三.1-7，安装/卸载两侧同款）：
            // 向导已经在「准备安装」页给过「结束进程并继续」的选择，这里再发现占用
            // 就抛 StillRunningException，让调用方切「正在运行」页 —— 之前在这里
            // 静默 KillRunning 会绕过用户确认（本程序常驻托盘，向导停留期间
            // 被打开就可能被无提示杀掉）。消息条里带路径，异常信息不至于只剩一句空话。
            var running = RunningInstances(dir, false);
            if (running.Length > 0)
                throw new StillRunningException("文件正被占用：" + running[0]);

            Directory.CreateDirectory(dir);

            var asm = Assembly.GetExecutingAssembly();
            using (var s = asm.GetManifestResourceStream("payload.zip"))
            {
                if (s == null) throw new Exception("安装包数据缺失（payload.zip 未嵌入）");

                using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
                {
                    int total = 0;
                    foreach (var e in zip.Entries)
                        if (!e.FullName.EndsWith("/")) total++;

                    int i = 0;
                    foreach (var e in zip.Entries)
                    {
                        if (e.FullName.EndsWith("/")) continue;

                        var target = Path.Combine(dir, e.FullName.Replace('/', '\\'));
                        var d = Path.GetDirectoryName(target);
                        if (!string.IsNullOrEmpty(d)) Directory.CreateDirectory(d);

                        e.ExtractToFile(target, true);

                        i++;
                        if (progress != null)
                            progress(total == 0 ? 100 : i * 100 / total, e.Name);
                    }
                }
            }

            // 使用说明随程序一起装进去，用户可自行打开（完成页不放复选框，规范 §三）
            try
            {
                File.WriteAllText(ReadmePathIn(dir), Readme, new UTF8Encoding(false));
            }
            catch { }

            // 配置文件：默认一个字节都不碰（用户的服务器与账号设置要保住）。
            // 勾了「覆盖现有配置」才删掉，程序下次启动重建默认值。
            if (resetConfig)
            {
                try
                {
                    var settings = SettingsPathIn(dir);
                    if (File.Exists(settings)) File.Delete(settings);
                }
                catch { }
            }

            // 卸载入口：把安装器自身复制成 uninstall.exe
            try
            {
                var self = Application.ExecutablePath;
                var dst = Path.Combine(dir, "uninstall.exe");
                if (!string.Equals(self, dst, StringComparison.OrdinalIgnoreCase))
                    File.Copy(self, dst, true);
            }
            catch { }

            bool allUsers = mode == InstallMode.AllUsers;
            if (desktopShortcut)
                CreateShortcut(Path.Combine(DesktopDir(allUsers), AppName + ".lnk"), dir);
            if (startMenuShortcut)
                CreateShortcut(Path.Combine(StartMenuDir(allUsers), AppName + ".lnk"), dir);

            WriteUninstallEntry(dir, mode);
            WriteAppPath(dir, mode);

            // 开机启动：升级换了目录要把旧项修正过来，不管这次有没有勾
            if (autostart) SetAutostart(dir, true);
            else SyncAutostart(dir);

            // 记下真实路径：数据目录可能被用户改到任意位置，卸载时要据此判断，不能乱删
            WriteNote("InstallDir", dir);
            WriteNote("DataRoot", DataDir(dir));
            WriteNote("ConfigDir", dir);
            WriteNote("InstalledVersion", Version);
        }

        static void CreateShortcut(string lnkPath, string targetDir)
        {
            try
            {
                var d = Path.GetDirectoryName(lnkPath);
                if (!string.IsNullOrEmpty(d) && !Directory.Exists(d)) Directory.CreateDirectory(d);

                var t = Type.GetTypeFromProgID("WScript.Shell");
                if (t == null) return;
                var shell = Activator.CreateInstance(t);
                var lnk = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell,
                    new object[] { lnkPath });
                var lt = lnk.GetType();
                var exe = ExePathIn(targetDir);
                lt.InvokeMember("TargetPath", BindingFlags.SetProperty, null, lnk, new object[] { exe });
                lt.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, lnk, new object[] { targetDir });
                lt.InvokeMember("IconLocation", BindingFlags.SetProperty, null, lnk, new object[] { exe + ",0" });
                lt.InvokeMember("Description", BindingFlags.SetProperty, null, lnk, new object[] { AppName });
                lt.InvokeMember("Save", BindingFlags.InvokeMethod, null, lnk, null);
            }
            catch { }
        }

        // ------------------------------------------------------------ 卸载
        /// <summary>
        /// 执行函数（DoInstall / RemoveAll）开头发现目标程序又在运行 —— 向导据此切到
        /// 「正在运行」页，而不是当失败处理。消息里带被占用的文件路径，便于日志定位。
        /// </summary>
        public class StillRunningException : Exception
        {
            public StillRunningException() : base() { }
            public StillRunningException(string message) : base(message) { }
        }

        /// <summary>
        /// 清理安装痕迹，返回删除的文件数。
        /// keepConfig = true 时保留本机配置与登录凭据：
        ///   · 安装目录下的 config\settings.json
        ///   · 数据目录里的 vault.json（登录凭据，删了就要重新登录）
        /// 数据目录如果被用户改到了别处，只提示不删除 —— 那是用户指定的位置，可能还有别的东西。
        /// </summary>
        public static int RemoveAll(string dir, bool keepConfig, Action<int, string> progress)
        {
            // 占用进程不在这里杀：页面层已经按规范「先问再杀」（确认页 → 占用页由用户决定），
            // 走到这里还活着，只能是检查之后到动手之前这段时间新启动的 —— 静默杀等于无提示地
            // 关掉用户没同意关的东西（安装侧 DoInstall 同样只做预检不杀）。抛出去让向导切占用页。
            if (RunningInstances(dir, false).Length > 0)
                throw new StillRunningException();

            const int Steps = 4;
            int step = 0;
            Action<string> tick = delegate(string msg)
            {
                step++;
                if (progress != null) progress(step * 100 / Steps, msg);
            };

            // 数据目录要在删配置之前问出来（配置删了就不知道用户改到哪了）
            var dataDir = DataDir(dir);
            bool dataIsCustom = !string.IsNullOrEmpty(dataDir)
                && !string.Equals(
                    Path.GetFullPath(dataDir).TrimEnd('\\'),
                    Path.GetFullPath(DefaultDataDir).TrimEnd('\\'),
                    StringComparison.OrdinalIgnoreCase);

            // 1. 注册表：卸载登记、App Paths、开机启动
            RemoveUninstallEntries();
            RemoveAppPaths();
            SetAutostart(dir, false);
            tick("清理注册表");

            // 2. 快捷方式：当前用户与所有用户的位置都清一遍
            foreach (var all in new[] { false, true })
            {
                TryDelete(Path.Combine(DesktopDir(all), AppName + ".lnk"));
                TryDelete(Path.Combine(StartMenuDir(all), AppName + ".lnk"));
            }
            tick("删除快捷方式");

            // 3. 安装目录（勾了保留就跳过用户配置）
            int removed = 0;
            if (Directory.Exists(dir))
            {
                foreach (var f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories))
                {
                    if (keepConfig && IsUserConfigFile(f, dir)) continue;
                    if (TryDelete(f)) removed++;
                }

                // 卸载器自己的 exe 常常正被父进程占用：多试几次，仍不行就交给
                // ScheduleCleanup 在进程退出后删（RemainingFiles 也不把它算残留）。
                var selfExe = Path.Combine(dir, "uninstall.exe");
                for (int i = 0; i < 5 && File.Exists(selfExe); i++)
                {
                    TryDelete(selfExe);
                    if (!File.Exists(selfExe)) break;
                    Thread.Sleep(120);
                }

                var dirs = Directory.GetDirectories(dir, "*", SearchOption.AllDirectories);
                Array.Sort(dirs, delegate(string a, string b) { return b.Length.CompareTo(a.Length); });
                foreach (var d in dirs)
                {
                    try { if (Directory.GetFileSystemEntries(d).Length == 0) Directory.Delete(d); }
                    catch { }
                }

                try
                {
                    if (Directory.GetFileSystemEntries(dir).Length == 0) Directory.Delete(dir);
                }
                catch { }
            }
            tick("删除程序文件");

            // 4. 数据目录（勾了保留就不动它；用户自定义位置一律不动）+ 环境备忘收尾
            if (!keepConfig && !dataIsCustom)
            {
                try
                {
                    if (Directory.Exists(dataDir)) Directory.Delete(dataDir, true);
                }
                catch { }
            }
            RemoveNotes();     // 前面的步骤都用完备忘了，最后删
            tick(keepConfig ? "保留个人数据" : (dataIsCustom ? "跳过自定义数据目录" : "清理缓存与凭据"));

            return removed;
        }

        /// <summary>
        /// 卸载后复查：安装目录里还剩多少文件（keepConfig 时不算保留下来的配置）。
        /// 逐文件 TryDelete 会吞掉占用/权限导致的失败，不能凭它报「已移除」——
        /// 完成页必须先核实目录（规范 §五）。
        /// </summary>
        public static int RemainingFiles(string dir, bool keepConfig)
        {
            try
            {
                if (!Directory.Exists(dir)) return 0;
                int n = 0;
                foreach (var f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories))
                {
                    if (keepConfig && IsUserConfigFile(f, dir)) continue;
                    // 卸载器自己的 exe 不算残留：可能正被父进程占用，由 ScheduleCleanup
                    // 在进程退出后删；算成残留会让完成页永远报失败。
                    if (Path.GetFileName(f).Equals("uninstall.exe", StringComparison.OrdinalIgnoreCase))
                        continue;
                    n++;
                }
                return n;
            }
            catch { return 1; }   // 读不了也算「有残留」，宁可不报成功
        }

        /// <summary>安装目录里属于用户个人数据的文件（配置与凭据副本）。</summary>
        public static bool IsUserConfigFile(string fullPath, string installDir)
        {
            try
            {
                var name = Path.GetFileName(fullPath);
                return string.Equals(name, SettingsName, StringComparison.OrdinalIgnoreCase)
                       || string.Equals(name, "error.log", StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        /// <summary>卸载勾了保留后仍在的用户数据清单，用于完成页说明。</summary>
        public static string KeptConfigFiles(string dir)
        {
            try
            {
                var names = new List<string>();
                if (File.Exists(SettingsPathIn(dir))) names.Add(SettingsName);

                var dataDir = DataDir(dir);
                if (Directory.Exists(dataDir))
                {
                    if (File.Exists(Path.Combine(dataDir, "vault.json"))) names.Add("登录凭据 vault.json");
                    if (Directory.Exists(Path.Combine(dataDir, "logs"))) names.Add("日志目录");
                }
                return names.Count == 0 ? "（未发现个人数据）" : string.Join("、", names.ToArray());
            }
            catch { return "（无法读取）"; }
        }

        /// <summary>
        /// 保留的配置与凭据文件的**完整地址**（完成页单独一行显示，过长用省略号截断）。
        /// 与 KeptConfigFiles 的清单一一对应 —— 清单说「包含什么」，这里说「在哪」。
        /// </summary>
        public static string KeptConfigPaths(string dir)
        {
            try
            {
                var paths = new List<string>();
                var settings = SettingsPathIn(dir);
                if (File.Exists(settings)) paths.Add(settings);

                var dataDir = DataDir(dir);
                if (Directory.Exists(dataDir))
                {
                    var vault = Path.Combine(dataDir, "vault.json");
                    if (File.Exists(vault)) paths.Add(vault);
                    var logs = Path.Combine(dataDir, "logs");
                    if (Directory.Exists(logs)) paths.Add(logs);
                }
                return string.Join("、", paths.ToArray());
            }
            catch { return ""; }
        }

        static bool TryDelete(string path)
        {
            try
            {
                if (File.Exists(path)) { File.Delete(path); return true; }
            }
            catch { }
            return false;
        }

        /// <summary>
        /// 在指定目录下运行的实例。
        ///
        /// <paramref name="assumeUnknown"/>（默认 true）表示「拿不到模块路径的也算在运行」——
        /// 给界面用（占用页宁可多提示，也别等写文件时才炸）。
        /// 但执行函数（DoInstall / RemoveAll）的复查必须传 false：别的权限级别下跑着的
        /// 实例连路径都读不到（MainModule 抛异常），宽松判定会把无关实例算进来，
        /// 让一次正常安装硬失败 —— 真正被占用的文件会在写盘时抛 IO 异常，另有映射兜底。
        /// </summary>
        public static Process[] RunningInstances(string dir, bool assumeUnknown = true)
        {
            var list = new List<Process>();
            try
            {
                var root = string.IsNullOrEmpty(dir) ? null : dir.TrimEnd('\\') + "\\";
                foreach (var p in Process.GetProcessesByName(AppId))
                {
                    string exe = null;
                    try { exe = p.MainModule == null ? null : p.MainModule.FileName; } catch { }

                    bool unknown = string.IsNullOrEmpty(exe);
                    if (root == null
                        || (!unknown && exe.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                        || (unknown && assumeUnknown))
                        list.Add(p);
                }
            }
            catch { }
            return list.ToArray();
        }

        /// <summary>结束安装目录下运行的实例，返回结束掉的个数。安装/卸载共用。</summary>
        public static int KillRunning(string dir)
        {
            int n = 0;
            foreach (var p in RunningInstances(dir))
            {
                try
                {
                    p.Kill();
                    p.WaitForExit(3000);
                    n++;
                }
                catch { }
            }
            return n;
        }

        /// <summary>异常消息是不是「文件被其它进程占用」。中英文 Windows 的措辞都认。</summary>
        public static bool LooksLikeFileInUse(string msg)
        {
            if (string.IsNullOrEmpty(msg)) return false;
            return msg.IndexOf("正由另一进程使用", StringComparison.Ordinal) >= 0
                || msg.IndexOf("另一个程序正在使用", StringComparison.Ordinal) >= 0
                || msg.IndexOf("being used by another process", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        /// <summary>从异常消息里抠出被占用的文件路径，取不到就返回 null。</summary>
        public static string QuotedPath(string msg)
        {
            if (string.IsNullOrEmpty(msg)) return null;
            int a = msg.IndexOf('"');
            if (a < 0) return null;
            int b = msg.IndexOf('"', a + 1);
            if (b < 0) return null;
            return msg.Substring(a + 1, b - a - 1);
        }

        /// <summary>临时副本用完把自己删掉。</summary>
        public static void ScheduleSelfDelete()
        {
            try
            {
                var self = Application.ExecutablePath;
                var tmp = Path.GetTempPath();
                if (!self.StartsWith(tmp, StringComparison.OrdinalIgnoreCase)) return;

                Process.Start(new ProcessStartInfo("cmd.exe",
                    "/c timeout /t 2 >nul & del /f /q \"" + self + "\"")
                {
                    CreateNoWindow = true,
                    UseShellExecute = false,
                    WindowStyle = ProcessWindowStyle.Hidden
                });
            }
            catch { }
        }

        /// <summary>
        /// 静默卸载收尾：本进程占着临时副本，无法自删；交给一个稍后启动的 cmd
        /// 在父进程退出后清掉临时副本、安装目录里残留的 uninstall.exe 与空目录。
        /// </summary>
        /// <param name="removeInstall">
        /// true（默认）= 卸载成功：临时副本、安装目录里的 uninstall.exe 与空目录都删掉；
        /// false = 卸载失败（程序还在运行 / 有残留）：**必须保住安装目录里的 uninstall.exe**，
        /// 否则用户既卸不掉也找不到卸载入口了，只能重装一次。临时副本照旧删。
        /// </param>
        public static void ScheduleCleanup(string dir, bool removeInstall = true)
        {
            try
            {
                var self = Application.ExecutablePath;              // 临时目录里的副本
                var localExe = Path.Combine(dir, "uninstall.exe");  // 安装目录里的本体
                var cmd = "/c timeout /t 3 >nul"
                          + " & del /f /q \"" + self + "\"";
                if (removeInstall)
                    cmd += " & del /f /q \"" + localExe + "\""
                           + " & rmdir \"" + dir + "\"";

                Process.Start(new ProcessStartInfo("cmd.exe", cmd)
                {
                    CreateNoWindow = true,
                    UseShellExecute = false,
                    WindowStyle = ProcessWindowStyle.Hidden
                });
            }
            catch { }
        }

        /// <summary>安装/卸载完成后启动程序。静默启动过就直接开窗口，用户点了才看得见。</summary>
        public static void Launch(string dir)
        {
            try { Process.Start(ExePathIn(dir)); } catch { }
        }

        // 说明文件仍随程序写进安装目录（用户随时可自己打开）；
        // 但完成页不再放「查看使用说明」复选框 —— 规范 §三 完成页：只放「立即运行」一个。

        // ------------------------------------------------------------ 内嵌文本
        static string _license;

        /// <summary>许可协议，安装时展示。</summary>
        public static string License
        {
            get
            {
                // 内嵌的 LICENSE 是 LF 行尾；WinForms 的 TextBox 只认 \r\n，
                // 不归一化的话整篇文字会挤成一段。这里统一成 CRLF 再交给界面。
                if (_license == null)
                    _license = ToCrlf(Resource("LICENSE", DefaultLicense));
                return _license;
            }
        }

        /// <summary>把任意行尾（LF / CRLF / CR）统一成 CRLF。</summary>
        static string ToCrlf(string text)
        {
            if (string.IsNullOrEmpty(text)) return text;
            return text.Replace("\r\n", "\n").Replace("\r", "\n").Replace("\n", "\r\n");
        }

        static string _readme;

        /// <summary>使用说明，安装时写进安装目录。</summary>
        public static string Readme
        {
            get
            {
                if (_readme == null) _readme = Resource("README", "# " + AppName);
                return _readme;
            }
        }

        static string Resource(string name, string fallback)
        {
            try
            {
                using (var s = typeof(Program).Assembly.GetManifestResourceStream(name))
                {
                    if (s == null) return fallback + "\r\n";
                    using (var r = new StreamReader(s, Encoding.UTF8))
                        return r.ReadToEnd();
                }
            }
            catch { return fallback + "\r\n"; }
        }

        /// <summary>LICENSE 未嵌入时的兜底文案（正常构建不会走到这里）。</summary>
        const string DefaultLicense = "MIT License";
    }
}
