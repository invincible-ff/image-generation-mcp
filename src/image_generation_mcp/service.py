from __future__ import annotations

import asyncio
import io
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from PIL import Image, UnidentifiedImageError

from .provider import (
    HttpProvider, ProviderError, decode_image, mock_image, validate_network_url,
    validate_url_syntax,
)
from .settings import Settings
from .store import TaskStore, public_task


class ServiceError(Exception):
    pass


class ImageService:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self.store = TaskStore(Path(settings.output_dir), settings.quota_utc_offset_hours)
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.request_timeout_seconds),
            follow_redirects=False,
            # Ignore proxy environment variables unless a reviewed transport is supplied.
            trust_env=False,
        )
        self.provider = HttpProvider(settings, self.client)
        self.lock = asyncio.Lock()

    async def close(self) -> None:
        await self.client.aclose()

    def info(self) -> dict[str, Any]:
        missing = self.settings.readiness()
        return {
            "name": "image_generation", "version": "0.2.0", "mode": self.settings.mode,
            "auto_configured": self.settings.auto_configured,
            "default_quality": self.settings.default_quality,
            "resolved_submit_endpoint": self.public_endpoint(),
            "ready": not missing, "missing_configuration": missing,
            "api_key_configured": bool(os.environ.get(self.settings.provider.api_key_env, "").strip()),
            "models": self.settings.models, "allowed_sizes": self.settings.allowed_sizes,
            "limits": {"max_images_per_call": self.settings.max_images_per_call,
                       "max_images_per_day": self.settings.max_images_per_day},
            "output_dir": self.settings.output_dir,
            "notice": "模拟模式不会调用上游作图服务。" if self.settings.mode == "mock" else
                      "真实模式可能产生费用；查询已有任务，不要重复提交。",
        }

    def public_endpoint(self) -> str | None:
        if not self.settings.provider.submit_url:
            return None
        parts = urlsplit(self.settings.provider.submit_url)
        host = parts.hostname or ""
        if parts.port:
            host += f":{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))

    async def check_connection(self) -> dict[str, Any]:
        missing = self.settings.readiness()
        if missing:
            return {"checked": False, "missing_configuration": missing,
                    "generation_request_sent": False}
        if self.settings.mode == "mock":
            return {"checked": False, "mode": "mock", "generation_request_sent": False,
                    "reason": "mock 模式不联网；显式选择 auto 或 http 才使用真实配置。"}
        return await self.provider.check_connection(self.settings.models[0])

    def provider_fingerprint(self) -> str:
        data = json.dumps(self.settings.provider.model_dump(
            exclude={"image_download_hosts", "allow_private_hosts", "trust_provider_image_hosts"}
        ), sort_keys=True)
        return hashlib.sha256(data.encode()).hexdigest()

    async def generate(self, prompt: str, idempotency_key: str, model: str | None = None,
                       size: str = "1024x1024", n: int = 1,
                       negative_prompt: str | None = None,
                       reference_images: list[str] | None = None,
                       quality: str | None = None) -> dict[str, Any]:
        if self.settings.readiness():
            raise ServiceError("真实模式配置尚未完成；请先调用 get_image_service_info。")
        if not prompt.strip() or len(prompt) > 8000:
            raise ServiceError("prompt 必须为 1–8000 字符的非空文本。")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", idempotency_key):
            raise ServiceError("idempotency_key 只能包含字母、数字和 _ . : -，长度 1–128。")
        model = model or self.settings.models[0]
        if model not in self.settings.models:
            raise ServiceError("模型不在配置的允许列表中。")
        if size not in self.settings.allowed_sizes or not re.fullmatch(r"\d{1,5}x\d{1,5}", size):
            raise ServiceError("size 不在允许列表中，或不是 WIDTHxHEIGHT 格式。")
        width, height = map(int, size.split("x"))
        if width < 1 or height < 1 or width * height > self.settings.max_image_pixels:
            raise ServiceError("图片尺寸超过像素上限。")
        if not 1 <= n <= self.settings.max_images_per_call:
            raise ServiceError("n 超过单次允许数量。")
        if negative_prompt is not None and len(negative_prompt) > 4000:
            raise ServiceError("negative_prompt 不可超过 4000 字符。")
        references = reference_images or []
        if len(references) > 4:
            raise ServiceError("最多允许 4 张参考图。")
        for url in references:
            if len(url) > 4096:
                raise ServiceError("参考图 URL 过长。")
            # We never read arbitrary local paths, and reject private-network references.
            if self.settings.mode == "mock":
                validate_url_syntax(url)
            else:
                await validate_network_url(url)
        if quality is not None and quality not in {"low", "medium", "high", "auto"}:
            raise ServiceError("quality 仅允许 low、medium、high、auto。")
        effective_quality = None
        if self.settings.mode == "http":
            template = json.dumps(self.settings.provider.submit_body)
            if "{{quality}}" in template:
                effective_quality = quality or self.settings.default_quality
            elif quality is not None:
                raise ServiceError("当前适配模板不支持 quality；未发送请求。")
            if negative_prompt and "{{negative_prompt}}" not in template:
                raise ServiceError("当前适配模板不支持 negative_prompt；未发送请求。")
            if references and "{{reference_images}}" not in template:
                raise ServiceError("当前适配模板不支持参考图；未发送请求。")
            if n > 1 and "{{n}}" not in template:
                raise ServiceError("当前适配模板不支持多图；未发送请求。")
        request = {
            "mode": self.settings.mode, "provider_fingerprint": self.provider_fingerprint(),
            "prompt": prompt, "model": model,
            "size": size, "n": n, "negative_prompt": negative_prompt,
            "reference_images": references,
        }
        if effective_quality is not None:
            request["quality"] = effective_quality
        async with self.lock:
            task, created = self.store.reserve(
                request, idempotency_key, self.settings.max_images_per_day
            )
            if not created:
                result = public_task(task)
                result["reused_existing_task"] = True
                if result["status"] == "submitting":
                    result["message"] = "原任务仍在提交或提交结果未知；不要使用新 key 重复提交。"
                return result
            try:
                if self.settings.mode == "mock":
                    images = [mock_image(size, index) for index in range(n)]
                    self.save_images(task, images)
                    task.update(status="succeeded", message="模拟出图完成；没有调用真实 API。")
                else:
                    outcome = await self.provider.submit(request)
                    await self.apply_outcome(task, outcome)
            except asyncio.CancelledError:
                task.update(status="unknown", message="提交被中断；不要自动重新出图。")
                self.store.save(task)
                raise
            except ProviderError as error:
                task.update(status="unknown" if error.ambiguous else "failed", message=str(error))
            except Exception:
                task.update(status="unknown", message="任务处理异常；详细内容已隐藏，禁止自动重新提交。")
            self.store.save(task)
            return public_task(task)

    async def apply_outcome(self, task: dict[str, Any], outcome: dict[str, Any]) -> None:
        if outcome.get("provider_task_id"):
            provider_id = outcome["provider_task_id"]
            if len(provider_id) > 1024:
                raise ProviderError("上游任务 ID 过长；请检查映射。", ambiguous=True)
            task["provider_task_id"] = provider_id
        status = outcome["status"]
        if status == "succeeded":
            count = len(outcome.get("urls", [])) + len(outcome.get("base64", []))
            if count > task["request"]["n"]:
                raise ProviderError("上游返回的图片数量超过请求数量；请检查适配。", ambiguous=True)
            task["pending_artifacts"] = {
                "urls": outcome.get("urls", []), "base64": outcome.get("base64", [])
            }
            task.update(status="download_pending", message="上游已生成；正在下载图片。")
            self.store.save(task)
            await self.download_artifacts(task)
        elif status == "pending":
            task.update(status="pending", message="上游任务已提交；请稍后查询，勿再次出图。")
        else:
            task.update(status="failed", message=outcome["message"])

    async def download_artifacts(self, task: dict[str, Any]) -> None:
        try:
            artifacts = task["pending_artifacts"]
            images = [decode_image(value, self.settings.max_image_bytes)
                      for value in artifacts["base64"]]
            for url in artifacts["urls"]:
                images.append(await self.provider.download(url))
            self.save_images(task, images)
        except ProviderError as error:
            task.update(status="download_pending", message=str(error))
            return
        task.pop("pending_artifacts", None)
        task.update(status="succeeded", message="图片已保存到本地。")

    def save_images(self, task: dict[str, Any], images: list[bytes]) -> None:
        if not images:
            raise ProviderError("没有可保存的图片。")
        directory = self.store.root / task["task_id"]
        directory.mkdir(exist_ok=True)
        metadata = []
        for index, data in enumerate(images):
            if len(data) > self.settings.max_image_bytes:
                raise ProviderError("图片超过体积上限。")
            try:
                with Image.open(io.BytesIO(data)) as image:
                    if image.width * image.height > self.settings.max_image_pixels:
                        raise ProviderError("图片超过解码像素上限。")
                    if image.format not in {"PNG", "JPEG", "WEBP"}:
                        raise ProviderError("只接收 PNG、JPEG 和 WEBP 图片。")
                    image.load()
                    normalized = image.convert("RGBA" if "A" in image.getbands() else "RGB")
                    output = io.BytesIO()
                    normalized.save(output, format="PNG")
                    encoded = output.getvalue()
                    width, height = image.size
            except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
                raise ProviderError("上游返回的文件不是可安全解码的图片。") from None
            if len(encoded) > self.settings.max_image_bytes:
                raise ProviderError("规范化后的图片超过体积上限。")
            target = directory / f"image-{index + 1}.png"
            temporary = directory / f".{uuid.uuid4().hex}.tmp"
            temporary.write_bytes(encoded)
            temporary.replace(target)
            metadata.append({"index": index + 1, "path": str(target.resolve()),
                             "mime_type": "image/png", "width": width, "height": height,
                             "bytes": len(encoded)})
        task["images"] = metadata

    async def get_task(self, task_id: str) -> dict[str, Any]:
        self.validate_task_id(task_id)
        async with self.lock:
            task = self.store.get(task_id)
            if task["status"] in {"pending", "download_pending"} and (
                task["mode"] != self.settings.mode or
                task["request"].get("provider_fingerprint") != self.provider_fingerprint()
            ):
                raise ServiceError("服务适配配置已改变；请用原配置查询该任务。")
            if task["status"] == "download_pending":
                await self.download_artifacts(task)
                if (task["status"] == "download_pending" and task.get("provider_task_id")
                        and self.settings.provider.query_url):
                    try:
                        outcome = await self.provider.query(task["provider_task_id"])
                        await self.apply_outcome(task, outcome)
                    except ProviderError as error:
                        task["message"] = f"刷新图片地址未完成：{error}"
                self.store.save(task)
            elif task["status"] == "pending" and task.get("provider_task_id"):
                try:
                    if self.settings.mode != task["mode"]:
                        raise ProviderError("服务模式已改变；请用原配置查询该任务。")
                    outcome = await self.provider.query(task["provider_task_id"])
                    await self.apply_outcome(task, outcome)
                except ProviderError as error:
                    # Query failures do not turn a paid, submitted task into a new submission.
                    task["message"] = f"查询未完成：{error}"
                self.store.save(task)
            elif task["status"] == "submitting":
                task["message"] = "任务正在提交或进程曾中断；提交结果未知，请核查上游。"
            return public_task(task)

    @staticmethod
    def validate_task_id(task_id: str) -> None:
        if not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ServiceError("task_id 格式无效。")

    def read_image(self, task_id: str, index: int = 1, max_edge: int = 1024) -> bytes:
        self.validate_task_id(task_id)
        if not 64 <= max_edge <= 1536:
            raise ServiceError("max_edge 允许 64–1536。")
        task = self.store.get(task_id)
        if task["status"] != "succeeded" or not 1 <= index <= len(task["images"]):
            raise ServiceError("图片尚未完成，或 index 不存在。")
        path = Path(task["images"][index - 1]["path"]).resolve()
        if not path.is_relative_to(self.store.root):
            raise ServiceError("图片路径超出服务输出目录。")
        try:
            with Image.open(path) as image:
                if image.width * image.height > self.settings.max_image_pixels:
                    raise ServiceError("本地图片超出像素上限。")
                image.thumbnail((max_edge, max_edge))
                output = io.BytesIO()
                image.save(output, format="PNG")
                result = output.getvalue()
                if len(result) > 4 * 1024 * 1024:
                    raise ServiceError("图片预览超过 4 MiB；请降低 max_edge。")
                return result
        except (OSError, ValueError, Image.DecompressionBombError):
            raise ServiceError("本地图片无法读取。") from None

    def recent_tasks(self, limit: int = 10) -> list[dict[str, Any]]:
        if not 1 <= limit <= 50:
            raise ServiceError("limit 允许 1–50。")
        return [public_task(task) for task in self.store.recent(limit)]
