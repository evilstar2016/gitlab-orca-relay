# GitLab → Orca Bot 分发服务

[English](README.md)

内网 GitLab（`http://gitlab.example.com`）事件 → 本机分发服务 → 按 **@提及** 唤醒对应 orca bot。
全程内网 + 本机执行，**不经过 Orca Cloud**。

![整体链路：GitLab 事件源 → 本机 relay.py → orca 本地 CLI → bot 开新会话](docs/images/fig1-chain.png)

*图 1｜issue 里的一行 @ 到 bot 开工，四跳全部落在内网 + 本机*

## 分发规则

| GitLab 事件 | 触发条件 | 行为 |
|---|---|---|
| 新建 / 重开 issue | 正文 `@bot名` | 唤醒 `@bot名`（可多个，各唤醒一次） |
| 新建/重开 issue | 正文无提及，且配置了 `default_bot` | 唤醒 `default_bot` |
| issue 下新评论 | 评论正文 `@bot名` | 唤醒 `@bot名` |
| 新建 / 重开 MR | 描述 `@bot名` | 唤醒 `@bot名` |
| 新建/重开 MR | 描述无提及（默认 `default_mr_bot: pr-master`） | 唤醒 `pr-master` |
| MR 下新评论 | 评论正文 `@bot名` | 唤醒 `@bot名` |
| 其他事件（push/MR update/MR merge…） | — | 忽略 |

只有 `config.json` 花名册（`bots`）里的 bot 名才会被唤醒；`@不在册的名字` 只记日志，不派发。

```
GitLab(内网) ──POST /gitlab──> relay.py(本机 :8787)
                                        ├─ 校验 X-Gitlab-Token
                                        ├─ issue(新/重开) 或 issue 评论(note)
                                        ├─ 从正文/评论解析 @bot名 ∩ 花名册
                                        ├─ payload 落盘 payloads/
                                        └─ orca orchestration send --to bot:<name> --type handoff
```

![relay.py 架构：四个动作与派发链路](docs/images/fig2-architecture.png)

*图 2｜relay.py 在 :8787 上做的四件事，以及它如何经本地 CLI 唤醒 bot（全程不碰 Orca Cloud）*

## 文件

| 文件 | 作用 |
|---|---|
| `relay.py` | 分发服务（Python 标准库，零依赖） |
| `config.json` | 端口、secret、bot 花名册、过滤规则 |
| `start-relay.bat` | Windows 双击启动 |
| `test-send.py` | 发假 GitLab webhook 验证全链路 |
| `payloads/` | 每次事件落盘的完整 payload（bot 可自行读取） |
| `results/` | bot 的回信归档（relay 自动消费其终端信箱并落盘，终端关闭也不丢） |

## 使用步骤

1. **改配置**：`config.json` 里把 `gitlab_secret` 换成长随机串，在 `bots` 里列出所有可被 @ 的 bot 名。
2. **relay 身份（`from_handle`，自动获取，无需手填）**：`orca orchestration send` 要求调用者有 Orca 身份。relay 启动后第一次派发时会自动解决：
   - 优先复用一个标题为 `terminal_title`（默认 `gitlab-orca-relay`）的 orca 终端；没有就**自动创建**一个（会在 orca 里出现这个标签页，别关它，它就是 relay 的"发件信箱"）；
   - 句柄失效（orca 重启 / 终端被关，日志报 `terminal_handle_stale`）时，派发会自动按标题重找或重建，无需人工干预；
   - 想固定用某个终端时才手动填 `from_handle`（`term_xxx`，取法：在 orca 终端里 `echo %ORCA_TERMINAL_HANDLE%`）。

![发件身份的自动获取与失效自愈流程](docs/images/fig3-handle.png)

*图 3｜`acquire_from_handle()` 的求解顺序：手填 → 复用 → 创建；句柄失效后自动重取并重试一次，无需人工干预*
3. **确认 orca CLI 可用**：终端里跑 `where orca`。找不到就把 orca 安装目录加进 PATH，relay 启动时打印 `orca=NOT FOUND`。
4. **启动**：双击 `start-relay.bat`（或 `python relay.py`）。看到 `relay starting ... bots=[...]` 即就绪。**注意先关掉旧实例**（本服务端口重复绑定不报错，旧进程会抢答）。
5. **放行防火墙**（管理员执行一次）：
   ```
   netsh advfirewall firewall add rule name="gitlab-orca-relay" dir=in action=allow protocol=TCP localport=8787
   ```
