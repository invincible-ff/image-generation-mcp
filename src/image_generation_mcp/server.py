from __future__ import annotations

import argparse
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP, Image as MCPImage
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .provider import ProviderError
from .service import ImageService, ServiceError
from .settings import Settings, load_settings
from .store import StoreError


def redact(value: Any, settings: Settings) -> Any:
    secret = os.environ.get(settings.provider.api_key_env, "").strip()
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]") if secret else value
    if isinstance(value, list):
        return [redact(item, settings) for item in value]
    if isinstance(value, dict):
        return {key: redact(item, settings) for key, item in value.items()}
    return value


def build_server(service: ImageService) -> FastMCP:
    @asynccontextmanager
    async def lifespan(_: FastMCP):
        try:
            yield {}
        finally:
            await service.close()

    server = FastMCP(
        "image_generation",
        instructions=(
            "先调用 get_image_service_info 检查模式、配置、模型和尺寸。"
            "可调用 check_image_connection 做不出图的只读认证/模型检查。"
            "mock 只生成测试占位图，不能称为真实上游作图服务作图。"
            "真实作图可能收费，请遵循用户授权。"
            "调用 generate_image 时使用稳定、唯一的 idempotency_key；重试同一请求必须复用它。"
            "pending 或 download_pending 时等待约 3–5 秒再调用 get_image_task，"
            "不要紧密循环，也不要重新 generate_image。"
            "unknown/submitting 表示提交结果不确定，必须人工核查，禁止自动换 key 重试。"
            "完成后调用 read_generated_image 获取图片内容，再继续用户原来的任务。"
            "参考图仅支持公开 HTTPS URL。不要在聊天中索取或输出 API Key。"
        ),
        lifespan=lifespan,
    )

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def get_image_service_info() -> dict[str, Any]:
        """查看配置是否就绪、模拟/真实模式、允许的模型、尺寸和额度；绝不返回密钥。"""
        return redact(service.info(), service.settings)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    async def check_image_connection() -> dict[str, Any]:
        """只读检查 API 认证和模型列表，不提交出图、不返回密钥或完整模型列表。"""
        try:
            return redact(await service.check_connection(), service.settings)
        except Exception:
            raise ToolError("只读连接检查异常；详细内容已隐藏，未提交出图。") from None

    @server.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
    ))
    async def generate_image(
        prompt: str, idempotency_key: str, model: str | None = None,
        size: str = "1024x1024", n: int = 1, negative_prompt: str | None = None,
        reference_images: list[str] | None = None, quality: str | None = None,
    ) -> dict[str, Any]:
        """出图，可能收费。重试必须复用 idempotency_key。返回本地 task_id 和状态。

        仅使用 get_image_service_info 列出的模型和尺寸。
        negative_prompt/reference_images 只有配置模板包含对应字段时才传给上游。
        自动兼容模式默认 quality=low，可显式选择 medium/high/auto；高质量可能更贵。
        此工具不等待异步上游任务完成；pending 请查询原任务。
        """
        try:
            result = await service.generate(
                prompt, idempotency_key, model, size, n, negative_prompt, reference_images, quality
            )
            return redact(result, service.settings)
        except (ServiceError, StoreError, ProviderError) as error:
            raise ToolError(redact(str(error), service.settings)) from None
        except Exception:
            raise ToolError("服务发生异常；详细内容已隐藏。请核查已有任务，不要重复提交。") from None

    @server.tool(annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
    ))
    async def get_image_task(task_id: str) -> dict[str, Any]:
        """查询已有任务，或重试下载已生成图片；绝不重新提交出图请求。"""
        try:
            return redact(await service.get_task(task_id), service.settings)
        except (ServiceError, StoreError, ProviderError) as error:
            raise ToolError(redact(str(error), service.settings)) from None
        except Exception:
            raise ToolError("任务查询失败；详细内容已隐藏。不会重新提交出图。") from None

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def read_generated_image(task_id: str, index: int = 1, max_edge: int = 1024) -> MCPImage:
        """返回图片内容供客户端展示/视觉模型查看。index 从 1 开始；原图保留在本地。"""
        try:
            return MCPImage(data=service.read_image(task_id, index, max_edge), format="png")
        except (ServiceError, StoreError) as error:
            raise ToolError(str(error)) from None

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def list_image_tasks(limit: int = 10) -> dict[str, Any]:
        """列出最近的本地任务；重启或换聊天框后可找回图片。"""
        try:
            return {"tasks": redact(service.recent_tasks(limit), service.settings)}
        except (ServiceError, StoreError) as error:
            raise ToolError(str(error)) from None

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Image Generation MCP (local stdio)")
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--check-config", action="store_true", help="Check configuration; no API calls")
    arguments = parser.parse_args()
    try:
        settings = load_settings(arguments.config, arguments.env_file)
    except Exception:
        parser.error("配置加载失败。请检查文件路径、JSON 格式和字段；详细内容已隐藏。")
    if arguments.check_config:
        missing = settings.readiness()
        print(json.dumps({"mode": settings.mode, "ready": not missing,
                          "missing_configuration": missing}, ensure_ascii=False))
        raise SystemExit(2 if missing else 0)
    # stdout belongs exclusively to the MCP protocol. SDK logs go to stderr.
    build_server(ImageService(settings)).run(transport="stdio")
