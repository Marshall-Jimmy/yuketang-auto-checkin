# 雨课堂自动签到 · yuketang-auto-checkin

> 一个常驻小工具：轮询雨课堂（`www.yuketang.cn`）**正在上的课**，发现新课堂后自动用 `source=91` **免扫码签到进班**，并把结果记到本地、可选推一条通知。

<p align="center">
  <img alt="python" src="https://img.shields.io/badge/python-3.9%2B-3776AB?logo=python&logoColor=white">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="deps" src="https://img.shields.io/badge/dependencies-requests%20only-lightgrey">
  <img alt="tests" src="https://img.shields.io/badge/tests-38%20passed-brightgreen">
</p>

---

## 它做什么

- **自动发现课堂**：每 `poll_interval` 秒拉一次「正在上的课」，拿到 `lessonId` / `courseName` / `classroomId`
- **免扫码签到**：对新课堂 POST `/api/v3/lesson/checkin`，`{"source": 91, "lessonId": …, "joinIfNotIn": true}`，不带 ticket，只带登录 Cookie（web 会话即可）
- **自动去重**：同一节课只签一次，状态落在 `state.json`，重启不丢
- **失败退避重试**：签到失败按 `max(poll_interval, 5) × 2ⁿ` 退避（上限 120s），课后自动清掉重试状态
- **登录态失效即停**：轮询 / 签到遇到 401 或业务错误码时明确报错并退出（可选通知），不会拿死 Cookie 刷接口
- **多账号 / 课程过滤**：一个 `config.json` 管多个账号；`include_courses` / `exclude_courses` 按课程名或 classroomId 过滤
- **可选通知**：配一个 URL 就能推签到成功 / 失败 / 登录态失效（任何接受纯文本 POST 的地址，如 ntfy）
- **只做签到**：不答题、不交作业、不碰考试、不刷视频，只处理「正在上的课」这一条链路

## 工作原理

```mermaid
sequenceDiagram
    participant W as ykt-checkin
    participant Y as www.yuketang.cn

    loop 每 poll_interval 秒
        W->>Y: GET /api/v3/classroom/on-lesson-upcoming-exam<br/>Cookie: sessionid=…
        Y-->>W: data.onLessonClassrooms[{lessonId, courseName, classroomId}]
    end

    Note over W: 出现新 lessonId 且未被过滤
    W->>W: 等 checkin_delay 秒（避开开课瞬间）
    W->>Y: POST /api/v3/lesson/checkin<br/>{"source":91,"lessonId":"…","joinIfNotIn":true}
    Y-->>W: code=0, data.lessonToken, 响应头 Set-Auth
    W->>Y: GET /api/v3/lesson/basic-info（补全课程名 / 教师名，失败忽略）
    W->>W: 写 state.json → 记成功 → 通知
```

请求头就是普通网页会话：`Cookie: sessionid=<你的 sessionid>`、`Referer: https://www.yuketang.cn/`、`xt-agent: web`、常规浏览器 UA。**不需要 App 登录态，也不需要扫码得到的 ticket。**

### 为什么 `source=91` 能免扫码

雨课堂 v3 的签到接口按 `source` 分流。`91` 不在官方枚举里（常见：`21` 二维码、`23` APP 课堂按钮、`5` 微信/小程序、`14` PC/Web、`22` 暗号、`1` 微信扫码），是社区从 `AneryCoft/course_helper` v1.2.8（2026-12-17）发现的值：它把 `checkIn()` 里的 `source: 21` 改成 `source: 91`，进入课堂时直接提交 `{source: 91, lessonId, joinIfNotIn: true}`，动态二维码课堂的 `50070` 拦截就绕过了。

实测口径（自用环境，2026-12）：

| 时间 | 场景 | 结果 |
|---|---|---|
| 测试班 | 学生身份账号 | 教师端 `lesson/checkin-list` 记录 `source: 91, isLate: false`；`uncheckin-list` 为 0；出勤 100%（按正常已签计入库） |
| 真实课堂 | 多账号 | 全部 `signin success, source=91`，手机端直接进班 |