6. **GitLab 配置**：`group/project` → Settings → Webhooks：
   - URL: `http://<这台机器的内网IP>:8787/gitlab`
   - Secret token: 与 `config.json` 的 `gitlab_secret` 一致
   - Trigger: 勾 **Issues events**、**Merge request events** 和 **Comments events**（MR 派发靠前者，MR/issue 下的评论 @提及靠后者）

![GitLab Webhook 配置：URL、Secret token、事件勾选](docs/images/04-gitlab-webhook.jpg)

*GitLab → Settings → Webhooks：URL 指向 relay 机器的内网 IP，Secret token 与 `config.json` 一字不差。*
7. **本机先自测**（不依赖 GitLab；会真的唤醒被 @ 的 bot）：
   ```
   python test-send.py                    # @issue-master 的新 issue
   python test-send.py --comment          # @issue-master 的新评论
   python test-send.py --bot kb-worker    # @另一个花名册 bot
   python test-send.py --mr               # 新 MR（无提及则兜底给 pr-master）
   python test-send.py --mr --bot pr-master --iid 55   # 描述 @pr-master 的 MR
   python test-send.py --mr --comment     # MR 下的新评论
   python test-send.py --no-mention       # 无提及：应只记日志、不唤醒
   ```
8. **GitLab 侧验证**：建一个 issue 正文写 `@issue-master 请处理 xxx`，或在其下评论 `@kb-worker 看下这个`，看 `relay.log` 和对应 bot 的聊天。

