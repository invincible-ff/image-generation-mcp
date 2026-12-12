# Image Generation MCP 使用手册

版本：0.2.0。MCP 注册名称：**`image_generation`**。Python 模块：`image_generation_mcp`。项目/分发包：`image-generation-mcp`。

## 1. 它能做什么

让支持 MCP 工具调用的 AI 使用一个独立作图 API：理解任务 → 编写提示词 → 调用出图 → 读取图片 → 继续完成网页、文档等产物。

支持：

- OpenAI Images 兼容的文生图 JSON API（三项自动配置）。
- 自定义 JSON HTTP 提交/查询接口，包括异步任务。
- PNG/JPEG/WEBP 解码与本地 PNG 保存。
- MCP 图片内容返回、持久化任务和本地重复提交保护。

**边界：**不是所有模型协议的万能转换器；不支持工具调用的纯聊天网页不能直接接入；没有视觉输入的模型不能因为接上 MCP 就看懂图片。没有远程 HTTP MCP、AK/SK 签名、multipart 图片上传或完整图片编辑流程。

## 2. 安装与本机位置

当前机器的目录：`D:\Dev\Workspace\Codex\image-generation-mcp`。

本机已安装运行依赖，并已配置 API。迁移到新电脑时重新建立虚拟环境，不要直接复制 `.venv`。

### Windows PowerShell

```powershell
Set-Location '你的项目目录'
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[test]' --timeout 120
if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}
if (-not (Test-Path -LiteralPath 'config.json')) {
    Copy-Item -LiteralPath 'config.auto.example.json' -Destination 'config.json'
}
```

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]' --timeout 120
# 仅在目标文件不存在时创建
[ -e .env ] || cp .env.example .env
[ -e config.json ] || cp config.auto.example.json config.json
```

macOS/Linux 启动方式已提供，但本次真实验证环境为 Windows，不应视为所有操作系统均已测试。

若希望复现依赖版本，用 `python -m pip install -r requirements.lock.txt`；文件按操作系统标记 Windows 专用包。

## 3. 三项自动配置

编辑本机 `.env`：

```dotenv
IMAGE_API_KEY=你的APIKey
IMAGE_API_URL=https://你的服务地址/v1
IMAGE_MODEL=模型名称
```

在支持该协议的京东云入口，已有验证示例是：

```dotenv
IMAGE_API_URL=https://modelservice.jdcloud.com/v1
IMAGE_MODEL=gpt-image-2
```

示例没有 Key，其他用户必须填写自己的 Key，模型可用性与账号权限以实际服务为准。

`config.json` 使用 `"mode": "auto"`。自动适配行为：

| 输入 URL | 提交地址 |
| --- | --- |
| `https://host/v1` | `https://host/v1/images/generations` |
| `https://host/v1/` | 同上 |
| `https://host` | `https://host/v1/images/generations` |
| 完整 `https://host/v1/images/generations` | 保持原地址 |

必须为 HTTPS，不能嵌入账号、Key query 或 fragment。其他 API 的路径，例如 `/chat/completions`，会被拒绝，不会猜测图片协议。自定义基础路径会在其后添加 `/images/generations`。

服务从 `config.json` 同目录发现 `.env`，也可通过 `--env-file` 显式指定。继承的环境变量优先于 `.env`。更改配置后重启 MCP。

本机已把旧的 JDCLOUD_* 变量名迁移成 IMAGE_*，值保持不变。为兼容旧部署，仍接受旧变量名作为新名字不存在时的备用来源；新字段存在时优先，空的新字段也不会偷偷采用旧值。

可选高级字段：`IMAGE_API_ID`、`IMAGE_QUERY_URL`，仅用于自定义异步模板，auto 不需要 apiId。

## 4. 注册到客户端

每款客户端注册一次即可；换聊天框不需要重新安装，但它必须加载该配置。云端 AI 无法直接运行你电脑上的 stdio 程序。

### 通用 JSON

把这段合并到使用 `mcpServers` 格式的客户端配置中。**不要整体覆盖其他已有服务**，把路径改成该电脑的绝对路径：

```json
{
  "mcpServers": {
    "image_generation": {
      "command": "D:/Dev/Workspace/Codex/image-generation-mcp/.venv/Scripts/python.exe",
      "args": [
        "-m", "image_generation_mcp",
        "--config", "D:/Dev/Workspace/Codex/image-generation-mcp/config.json",
        "--env-file", "D:/Dev/Workspace/Codex/image-generation-mcp/.env"
      ]
    }
  }
}
```

