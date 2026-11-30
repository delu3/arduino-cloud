# Arduino 室内环境研究项目

研究题目：Arduino UNO R4 WiFiを用いた室内環境データ収集および可視化システム

本目录是供 Codex 继续开发的项目副本。桌面 `sg` 中的原始文件未修改。本次没有推送 GitHub、部署 Render 或烧录开发板。

## 当前状态

- 后端：兼容原 `/` 和 `POST /data`，新增校验、SQLite 保存、三项评价、重复事件处理、历史查询与 Excel 导出。
- 前端：日语页面 `/dashboard`，筛选、分页、六种时序曲线，明确标注 GL5549 为 ADC 原始值。
- 固件：三项评价、D9 模式切换、点阵显示、失败重试代码已提供；实际按钮/传感器/HTTPS 联调仍待完成。
- Supabase：适配代码与 SQL 已提供；尚未创建项目、执行 SQL 或验证云端存储。
- 分析：提供 Excel/CSV 描述统计与 Spearman 相关分析脚本；没有用模拟数据作研究结论。
- 原本的串口到 Excel 程序未随本次源码提供，无法确认其解析方式。新版 JSON 保留 `sensory=comfort` 别名，后续需要补充原程序验证。

日语研究说明、评分定义、开发阶段与实机验收步骤见 [docs/開発計画と検証.md](docs/開発計画と検証.md)。

## 本地启动（PowerShell）

使用 Python 3.10 或以上版本，在此目录打开终端：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:STORAGE_BACKEND = "sqlite"
$env:SQLITE_PATH = "measurements.db"
.\.venv\Scripts\python.exe app.py
```

打开 <http://127.0.0.1:5000/dashboard>。首页 `/` 保留原服务器运行提示。数据库会在本地创建并在重启后保留；不要把数据库文件上传 GitHub。

无需 Arduino 的独立模拟演示（监听本机，不向 Render 或 Supabase 发送数据）：

```powershell
.\.venv\Scripts\python.exe -m tools.demo
```

打开 <http://127.0.0.1:5051/dashboard>。页面明确标注模拟数据，使用独立的 `work/demo.db`，不要用它写实验结果。

测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --check static/dashboard.js
```

## Arduino 配置与接线

1. 打开 `firmware/room_environment/room_environment.ino`。
2. 将同目录 `arduino_secrets.h.example` 复制为 `arduino_secrets.h`，只在本机填写 Wi-Fi 信息。
3. 安装/选择 Arduino UNO R4 WiFi 板卡包，安装 DHT sensor library 及 Adafruit Unified Sensor。WiFiS3、Arduino_LED_Matrix 由板卡包提供。
4. DHT11 接 D2，GL5549 分压输出接 A0，原按钮接 D4～D8。新增 D9 按钮一端接 D9，另一端接 GND，采用 `INPUT_PULLUP`。外部接线、供电与分压电路沿用你已验证的配置。
5. 点阵 C=整体舒适度，T=冷热感，L=明亮度感。右边显示当前分数，底部三组点显示各项是否已录入。D9 循环切换，D4～D8 分别录入 1～5 分。
6. 第三项完成后读取传感器并发送；P=等待发送，E=需要检查 HTTP 错误。HTTP 200 后清空进入下一轮。

**当前固件默认主机仍是现有 Render 地址。先完成本地测试与云端后端升级，再烧录新固件。旧线上服务不会保存新增三项字段，不能用于验收新版功能。** 本地开发使用 HTTP 仅限回环地址；Arduino 实际上传仍采用 `WiFiSSLClient` 连接 443。

新评分定义需要在实验前由指导教师确认，见日语文档。120 秒内未完成的评价会重置；评分全部完成后禁止修改直到发送成功。每次自动重试间隔为上次请求结束后 30 秒。400/401/403/409 等需要处理的错误显示 E，检查配置后可按 D9 重试同一记录。网络请求仍是阻塞式，最长可能等待 Wi-Fi 20 秒、服务器响应 90 秒及库内部连接超时。待发送数据仅保存在 RAM，断电丢失。

`firmware/legacy_https/` 提供原单项评价 HTTPS 草图的凭据分离版本，便于回退；此版本同样需本机配置 `arduino_secrets.h`，不含访问令牌请求头。

## 数据接口

旧数据格式仍接受：

```json
{"temperature":25.0,"humidity":50,"light":420,"sensory":4}
```

新格式（event_id 为每轮唯一 UUID，失败重试必须保留相同 ID 和相同测量内容）：

