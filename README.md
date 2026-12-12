# Image Generation MCP

**通用名称：`image_generation`。** 一个本地 stdio MCP 图像生成工具，支持 OpenAI Images 兼容接口，也支持用 JSON 模板适配其他 HTTP 作图服务。

- 三项配置：`IMAGE_API_KEY`、`IMAGE_API_URL`、`IMAGE_MODEL`。
- 自动补全 `/images/generations`；无需模型自己具有出图能力。
- 支持出图、只读连接检查、图片读取、历史任务恢复。
- 本地幂等记录与数量额度；不自动重复提交收费请求。
- 没有强绑定某个供应商；兼容接口以实际协议为准，不保证任意 API 都能仅凭三项接入。

## 文档入口

- **USER_MANUAL.md**：安装、配置、客户端接入、工具参数、任务状态与故障处理。
- **CLIENT_INSTRUCTIONS.md**：可直接交给其他 AI 的工具使用规则（中英双语）。
- **PUBLISHING.md**：GitHub 上传步骤、发布范围、检查清单。
- **SECURITY.md**：密钥、下载策略、任务隐私、已知限制。

## 快速开始

Python 3.11+。Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[test]' --timeout 120
Copy-Item -LiteralPath '.env.example' -Destination '.env'
Copy-Item -LiteralPath 'config.auto.example.json' -Destination 'config.json'
```

仅在首次创建时复制；不要覆盖已有 `.env`。本机项目已经配置完成，不需要重新执行复制步骤。

填写 `.env`：

```dotenv
IMAGE_API_KEY=你的Key
IMAGE_API_URL=https://你的服务地址/v1
IMAGE_MODEL=你的作图模型名称
```

客户端启动命令：

```text
<项目目录>/.venv/Scripts/python.exe -m image_generation_mcp --config <项目目录>/config.json --env-file <项目目录>/.env
```

在客户端注册为 `image_generation`。完整 JSON/TOML 示例见手册及 `mcp.*.example.*`。

## 工具

`get_image_service_info` · `check_image_connection` · `generate_image` · `get_image_task` · `read_generated_image` · `list_image_tasks`

AI 提示示例：

> 使用 image_generation 工具生成一张咖啡品牌首页配图，并把图片用于网页。

## 验证与维护

当前 Windows 环境已在兼容端点验证 `gpt-image-2`：真实出图 HTTP 200，读取 PNG 成功。该记录只说明已测试的账号、模型和接口，不是对所有供应商的兼容承诺。所有本地任务与图片不在源代码分享包中。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\smoke_test.py
.\.venv\Scripts\python.exe scripts\live_check.py
```

前两个为离线测试；第三个只读网络检查，不生成图片。`live_check.py --generate-one` 会请求一张真实测试图，可能收费，必须明确需要时使用。

源代码分享包：

```powershell
.\.venv\Scripts\python.exe scripts\build_share.py
```

脚本按白名单打包并检查当前已知 Key，不包含 `.env`、本机 `config.json`、`.venv`、output、图片或数据库。它不是完整秘密扫描器。GitHub 发布前仍需人工审查；尚未替项目选择开源许可证。
