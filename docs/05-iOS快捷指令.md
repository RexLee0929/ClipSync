# 05 · iPhone 快捷指令

iOS 上没有常驻后台，所以这一端**只有主动模式**：运行一次快捷指令，做一次上传或取回。
（没有自动监听剪贴板 —— 这是 iOS 的限制，也是你要求的形态。）

## 原理

快捷指令本身没有加解密能力，所以真正的加解密放在**服务端托管的一个网页**里完成：

```
快捷指令
  │ 1. 取剪贴板
  │ 2. 拼一个 URL：  https://<server>/ios/bridge.html#cmd=upload&t=<URL编码的文本>
  │ 3. 「在网页上运行 JavaScript」——Safari 打开该页面，页面用 WebCrypto
  │    做 PBKDF2 + HKDF + AES-GCM，然后 fetch 上传密文
  │ 4. JS 把结果 JSON 交回快捷指令
  ▼
完成（通知 / 复制到剪贴板）
```

- 页面和 API **同源**，不存在跨域问题
- URL 的 `#` 片段**不会发给服务器**（但可能留在 Safari 历史里，见「安全注意」）
- 加解密全在 Safari 进程里，服务端只见密文

浏览器打开 `https://<server>/ios/bridge.html` 应该能看到 ClipSync Bridge 页面；
如果 404，检查服务端配置的 `ios_bridge_enabled` 是否为 `true`。

---

## 快捷指令 A：ClipSync 上传（文本）

1. 新建快捷指令，命名 `ClipSync 上传文本`
2. 依次添加动作：

| # | 动作 | 设置 |
|---|---|---|
| 1 | **获取剪贴板** | — |
| 2 | **URL 编码** | 输入＝上一步（`Encode` 模式）|
| 3 | **文本** | 内容：<br>`https://<server>/ios/bridge.html#cmd=upload&kind=text&ttl=86400&t=[上一步结果]`<br>（把 `[上一步结果]` 用变量替换） |
| 4 | **在网页上运行 JavaScript** | URL＝上一步「文本」；脚本见下 |
| 5 | **从输入获取字典** | 输入＝上一步结果 |
| 6 | **获取字典值** | 键 `ok` |
| 7 | **如果** `ok` 为 `true` → **显示通知**「已上传」；否则 → **显示通知**（值为字典的 `error`） |

第 4 步的 JavaScript（原样粘贴）：

```javascript
let waited = 0;
while (!window.CS && waited < 5000) {
  await new Promise(r => setTimeout(r, 50));
  waited += 50;
}
if (!window.CS) {
  completion(JSON.stringify({ ok: false, error: 'bridge 未加载' }));
} else {
  completion(await CS.runFromHash());
}
```

3. 把 `<server>` 换成你的域名，例如 `https://clipsync.example.com`

> **首次需要登录**：第一次运行时在 URL 里补一次 `&u=你的用户名&pw=你的密码`，
> 执行一次 `cmd=login`（见下方「登录指令」）。之后会话缓存在 Safari 的 localStorage，
> 常规上传不再需要带密码。

---

## 快捷指令 B：ClipSync 取回到剪贴板

| # | 动作 | 设置 |
|---|---|---|
| 1 | **文本** | `https://<server>/ios/bridge.html#cmd=fetch&n=1` |
| 2 | **在网页上运行 JavaScript** | URL＝上一步，脚本同上 |
| 3 | **从输入获取字典** | — |
| 4 | **获取字典值** | 键 `kind` |
| 5 | **如果** `kind` 是 `text` → **获取字典值** 键 `text` → **复制到剪贴板** |
| 6 | **否则** → **获取字典值** 键 `b64` → **Base64 解码** → **复制到剪贴板** |

`n=1` 表示取最新一条，`n=2` 是第二条，依此类推。
想先看列表再挑，把 `cmd=fetch` 换成 `cmd=list&limit=20`，返回 `items` 数组
（含 `id / kind / name / snippet / created_at / expires_at`），挑中后用
`cmd=fetch&id=<id>` 精确取回。

---

## 快捷指令 C：登录（只在首次 / 会话过期时跑一次）

| # | 动作 | 设置 |
|---|---|---|
| 1 | **文本** | `https://<server>/ios/bridge.html#cmd=login&u=用户名&pw=密码` |
| 2 | **在网页上运行 JavaScript** | 脚本同上 |
| 3 | **显示通知** | 上一步结果 |

成功返回 `{"ok":true,"cmd":"login","user":"...","expires_at":...}`。

- 会话默认缓存在本机；想每次都输密码，在 URL 加 `&cache=token`
  （之后每次操作都要带 `pw=`）
- 想清除缓存：`cmd=forget`

---

## 图片与文件

### 方案 1：Base64 直传（纯端到端加密，推荐）

把上传指令第 2 步换成：

1. **获取剪贴板**（若是图片）
2. **调整图像大小**（最长边建议 1600，体积更好控）
3. **Base64 编码**
4. **URL 编码**
5. 拼 URL：`...#cmd=upload&kind=image&mime=image/jpeg&name=clip.jpg&d=[结果]`

> Safari 对超长 URL 有上限。经验值：base64 后**不超过约 4 万字符**比较稳
> （大致对应 30 KB 左右的图片）。更大会出现页面加载不全。

### 方案 2：服务端中转（大图，需开启，有风险）

服务端 `config.json` 设 `"ios_relay_enabled": true` 后重启，快捷指令：

1. **获取剪贴板**
2. **获取 URL 内容**：`POST https://<server>/api/v1/ios/relay`，请求体＝文件/图片
3. **从输入获取字典** → 取 `ticket`
4. **文本**：`https://<server>/ios/bridge.html#cmd=relay&ticket=[ticket]&kind=image&mime=image/jpeg&name=clip.jpg`
5. **在网页上运行 JavaScript**（脚本同上）

⚠️ 这条路径下，**明文会在服务端内存里停留最多 90 秒**（不落盘、不写数据库），
随后被 Safari 取回并在本地加密、上传，中转票据随即销毁。
用完建议把 `ios_relay_enabled` 改回 `false`。

---

## 安全注意

- **iOS 端只能**上传、列表、取回。删除和延长有效期由**服务端**强制拒绝（403）。
- URL 的 `#` 片段不会发给服务器，但**可能留在 Safari 历史记录**里。
  因此不建议长期在 URL 里放密码：登录一次后让 bridge 缓存会话即可。
- 共用设备上用 `cmd=forget` 清除缓存，或改用 `cache=token`。
- 手机丢失：在 PC 客户端「设置 → 账号 → 已登录设备」里撤销该设备，它的会话立即失效。

## 排错

| 现象 | 处理 |
|---|---|
| 返回 `bridge 未加载` | 页面没打开成功。手动用 Safari 打开 `https://<server>/ios/bridge.html` 确认能访问 |
| `need_login` | 会话没了，跑一次登录指令 |
| `need_password` | 用了 `cache=token`，这次要带 `pw=` |
| `tls` 相关错误 | iOS 不信任你的私有 CA：用 Safari 打开 `ca.pem` 安装描述文件，再到「设置 → 通用 → 关于本机 → 证书信任设置」启用 |
| `empty_data` | 剪贴板为空或内容没有正确编进 URL，检查「URL 编码」这一步 |
| 图片传一半失败 | 太长，先调小图像尺寸，或改用中转方案 |
