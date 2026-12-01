# Thunderbird 唤醒 Grok Bot

Thunderbird 的过滤器触发后，`wake-grok.cmd` 静默启动 PowerShell，向 Grok Bot 的 webhook 发一次 POST。脚本只发这次请求，不读取邮件正文，也不扫描本机邮件存储。

HTTP 200 表示例程已受理并开始跑，不表示跑完。

## 配置放哪

示例是同目录的 `config.example.json`，里面的网址和密钥都是占位符。真实配置不要写进这个文件。

把示例复制到：

`%LOCALAPPDATA%\ElderBrain\thunderbird-webhook\config.json`

在资源管理器地址栏可以粘贴 `%LOCALAPPDATA%\ElderBrain\thunderbird-webhook`。这个目录在仓库外面，Git 不会看到它。

复制后只改这两个字段：

- `postTo`：POST 的完整地址，必须是 `http://` 或 `https://`
- `bearerToken`：密钥。留着 `REPLACE_WITH_YOUR_SECRET` 时脚本会拒绝发送
- `coalesceSeconds`：合并窗口，秒。省略时按 60。设为 `0` 则每封都 POST

日志和合并状态写在同一目录：`wake.log`、`coalesce-state.json`。

不要把填好的配置复制回仓库。`.gitignore` 另外忽略了 `tools/thunderbird-webhook/config.json`，避免误放进仓库后被提交。密钥只放在上面的本地文件里。

## FiltaQuilla 怎么接

对照的是 GitHub `RealRaven2000/FiltaQuilla` 分支 `ESR140`、版本 **6.3.2**（`manifest.json` 的 `version`，Thunderbird 140–160）。动作实现在 `content/filtaquilla.js`。

附加组件没有中文语言包。选项页里的英文名称来自 `_locales/en/messages.json`：

- **Run Program**（`fq.runFile`）才是要选的动作。先在 FiltaQuilla 选项里勾选它（偏好 `extensions.filtaquilla.runFile.enabled`）。没勾选时过滤器里不会执行。
- **Launch File**（`fq.launchFile`）只调用 `file.launch()`，不能带参数，占位符也不会替换。不要选它。

如果你的界面把其中一项译成「运行文件」，核对动作值是不是「路径，参数，参数」这种逗号分隔形式。只有 Run Program 是这种形式。

### 过滤器绑到哪个账户

邮件过滤器按账户分开保存。打开「工具 → 邮件过滤器」，在窗口顶部的账户下拉里选中**会收到这些邮件的那个账户**，再新建过滤器。别的账户不会走这一条；要覆盖多个账户，就在每个账户下各建一条。

应用时机选收取新邮件（英文界面是 Getting New Mail）。只留手动运行的话，新邮件到达时不会调用脚本。中文菜单的具体用词以 Thunderbird 语言包为准。

### 动作值

动作选 **Run Program**。整段动作值用英文逗号拆开：第一段是启动器的完整路径，后面每一段是一个参数。拆开之后才替换占位符。`_replaceParameters` 在一个参数里命中一个占位符就返回，所以每个参数只放一个占位符。

6.3.2 源码里实际会替换的是：

| 占位符 | 替换成 |
| --- | --- |
| `@SUBJECT@` | 解码后的主题 `mime2DecodedSubject` |
| `@AUTHOR@` | 解码后的发件人 `mime2DecodedAuthor` |
| `@FOLDERNAME@` | 动作执行时 `hdr.folder.prettyName`，没有则用 `localizedName` |
| `@MESSAGEID@` | 邮件 Message-ID |
| `@RECIPIENTS@` | 解码后的收件人 |
| `@CCLIST@` | 抄送 |
| `@DATE@` | 本地日期字符串 |
| `@DATEINSECONDS@` | 日期的秒数 |
| `@MESSAGEURI@` | 该邮件的 URI |
| `@PROPERTY@某个头@` | `getStringProperty` 的自定义数据库头，头名要先加进 `mailnews.customDBHeaders` |

`@UTF16@` 和 `@UTF8@` 不会传给程序。它们只选择进程接口：`@UTF16@` 用 `nsIProcess.runw`（UTF-16），`@UTF8@` 用 `nsIProcess.run`。选项页里的 “Default to UTF-16” 是默认值；动作值里写了这两个标记就会覆盖默认值。

没有 `@ACCOUNT@`、`@FROM@`、`@BODY@`。发件人用 `@AUTHOR@`。账户名不是占位符，要写成这段过滤器所属账户的显示名。脚本不接收正文。

同一过滤器里如果先移动邮件，移动是异步的，`@FOLDERNAME@` 可能仍是移动前的文件夹。源码只读动作执行时信头上的文件夹。

中文主题和发件人请显式加上 `@UTF16@`，让 Thunderbird 用宽字符把参数交给 `.cmd`。脚本再把 JSON 正文编码成 UTF-8 字节发送。

在本机仓库里，启动器完整路径是：

`E:\ElderBrain\tools\thunderbird-webhook\wake-grok.cmd`

Run Program 的动作值写成一行（账户显示名按这个账户改掉；名字本身不要含逗号，逗号是分隔符）：

```
E:\ElderBrain\tools\thunderbird-webhook\wake-grok.cmd,@UTF16@,--account,这里写成该账户的显示名,--folder,@FOLDERNAME@,--from,@AUTHOR@,--subject,@SUBJECT@
```

不需要账户字段时可以去掉 `--account` 和它后面的名字。替换发生在按逗号拆分之后，所以主题或发件人里的逗号仍是一个参数，不会把动作值拆坏。

启动器里的实际命令是：

```
powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File wake-grok.ps1
```

`-WindowStyle Hidden` 用来避免再弹出一个 PowerShell 窗口。`.cmd` 由 Thunderbird 拉起时，命令行窗口仍可能闪一下。仓库换位置后，只改动作值的第一段路径。

`@AUTHOR@` 传给 `--from`，`@SUBJECT@` 传给 `--subject`，`@FOLDERNAME@` 传给 `--folder`。能解析到的字段放进 JSON；一个都没有时，正文仍是 `{"source":"thunderbird"}`。

## 合并窗口

默认 60 秒，从一次允许发送的调用算起。窗口内随后到达的邮件不再 POST，只在 `wake.log` 记 `coalesced skip`。窗口结束后的下一封会再 POST。这样第一封会马上唤醒，连发不会重复唤醒。已经发出的那一次 POST 只带窗口里第一封的字段。

`--force` 忽略窗口，只给下面的手动测试用，不要写进过滤器。

## 失败时

状态码不是 200，或连接失败时，日志记下状态码和响应摘要（连接失败时状态码记 0），然后最多再试 1 次。摘要会去掉密钥、`Authorization` / `Bearer`，以及网址里的查询串。日志不写完整的 Authorization 头。这次失败仍会占住合并窗口，避免服务不可用时每一封都连续打两次。要马上再试，手动运行时加上 `--force`。

## 手动测试

先把本地 `config.json` 填好。在已经打开的命令提示符里执行：

```
E:\ElderBrain\tools\thunderbird-webhook\wake-grok.cmd --force --from "测试" --subject "中文主题"
```

成功时这一行是 `webhook accepted 200`。脚本不会打印密钥。60 秒内去掉 `--force` 再执行一次，应看到 `coalesced skip`。

如果失败，看 `%LOCALAPPDATA%\ElderBrain\thunderbird-webhook\wake.log` 里的状态码和摘要，不要把该文件贴到含密钥的笔记里；正常情况下里面也没有密钥。
