# feishu-batch-ai-call

给一份名单和岗位信息，预览确认后由 AI 外呼平台逐个拨打，通话结果（是否接通、时长、摘要、意向等结构化标签）实时写进一张飞书多维表格。

纯 Python 标准库实现，没有第三方依赖。外呼平台做成了适配器，自带 `mock`（不拨真实电话）和 `aliyun`（阿里云 AI 外呼）两个。

## 流程

```
名单 CSV + job.json
      │
      ▼
 解析与校验 ──► 号码格式不对 / 没姓名 / 同批重复 / 近期拨过 → 标记「不外呼」并写明原因
      │        超过单批上限（默认 200 人）→ 直接拒绝，提示分批
      ▼
   预览（打码号码、人数、预计耗时、拨打时段）
      │
      ▼
  显式确认（输入「确认」/ --yes / HTTP 一次性确认码）
      │
      ▼
 按批次新建飞书多维表格，名单每人一行
      │
      ▼
 逐个拨打 ◄─────────────────────────────┐
  · 每通拨打前检查允许时段，不在时段就中断  │
  · 拨出 → 轮询结果 → 更新表格那一行       │
  · 可重试错误重试（有上限）               │
  · 线路忙等待；连续失败或系统性错误整批中断 │
      │                                  │
      ├── 中断 / 暂停 ── resume 断点续打 ──┘（已拨出的人不会重拨）
      ▼
 结束后私信发起人（进度 + 表格链接）
```

## 快速开始（mock 模式，一条命令）

需要 Python 3.9+，不用安装任何依赖、不用任何账号：

```bash
git clone <本仓库地址> && cd feishu-batch-ai-call
python -m batchcall run examples/names.example.csv --job examples/job.example.json --yes
```

会看到预览、逐个“拨打”的过程和最后的统计。mock 模式不打电话，结果按号码生成、每次一样；「写飞书表格」这一步用 `dry-run` 代替，把本该写进表格的行写到 `.batchcall/<批次号>.rows.csv`（手机号已打码）。

去掉 `--yes` 会停在预览，等你输入「确认」才开始。其他命令：

```bash
python -m batchcall preview 名单.csv --job job.json   # 只看预览
python -m batchcall status  <批次号>                   # 查看进度
python -m batchcall pause   <批次号>                   # 当前通话结束后暂停（另开一个终端执行）
python -m batchcall resume  <批次号>                   # 从断点继续（同样需要确认）
python -m batchcall list                              # 本地所有批次
python -m unittest discover -s tests -v               # 跑离线测试
```

## 配置

### 名单 CSV

UTF-8（可带 BOM），表头至少有「姓名」「手机号」两列（也认 `name` / `phone`），可选「备注」。手机号里的空格、短横线、`+86` 会被去掉。默认只接受中国大陆手机号，其他地区在 job.json 里用 `phone_regex` 覆盖。

### job.json

见 [examples/job.example.json](examples/job.example.json)：

| 字段 | 默认 | 说明 |
|---|---|---|
| `variables` | — | 话术变量，原样传给外呼平台。`Job`、`Base` 必填；还有 `Company`、`JobDescription`、`Salary`、`FeedbackTime`、`Channel`。照实填写，不要编 |
| `timezone` | `Asia/Shanghai` | 判断拨打时段用的 IANA 时区，与服务器时区无关 |
| `call_hours` | `09:00`–`20:00`，每天 | 允许拨打时段，左闭右开；`weekdays` 为 0（周一）到 6 |
| `max_people` | 200 | 单批上限，超过直接拒绝 |
| `max_retries` | 2 | 可重试错误每人最多再试几次 |
| `fail_streak` | 5 | 连续多少人拨不出去就整批中断 |
| `busy_limit` | 3 | 线路忙连续几次后中断 |
| `dedup_hours` | 24 | 跨批次去重：多少小时内拨过的号码不再拨，0 表示关闭 |
| `result_wait_sec` / `summary_wait_sec` | 900 / 120 | 拨出后等结果、挂断后等摘要的最长时间 |
| `tick_sec` / `retry_wait_sec` | 15 / 30 | 轮询间隔、重试等待 |

### 话术与结构化标签

话术在外呼平台上配置。[batchcall/templates/recruit_followup.md](batchcall/templates/recruit_followup.md) 是一份通用的招聘回访示例，包括开场、主体、结束语，以及建议配置的结构化标签（求职意向、意向等级、最快到岗等）。平台返回的标签按「标签名」自动写进表格的同名列，不用改代码。

### 环境变量