macOS/Linux 将 command 换成 `<绝对项目目录>/.venv/bin/python`。

### Codex TOML

```toml
[mcp_servers.image_generation]
command = 'D:\Dev\Workspace\Codex\image-generation-mcp\.venv\Scripts\python.exe'
args = [
  '-m', 'image_generation_mcp',
  '--config', 'D:\Dev\Workspace\Codex\image-generation-mcp\config.json',
  '--env-file', 'D:\Dev\Workspace\Codex\image-generation-mcp\.env'
]
startup_timeout_sec = 30
tool_timeout_sec = 300
```

本机的旧 `jdcloud_image` 注册已迁移成 `image_generation`，不需要再添加一份。若旧会话未发现新工具，刷新连接、开新聊天或重启客户端。

密钥不写进上述客户端配置，服务自己读取 `.env`。不要把 Key 放进传给 AI 的说明或参数。

## 5. 给其他 AI 的启动指令

可以直接把 `CLIENT_INSTRUCTIONS.md` 交给另一个 AI，也可以复制：

> 我已接入名为 image_generation 的 MCP。需要图片时，先调用 get_image_service_info；必要时用 check_image_connection 做不出图的检查。使用 generate_image 出图，给每个意图分配稳定唯一的 idempotency_key；同一请求重试必须复用它。pending/download_pending 查询原 task_id，禁止重新出图；unknown/submitting 停止自动重试。成功后调用 read_generated_image 读取图片，并继续完成我原来的任务。真实调用可能收费，不擅自增大数量或提高质量。不要读取或索取 .env / API Key。

这段说明不能替代客户端注册，也不能让没有工具能力的软件突然拥有工具。

## 6. 工具接口

### `get_image_service_info()`

无参数。返回 mode、ready、auto_configured、实际提交接口、允许模型/尺寸、默认质量、数量限制和输出目录。缺少配置时返回 `missing_configuration`。不返回 Key。

### `check_image_connection()`

无参数。只读调用模型列表；不提交生成请求，不返回完整模型列表。

重要返回字段：`checked`、`reachable`、`target_model_listed`、`generation_request_sent=false`。

模型列表访问成功不等于出图成功；模型未出现在列表也不一定证明不可用。自定义接口未配置 models_url 时可能无法检查。

### `generate_image(...)`

| 参数 | 必填 | 默认/含义 |
| --- | --- | --- |
| `prompt` | 是 | 1–8000 字符非空提示词 |
| `idempotency_key` | 是 | 1–128 字符，字母/数字/`_ . : -`，同一意图重试保持不变 |
| `model` | 否 | 配置中的首个模型；只允许列表内的模型 |
| `size` | 否 | `1024x1024`，必须在允许尺寸列表中 |
| `n` | 否 | 1，不能超过单次额度 |
| `quality` | 否 | auto 模板默认 low；允许 low/medium/high/auto |
| `negative_prompt` | 否 | 仅在自定义模板包含变量时支持 |
| `reference_images` | 否 | 最多 4 个公开 HTTPS URL，仅自定义模板支持，无本地上传 |

例子：

```json
{
  "prompt": "一张现代咖啡馆的网页横幅，暖色自然光，留白，不含文字",
  "idempotency_key": "coffee-homepage-hero-v1",
  "size": "1536x1024",
  "quality": "low",
  "n": 1
}
```

返回本地 task_id、状态、上游任务 ID（如有）与图片信息。真实模式可能收费。当前 auto 默认不支持 negative_prompt、参考图或 multipart 编辑；不要为了支持这些参数随意猜接口。

### `get_image_task(task_id)`

使用服务返回的**本地 task_id**，不是你自己猜的上游 ID。查询已提交任务或重试下载，不会重新提交出图。异步任务由客户端主动查询；建议等几秒，不紧密循环。

### `read_generated_image(task_id, index=1, max_edge=1024)`

返回 MCP PNG 图片内容。index 从 1 开始，max_edge 允许 64–1536。原尺寸图片留在磁盘，返回的预览最多 4 MiB。只允许读取任务登记且位于输出目录内的图片，不是任意文件读取工具。

### `list_image_tasks(limit=10)`

返回最近任务；limit 允许 1–50。可在重启或换聊天后恢复图片。不同客户端共享同一 output 数据库时，共享记录和额度。

## 7. 状态与正确重试

