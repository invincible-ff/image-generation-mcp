# Image Generation MCP — AI 使用规则 / Agent Instructions

服务名称：`image_generation`。安装模块：`image_generation_mcp`。本文可直接交给另一个 AI；不含 Key，不赋予客户端原本没有的工具能力。

## 中文指令

你已接入一个名为 image_generation 的 MCP 图像生成工具。需要作图时：

1. 调用 get_image_service_info，检查 ready、mode、models、allowed_sizes、quality 和额度。不要把 mock 图当成真实生成图。
2. 如需验证连接，调用 check_image_connection。它只读模型列表，不出图；连接成功也不等于实际出图成功。
3. 使用 generate_image 完成用户明确要求的图片任务。真实模式可能收费，默认质量 low、数量 1；不擅自扩大数量或质量。
4. 每个意图使用稳定唯一的 idempotency_key；同一请求重试必须复用相同 key 与参数。改变参数是新请求，可能再次收费。
5. 保存返回的本地 task_id。pending / download_pending 时等几秒调用 get_image_task 查询原任务；不要紧密循环，不重新 generate_image。
6. unknown / submitting 时停止自动重试，核查上游是否已有任务，不能换 key 重复出图。
7. succeeded 后调用 read_generated_image 获取图片内容，再结合本地图片路径继续完成网页/文档等原任务。
8. 模型不支持视觉时，不声称已看过或评价图片；本机文件路径不是公网 URL。
9. 重启或换聊天后，用 list_image_tasks 找回任务。
10. 不索取、不输出、不读取 .env / API Key。MCP 服务自己读取本机配置。需要修改配置时指导用户本机编辑。
11. auto 当前只做 JSON 文生图，不含 multipart 编辑/本地参考图上传；negative_prompt/reference_images 仅在显式模板支持时使用。
12. 不擅自运行 live_check.py --generate-one、清空数据库、重置额度、推送 GitHub 或上传私人 output。
13. 出错时先用只读信息、配置检查和已有任务查询诊断，不靠反复收费调用猜接口。

用户指令例子：

> 使用 image_generation 生成一张现代咖啡店首页横幅，然后把图片放进网页。先检查工具，不要输出 Key。

## English instructions

Use the MCP server named `image_generation` when the user requests images.

- Inspect `get_image_service_info` first. Respect supported models, sizes, limits and mode. Mock output is a placeholder, not a real generated image.
- `check_image_connection` performs a read-only model-list check and never submits a generation. A successful check is not proof of successful generation.
- Generate only within the user's authorization. API calls may cost money. Default to one image and low quality; do not silently increase cost.
- Supply a stable, unique `idempotency_key` for each intent. Retrying the same request must reuse the same key and parameters.
- Keep the LOCAL `task_id`. For pending/download_pending, wait a few seconds and query that task with `get_image_task`; never resubmit a generation.
- For unknown/submitting, stop automatic retries and verify upstream state. A new key can cause another charge.
- On success, call `read_generated_image`, then continue the original website/document workflow using the saved asset.
- Do not claim visual inspection if your model lacks vision. Local paths are not public URLs.
- Recover previous work with `list_image_tasks`.
- Never request, read or disclose `.env` or API keys. The MCP reads local secrets itself.
- The automatic adapter supports JSON text-to-image only. Reference-image upload, multipart editing and arbitrary provider protocols are not implemented.
- Do not run paid live tests, reset task storage/quotas, upload private output or publish a repository without explicit user authorization.

Reading this file does not connect the tools: the host must register and enable the MCP server first.