复制 `.env.example` 为 `.env` 后填写（`.env` 已被 git 忽略）。所有账号、密钥、任务 ID 都只从环境变量读取。

## 接入真实外呼平台和飞书

### 飞书多维表格

1. 在飞书开放平台创建企业自建应用，开通多维表格、云文档权限和发消息权限（以开放平台控制台显示的权限名为准），并发布版本。
2. `.env` 里填 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`。
3. 运行时加 `--sink feishu --owner <发起人 open_id 或邮箱>`（邮箱需同时设 `--owner-type email`）。

每个批次新建一张名为「批量外呼_岗位_年月日-时分」的多维表格，由应用创建，发起人被加为可管理协作者，链接分享设为关闭。没有指定发起人时按 `FEISHU_FALLBACK_SHARE` 处理（默认 `closed`）。设了 `FEISHU_BITABLE_APP_TOKEN` 时，改为在这张已有的多维表格里每批新建一张数据表。用到的接口都在 [batchcall/feishu.py](batchcall/feishu.py) 开头列出。

写表格失败不会影响拨打，下一轮会自动重试，错误记在批次状态的 `sink.last_error` 里。

### 阿里云 AI 外呼（adapter=aliyun）

1. 在平台上配置好外呼任务（话术、外显号码、结构化标签）。
2. `.env` 里填 AccessKey、接入点、API 版本、任务 ID，以及发起单个外呼的 API 名称和参数名（`ALIYUN_AICALL_DIAL_*`），以官方 API 文档为准。
3. 运行时加 `--adapter aliyun`。

查询结果使用 `ReadOutboundTaskCallList`，读取 `CallId`、`CallEndTime`、`DisplayStatus`、`DurationText`、`HangupDirection`、`CallSummary`、`StructuredLabelTags`。

### 接入其他外呼平台

继承 `batchcall.adapters.base.CallAdapter`，实现两个方法：

- `dial(name, phone, variables)`：返回 `DialResult`。拨出成功时带 `call_id`；失败时按情况标记 `retryable`、`busy` 或 `systemic`。
- `fetch(call_ids)`：返回 `{call_id: CallRecord}`，包括是否结束、是否接通、时长、摘要和标签。

然后在 `adapters/base.py` 的 `get_adapter` 里注册。

### HTTP 接口（可选）

```bash
export BATCHCALL_API_TOKEN=<至少16位随机串>
python -m batchcall serve --host 127.0.0.1 --port 8787
```

`POST /api/batches/preview` 返回预览和一次性确认码，`POST /api/batches/<id>/confirm` 开始拨打。另有 `GET /api/batches/<id>`、`POST .../pause`、`POST .../resume`（需要 `{"confirm": true}`）。所有请求都要带 `Authorization: Bearer <token>`。同一时间只跑一个批次。详见 [batchcall/server.py](batchcall/server.py)。

## 合规提醒

- **只拨给已同意接收来电的人**，例如主动投递简历、明确同意回访的候选人。不要用来拨打购买或爬取来的号码。
- **遵守拨打时段**：默认每天 9:00–20:00（示例 job 里排除了周日），请按当地法规和行业规范调整 `call_hours`。真实适配器每通拨打前都会检查时段，不能关闭。
- **如实表明身份**：话术里应说明是 AI 助手、代表哪家公司来电，对方拒绝后立即结束，不要反复拨打。
- **遵守当地法律法规**，包括个人信息保护、通信管理、录音告知等方面的规定。是否需要录音告知、号码是否需要报备，请向外呼平台和法务确认。
- 名单、状态文件、飞书表格都含手机号。状态目录权限为 600，请勿提交到仓库，也不要把表格链接转给无关的人。

## 已知限制

- **`aliyun` 适配器没有在本仓库中与真实平台联调过**。发起外呼的 API 名称和参数需要按官方文档配置；签名算法和结果解析只做了离线测试。
- **飞书写入只用模拟 HTTP 做过测试**，没有连真实租户验证。权限名、字段类型如果和开放平台的最新文档不一致，以官方文档为准。
- 只支持单进程逐个拨打，同一时间只跑一个批次，不做多线路并发。
- 状态存在本地 JSON 文件里，不适合多实例部署。
- 如果拨号请求已经发出、但还没拿到通话编号时进程崩溃，续打时这个人会被标记为「未查到结果，请人工核对」，不会自动重拨。这样宁可漏打，也不会重复拨打。
- mock 模式默认不检查拨打时段，方便随时试跑；加 `--enforce-hours` 可以打开。真实适配器始终检查。

## License

[MIT](LICENSE)