```json
{"schema_version":2,"event_id":"afc12597-bbe4-42bf-b0f9-58fb5db18aa8","device_id":"uno-r4-01","temperature":25.0,"humidity":50,"light":420,"comfort":4,"sensory":4,"thermal":3,"brightness":2}
```

服务端在保存成功后返回 200；相同事件重发返回 200 且 `duplicate=true`；同一 ID 配不同数据返回 409；格式错误 400；认证失败 401；保存不可用 503。旧格式没有事件 ID，不具备重试去重保证。旧 `sensory` 映射到 `comfort`，其余两项保存为 NULL。**收到时间 `received_at` 为 UTC 服务器时间，不代表实际传感器测量时间**。

`GET /api/readings` 支持 `start`、`end`（含时区的 ISO 8601，均含边界）、`device_id`、`limit`（1～500）与 `offset`。时间参数中的 `+` 需 URL 编码，可直接用 `Z` 表示 UTC。图表只显示当前页，页面每页100条。分页按接收时间和事件 ID 倒序；采集持续进行时重新查询会移动页边界，导出时可固定结束时间减少变化。

`GET /export.xlsx` 导出已应用搜索条件的全部记录，最多10000条；超过会拒绝并提示缩小时间范围，避免静默截断。旧数据缺失项保持空白。

## 安全配置与未来云端部署

`.env.example` 仅作为配置说明，不会自动加载。PowerShell 可使用 `$env:变量名 = "值"` 设置；真实值只在本机或 Render Environment 中填写，勿放在命令截图、聊天或 GitHub。`arduino_secrets.h`、`.env`、数据库、Excel 已被忽略。

Supabase 密钥仅保存在 Flask 的服务器环境变量，不能放入 Arduino 或页面。Supabase 官方说明中 secret/service_role 权限会绕过 RLS，因此 SQL 禁止 anon/authenticated 直接访问，页面只通过 Flask 查询。参考：[Supabase API keys](https://supabase.com/docs/guides/getting-started/api-keys)、[RLS](https://supabase.com/docs/guides/database/postgres/row-level-security)。

创建 Supabase 后的步骤（本次未执行）：

1. 在 SQL Editor 执行 `sql/001_measurements.sql`。如果已有同名表，先核查结构；`IF NOT EXISTS` 不会升级旧表。
2. 在 Render Environment 中设置 `STORAGE_BACKEND=supabase`、`SUPABASE_URL`、`SUPABASE_KEY`。
3. 设置 `DASHBOARD_PASSWORD`，Web 登录用户名固定为 `research`。Basic 认证必须在 HTTPS 下使用。
4. 设置独立 `INGEST_API_KEY`；相同值仅写入新版固件本机的配置头。服务端检查请求头 `X-API-Key`。
5. 构建命令 `pip install -r requirements.txt`，保留启动入口 `gunicorn app:app`，建议完整命令 `gunicorn --bind 0.0.0.0:$PORT --timeout 120 app:app`。
6. 验收真实 HTTPS 保存、重发去重、查询和导出。数据库失败不得显示成功。`/healthz` 只是进程存活检查，不能证明 Supabase 已连通。

Render 环境下默认拒绝使用 SQLite，避免临时磁盘被误当作云端持久化。旧固件不发送 API key，如需短期保持接入，可以暂不设置 `INGEST_API_KEY`，显式设置 `ALLOW_LEGACY_INGEST=true`；这是开放未认证写入的过渡方案，升级固件后立即关闭。不要在实验正式采集期间保持开放写入。

本次没有上传凭据。原始 Arduino 文件中的 Wi-Fi 密码仍在桌面原文件中；迁移副本未复制真实值。若原文件曾进入公开仓库或被分享，应更换该 Wi-Fi 密码；当前无法检查远程 Git 历史。

## 分析导出的数据

```powershell
.\.venv\Scripts\python.exe analysis/analyze.py "你的导出文件.xlsx" --output analysis/results
```

输出 `summary.json`、`correlations.csv`、`grouped.csv`。同一 event_id 去重，使用成对有效数据，不填补缺失评价；报告每组样本数和缺失数。相关系数采用并列排名平均秩；少于3对或某变量恒定时不计算。该脚本提供探索性描述，不计算显著性、不推断因果，也不处理同一被试的重复测量效应。

正式实验应另行设计匿名被试编号、服装/活动/房间条件和重复测量方案。目前尚未加入被试管理，不应把不同记录直接当成相互独立的被试样本。