![relay.log：GitLab 发来的 POST /gitlab 均返回 200，随后是派发行（note on issue #97 -> bot:issue-master: sent）](docs/images/06-relay-log-issue.png)

*`relay.log` 里：每个 webhook POST 记录一条 200，接着每个目标 bot 各一条派发行——`sent` 表示 orca CLI 已接受唤醒。*

![relay.log：MR 评论派发给 pr-master（note on MR #90 -> bot:pr-master: sent）](docs/images/06-relay-log-mr.png)

*MR 同理：MR 下的评论 @pr-master 后同样落地派发。*

![orca 里被唤醒的会话：标题由 subject 生成，正在处理](docs/images/07-bot-session.png)

*跑通的样子：@ 提及落成 bot 上的新会话，状态"已工作、正在运行命令"。*

![orca 里的 gitlab-orca-relay 终端标签页](docs/images/08-relay-terminal.png)

*relay 的"发件信箱"：首次派发后 orca 标签栏里会出现 `gitlab-orca-relay` 终端——别关它。*

## Agent 一键安装（skill）

仓库自带一份面向 agent 的 skill（`skills/gitlab-orca-relay-setup/SKILL.md`），配合零依赖的 `setup.py`：

```
python setup.py check              # 环境体检；有 FAIL 时退出码为 1
python setup.py install [--autostart]  # 初始化 config + 自动生成 secret + 防火墙规则
python setup.py start              # 新开控制台启动 relay
python setup.py test               # 安全冒烟测试（不会唤醒 bot）
```

## config.json 字段

| 字段 | 默认 | 说明 |
|---|---|---|
| `host` / `port` | `0.0.0.0` / `8787` | 监听地址；`0.0.0.0` 允许内网访问 |
| `gitlab_secret` | 必改 | 与 GitLab Webhook 的 Secret token 一致，不匹配返回 401 |
| `from_handle` | 空=自动 | relay 的 Orca 终端句柄（`term_xxx`）；留空则自动按 `terminal_title` 复用/创建终端 |
| `terminal_title` | `gitlab-orca-relay` | 自动模式下 relay 专属终端的标题（该终端在 orca 里可见） |
| `bots` | 见文件 | 花名册：`{"bot-a": {}, "bot-b": {"send_type":"question"}}` 或 `["bot-a","bot-b"]`；每 bot 可覆盖 `send_type` / `chat` |
| `default_bot` | null | issue 无 @提及时的兜底 bot；null = 无提及不派发 |
| `default_mr_bot` | `pr-master` | MR 无 @提及时的兜底 bot；null = 无提及不派发 |
| `mr_actions` | `["open","reopen"]` | 触发分发的 MR 动作；GitLab 会在 MR 分支每次 push 时发 `update` 事件，别加 |
| `send_type` | `handoff` | 默认唤醒消息类型（handoff=派活 / question=提问） |
| `chat` | `new` | `new` = 每个事件在 bot 上开**独立新会话**（并行处理，标题取自 subject）；`null` = 都进 Home Chat（同一会话串行）；也可固定某个 chat id（来自 `orca bot chats`）。每 bot 可单独覆盖 |
| `ignore_usernames` | `[]` | 忽略这些 GitLab 用户名的评论（可加 bot 自己的 GitLab 账号防循环） |
| `actions` | `["open","reopen"]` | 触发分发的 issue 动作（加 `update` 会很吵） |
| `dedup_seconds` | 120 | 事件去重窗口 |
| `payload_dir` | `payloads` | 事件 payload 落盘目录（bot 可自行读取） |
| `results_dir` | `results` | bot 回信落盘目录（信箱自动消费） |
| `drain_interval_seconds` | `30` | 信箱消费 / 重试线程轮询间隔 |
| `dispatch_retries` | `60` | 单次派发失败的最大重试次数（每个 drain 周期重试一次，默认约 30 分钟）；重试队列为内存态，relay 重启后清空。重试是**幂等**的：失败时从 CLI 错误输出捕获 orca 的 mutation request ID，重试时通过 `--retry-request` 复用同一操作身份，同一事件至多送达一次 |
| `reply_contract` | 内置 | 派发正文里附带的"结果投递约定"文本，可覆盖 |
| `bot_name` | （旧版） | 兼容旧配置：`bots` 未配置时作为唯一花名册成员 |

## 开机自启（可选）

Windows 任选其一：

- **计划任务**（管理员）：`schtasks /Create /TN GitLabOrcaRelay /SC ONLOGON /TR "E:\GitHub\gitlab-orca-relay\start-relay.bat"`
- **注册表 Run 键**（无需管理员，当前用户）：在 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下新建字符串值 `GitLabOrcaRelay = E:\GitHub\gitlab-orca-relay\start-relay.bat`

macOS/Linux 用 launchd / systemd user unit / `~/.config/autostart` 包一层即可，服务本体是 `python relay.py`。

## 已知取舍

- orca 没在运行（比如 relay 随登录自启但 orca 还没起来）时，派发失败的事件会**进入重试队列**，每个 drain 周期补投一次，直到成功或 `dispatch_retries` 用尽（默认约 30 分钟）——日志表现为 `queued for retry` / `retry ok`。若 relay 自身在补投前重启，内存队列会清空；失败投递仍可在 GitLab Webhooks 页面手动重发。orca 更新期间 CLI 路径可能瞬间消失（`WinError 2`），relay 会自动重新解析路径。
- bot 回信通道：每条派发正文末尾都带"结果投递约定"，要求 bot 把最终结果留在其会话内、并把精炼结论贴回原 GitLab issue/MR 评论。即便 bot 仍违规用 `orchestration reply` 回终端信箱，relay 的信箱消费线程（每 30s）也会把回信归档到 `results/`，三重保障不丢结果。

![派发消息末尾附带的「结果投递约定（必须遵守）」](docs/images/10-reply-contract.png)

*结果投递约定的实物：派发给 bot 的消息末尾三段指令——结果作为会话最终回复、需要拍板时列出选项、用户确认后再贴回 GitLab 且不 @ 任何 bot。*
- `--subject` 长度有限（标题截 60 字符、评论截 80 字符），完整事件正文通过 `--body-file` 作为邮件正文传给 bot，payload 另落盘 `payloads/` 备查。
- secret 注意别外泄；泄露后改 `config.json` 并同步 GitLab。
- 循环风险：如果 bot 将来通过 GitLab 应用回帖，把它发评论用的 GitLab 用户名加进 `ignore_usernames`。