| 状态 | 操作 |
| --- | --- |
| `succeeded` | 读取图片并继续任务 |
| `pending` | 等待后查询原 task_id |
| `download_pending` | 查询原任务重试下载，必要时刷新上游图片地址 |
| `unknown` | 网络等造成提交结果不确定，停止自动出图重试，核查上游 |
| `submitting` | 正在提交或进程曾中断，同样不要新建收费请求 |
| `failed` | 确认原因，由用户决定是否用新的意图提交 |

同一 key + 同一参数复用任务；同一 key + 不同参数拒绝。修改模型、提示词、质量、适配配置可能构成参数变化。

这是本地幂等记录，不是上游幂等保证。删除数据库、换 output 目录或新建 key 可能再次扣费。失败/未知任务也按请求数量保守计入额度；不要为了重试重置额度。

## 8. 测试与运行

```powershell
# 只检查配置，不联网
.\.venv\Scripts\python.exe -m image_generation_mcp --config config.json --check-config

# 只读真实连接检查，不出图
.\.venv\Scripts\python.exe scripts\live_check.py

# 完全离线单元与 MCP 子进程测试
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\smoke_test.py
```

`live_check.py --generate-one` 明确请求一张 1024×1024 低质量真实图，可能收费。平常不用执行；无明确用户授权不要让其他 AI 自动运行它。

通常由客户端启动服务；手工运行 `python -m image_generation_mcp --config config.json` 后等待 stdin/stdout 通信是正常的，不会打开网页。普通输出不能污染 MCP stdout，诊断日志走 stderr。

## 9. 默认限制与隐私

默认：单次 2 张、每日 20 张、额度日期按 UTC+8；不是人民币预算。可在 config.json 调整，但应考虑实际账单。

auto 模式信任你选定的 API 返回的公开 HTTPS 图片地址，CDN 下载不携带 Key。自定义模式默认用主机白名单。不跟随重定向；拒绝私网；限制 JSON、图片字节与像素。DNS 检查不是完整网络沙箱。

output 数据库包含提示词、参考图 URL、任务和待下载数据。没有自动加密/清理，不要上传 output。Key 不写入任务数据库。更多见 SECURITY.md。

## 10. 高级自定义接口

使用 `mode=http` 并编辑 provider 配置：

- `submit_url`、`query_url`、`query_method`（GET/POST）。
- `auth_header` / `auth_scheme` / `api_key_env`。
- `submit_body`、`query_body` JSON 模板。
- `response.task_id_paths` / `status_paths` / `image_url_paths` / `image_base64_paths`。
- success/failure 值及 `image_download_hosts`。

`${ENV_NAME}` 插入非敏感环境变量；禁止插入 Key/Secret/Token。`{{prompt}}` 等为工具变量，整个值是变量时保留整数/数组类型。响应路径用点与 `*` 展开数组，首个非空匹配优先。

profiles 提供 JoyCreator 异步与兼容接口示例；不是所有模型的统一协议。切换核心适配配置后，未完成任务应使用原配置查询。

## 11. 常见故障

- **没有工具：**检查客户端是否支持 MCP、服务是否启用、command 是否是正确绝对路径；重载连接。
- **仍是 mock：**config.json 应是 auto；smoke_test 特意固定 mock，不用于真实作品。
- **ready=false：**根据 missing_configuration 在本机填配置，别把 Key 发给 AI。
- **401/403：**核对 Key 与账号权限，不能靠反复出图测试解决。
- **模型不支持参数：**核对该模型的尺寸、质量和接口兼容性，不自动切换收费接口试错。
- **超时/unknown：**先核查原任务，禁止换 key 反复提交。
- **download_pending：**核对图片域名/网络，查询原任务重试下载，不重新出图。
- **同 key 参数冲突：**若真是新的意图，用新 key；若是重试，恢复原参数。新的 key 可能收费。
- **迁移目录后旧任务路径失效：**本机重命名已迁移完成记录；未来迁移需同时处理记录路径，不能只复制虚拟环境。

## 12. 分享与 GitHub

直接分享 `CLIENT_INSTRUCTIONS.md` 让其他 AI 理解工具；分享整个源码包才能让别人安装服务。对方使用自己的 API Key，并在自己的客户端注册。

用 `scripts/build_share.py` 生成不含密钥/图片/数据库的源码 ZIP。上传步骤见 PUBLISHING.md。上传 GitHub 是分享代码，不会自动让 GitHub 托管并运行此 MCP，也不会自动接入别人的 AI。