> ⚠️ `91` 是服务端分流逻辑的漏洞，**官方随时可能热修**。封了之后动态码课堂会回到 `50070 该课堂已开启动态二维码签到，请扫码签到进班`，此时只能用 `21 + 真码 ticket`（扫码链需要 App 会话，本项目不包含，也不伪造二维码）。详见 [FAQ](#faq)。

## 安装

要求 Python 3.9+，唯一运行依赖是 `requests`。

```bash
git clone https://github.com/Marshall-Jimmy/yuketang-auto-checkin.git
cd yuketang-auto-checkin
pip install -e .
# 或者不安装，直接用：python -m ykt_checkin …
```

## 获取 sessionid

1. 电脑浏览器打开 <https://www.yuketang.cn> 并用微信扫码登录（网页版）
2. 按 `F12` 打开开发者工具 → **Application / 存储 → Cookies → `https://www.yuketang.cn`**
3. 找到名为 **`sessionid`** 的 Cookie，复制它的值（32 位字符串）
4. 填进 `config.json` 的 `sessionid`，或者更推荐用环境变量（见下）

> ⚠️ **`sessionid` 等于网页版完整登录态**，拿到它的人可以以你的身份操作雨课堂（看课、签到、发言等）。**强烈建议用环境变量，不要把真实值写进 `config.json`**：
>
> ```json
> "sessionid": "env:YKT_SESSIONID"
> ```
> ```bash
> export YKT_SESSIONID=你的sessionid   # 只留在当前 shell / 私密 env 文件里
> ```
>
> `.gitignore` 已忽略 `config.json` / `state.json` / `*.env`；提交前用 `git status` 确认没有把凭证带进去。一旦怀疑泄露，在雨课堂网页端退出登录 / 重新扫码登录即可使旧 `sessionid` 失效。

## 凭证与隐私

发布到公开仓库或分享代码 / 截图 / 日志前，逐项确认：

| 敏感项 | 风险 | 做法 |
|---|---|---|
| `sessionid` | 等于完整网页登录态 | 只用 `env:` 读环境变量；不写进 `config.json`、不进 git、不发群、不贴日志 |
| `config.json` / `state.json` / `*.env` | 含凭证、课程名、教师名、学号等 | 已 `.gitignore`；外发前删除或清空 |
| `notify.url` | 会把课程名 / 签到结果 POST 到外部地址 | 留空关闭，或自建私有服务 + 高熵随机 topic；**别用公共 ntfy 的弱 topic**（等于公开广播） |
| `whoami` / `lessons` / 日志输出 | 含真实姓名、uid、学号、课程 ID | 公开示例一律用虚构数据；真实运行日志别直接贴到公开 issue |

本仓库所有示例中的姓名、学号、uid、课程名、lessonId、classroomId 均为**虚构值**。若你 fork 后要公开自己的版本，请同样替换掉任何真实个人信息。

## 快速开始

```bash
cp examples/config.example.json config.json
# 编辑 config.json：至少把 sessionid 换成真实值（或 env:YKT_SESSIONID）

ykt-checkin -c config.json whoami     # 验证 sessionid 是否有效
ykt-checkin -c config.json lessons    # 看现在有没有正在上的课
ykt-checkin -c config.json run        # 常驻监听，Ctrl+C 退出
ykt-checkin -c config.json run --once # 只轮询一轮（适合 cron / 计划任务）
```

`whoami` 输出示例（以下全为虚构示例数据）：

```
[main] 张三（uid=10000001） 学校=示例大学 学号=20240000001 domain=www.yuketang.cn
```

`lessons` 输出示例：

```
[main] 正在上的课（1 节）：
  lessonId=1000000000000000001  示例课程  2026秋-000000-001  classroomId=10000001
```

`run` 日志示例：

```
2026-01-01 08:00:00 INFO    ykt_checkin.monitor: [main] 发现正在上的课：示例课程（lessonId=1000…），10 秒后自动签到
2026-01-01 08:00:10 INFO    ykt_checkin.monitor: [main] 签到成功：示例课程（lessonId=1000…）source=91 message=OK
```

## 配置说明

`config.json`（完整示例见 [`examples/config.example.json`](examples/config.example.json)）：

```json
{
  "state_file": "state.json",
  "log_level": "INFO",
  "notify": { "url": "" },
  "accounts": [
    {
      "name": "main",
      "sessionid": "env:YKT_SESSIONID",
      "domain": "www.yuketang.cn",
      "source": 91,
      "join_if_not_in": true,
      "checkin_delay": 10,
      "poll_interval": 20,
      "include_courses": [],
      "exclude_courses": []
    }
  ]
}
```

| 字段 | 默认 | 说明 |
|---|---|---|
| `accounts[].name` | `account1`… | 账号标识，出现在日志、状态文件、`--account` 里；不可重复 |
| `accounts[].sessionid` | 必填 | 网页版 Cookie `sessionid`；支持 `env:变量名` |
| `accounts[].domain` | `www.yuketang.cn` | 学校独立域名时改这里（只写主机名） |
| `accounts[].source` | `91` | 签到 source；`91` = 免扫码进课堂。可选值见 `ykt-checkin sources` |
| `accounts[].join_if_not_in` | `true` | 带上 `joinIfNotIn`；`source=91` 时始终为 `true` |
| `accounts[].checkin_delay` | `10` | 发现课堂后延迟几秒再签，避开开课瞬间（0 = 立即） |
| `accounts[].poll_interval` | `20` | 轮询间隔（秒），最小 1 |
| `accounts[].include_courses` | `[]` | 只签这些课（课程名子串或 classroomId），空 = 全部 |
| `accounts[].exclude_courses` | `[]` | 不签这些课，优先级高于 include |
| `state_file` | `state.json` | 去重状态文件，相对路径基于配置文件所在目录 |
| `log_level` | `INFO` | `DEBUG/INFO/WARNING/ERROR/CRITICAL`，`-v` 可临时开 DEBUG |
| `notify.url` | `""` | 可选：签到结果以 `[标题] 正文` 的 UTF-8 纯文本 POST 到这里 |
| `user_agent` | 桌面 Firefox UA | 自定义请求 UA（一般不用动） |

### 通知（谨慎使用）

`notify.url` 会把**课程名、签到结果、登录态失效**等以纯文本 POST 到任意外部地址。推荐自建/私有服务，并给 topic 用**足够长、不可猜测的随机串**（例如 32+ 位随机字符），不要用公共 ntfy 上的弱 topic 名——否则等于把课程与签到信息广播给任何订阅该 topic 的人。

```json
"notify": { "url": "https://ntfy.example.com/your-very-long-random-token-here" }
```

签到成功、签到失败、登录态失效各推一条；发送失败只记日志，不影响签到。**对隐私敏感就不要配 `notify.url`（留空即可，默认关闭）。**

### 状态文件

`state.json` 记录每个账号每节课的处理结果，成功过的不再重复签；默认保留 14 天并自动清理：

```json
{
  "accounts": {
    "main": {
      "lessons": {
        "1000000000000000001": {
          "status": "success",
          "source": 91,
          "message": "OK",
          "course": "示例课程",
          "lesson_name": "示例课程",
          "classroom_id": "10000001",
          "teacher_name": "示例教师",
          "checked_at": 1767225600.0,
          "checked_at_iso": "2026-01-01T08:00:00+08:00"
        }
      }
    }
  }
}
```

## 命令行参考

```
ykt-checkin [-h] [-c CONFIG] [--account NAME] [-v] <command> …

命令：
  run      启动自动签到监听（常驻；--once 只跑一轮）
  lessons  列出当前正在上的课
  checkin  立即对指定 lessonId 签到（--source 覆盖 source，--ticket 用于 21+真码）
  whoami   验证 sessionid 并打印账号信息
  sources  列出已知的签到 source 取值
```

```bash
# 多账号里只跑其中一个
ykt-checkin -c config.json --account main run

# 手动补签（正常不需要，监听会自动签）
ykt-checkin -c config.json checkin 1000000000000000001
```

退出码：`0` 正常，`1` 业务失败（session 失效 / 签到失败），`2` 配置错误。

## 后台运行

**systemd**（Linux 服务器，模板见 [`scripts/ykt-checkin.service`](scripts/ykt-checkin.service)）：

```ini
[Unit]
Description=Yuketang auto check-in (Rain Classroom, source=91)
After=network-online.target

[Service]
WorkingDirectory=/opt/yuketang-auto-checkin
ExecStart=/usr/bin/python3 -m ykt_checkin -c /opt/yuketang-auto-checkin/config.json run
Restart=on-failure
RestartSec=10
EnvironmentFile=/etc/ykt-checkin.env   # 里面写 YKT_SESSIONID=…

[Install]
WantedBy=multi-user.target
```

```bash
sudo cp scripts/ykt-checkin.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now ykt-checkin
journalctl -u ykt-checkin -f
```

**cron / 计划任务**（不想常驻时，每分钟看一眼）：

```cron
* * * * * cd /opt/yuketang-auto-checkin && /usr/bin/python3 -m ykt_checkin -c config.json run --once >> ykt.log 2>&1
```

**Windows**：在「任务计划程序」建一个每 1 分钟运行的任务，程序填 `python`，参数填 `-m ykt_checkin -c C:\path\config.json run --once`。

## FAQ

**Q：为什么要延迟 10 秒才签到？**
开课瞬间签到接口偶发还没准备好，且老师可能刚点开课堂；`checkin_delay` 只是等一下再签，不改变结果。想立刻签就设 0。

**Q：报 `50070 该课堂已开启动态二维码签到，请扫码签到进班`？**
说明 `source=91` 被服务端拦了（大概率被热修），或者你用的是别的 source 又没带 ticket。前者只能换回 `21 + ticket`（需要 App 会话走扫码→verify 链）；本项目不伪造二维码，也不提供扫码链。

**Q：报 `50016 CLASSROOM_NOT_FOUND`？**
`lessonId` 不对或课已结束。用 `ykt-checkin lessons` 看当前有效的 lessonId。

**Q：`whoami` 提示登录态失效？**
`sessionid` 过期了（换设备/退出登录/时间久了都会）。重新按「获取 sessionid」抓一次，更新配置或环境变量后重启。

**Q：签到成功但手机进不去课堂？**
进班判定看「此刻是否已签到」，签到完成后即可进；若手机是教师开的**位置签到**或**动态码强校验**，会另走 `50070` / 位置签到流程——位置签到不在本项目范围（需要每节课的 `Set-Auth` Bearer 另调 `location-checkin/*` 接口）。

**Q：会不会被判定为异常签到？**
以 12-22 教师端实测，`source=91` 记录为普通已签到（不迟到、不进未签到名单、出勤 100%），`source` 字段记 91。但它是漏洞值，**不保证长期有效或不被风控**，自己权衡。

**Q：`source` 还能填什么？**
`ykt-checkin sources` 会打印完整表。除 91 外都需要对应凭证（扫码 ticket、暗号等），本项目只自动走 91。

## 开发与测试

```bash
pip install -e ".[dev]"
python -m unittest discover -s tests -v   # 38 个用例，全部用 fake transport，不访问真实接口
# 或 pytest
```

项目结构：

```
ykt_checkin/
  client.py    # 协议层：on_lessons / checkin / whoami / basic-info + source 校验
  monitor.py   # AccountWorker：轮询 → 延迟 → 签到 → 退避重试 → 记录
  state.py     # 原子写入的 JSON 去重状态（保留 14 天）
  config.py    # config.json 解析与校验（支持 env: 读 sessionid）
  notify.py    # 可选的纯文本 webhook
  cli.py       # 子命令：run / lessons / checkin / whoami / sources
tests/         # 协议载荷、配置校验、监听/退避/登录态失效
examples/      # config.example.json
scripts/       # systemd unit 模板
```

## 免责声明

本项目仅供**个人学习、协议研究与自用自动化**，请只操作自己的账号，并遵守所在学校与雨课堂的使用规定。`source=91` 属非官方参数、依赖服务端逻辑漏洞，随时可能失效或带来账号风险；因使用本工具造成的任何后果由使用者自负。作者与贡献者不对出勤认定、成绩或账号状态作任何保证。

## 致谢

- [`AneryCoft/course_helper`](https://github.com/AneryCoft/course_helper) v1.2.8：公开了 `source=91` 这一绕过方式
- [`serein918/yuketang-android-helper`](https://github.com/serein918/yuketang-android-helper)、[`infstellar/RainClassroomAssistant`](https://github.com/infstellar/RainClassroomAssistant) 等社区项目：早期协议探索
- 本项目从作者自用的 ServerHub 雨课堂模块中抽离，去掉了答题、课件、考试等全部无关逻辑

## License

[MIT](LICENSE) © 2026 jimmma
