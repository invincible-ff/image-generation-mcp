from __future__ import annotations

import asyncio
import base64
import binascii
import io
import ipaddress
import json
import os
import re
import socket
import uuid
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from PIL import Image, ImageDraw

from .settings import Settings


class ProviderError(Exception):
    """Only deliberately safe text can cross the MCP boundary."""

    def __init__(self, message: str, *, ambiguous: bool = False):
        super().__init__(message)
        self.ambiguous = ambiguous


def values_at(data: Any, path: str) -> list[Any]:
    nodes = [data]
    for part in path.removeprefix("$.").split("."):
        next_nodes = []
        for node in nodes:
            if part == "*" and isinstance(node, list):
                next_nodes.extend(node)
            elif isinstance(node, dict) and part in node:
                next_nodes.append(node[part])
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                next_nodes.append(node[int(part)])
        nodes = next_nodes
    return [node for node in nodes if node is not None and node != ""]


def first_values(data: Any, paths: list[str]) -> list[Any]:
    for path in paths:
        values = values_at(data, path)
        if values:
            return values
    return []


PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")


def render_template(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: render_template(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [render_template(item, context) for item in value]
    if isinstance(value, str):
        match = PLACEHOLDER.fullmatch(value)
        if match:
            if match.group(1) not in context:
                raise ProviderError("请求模板包含未知变量；请检查配置。")
            return context[match.group(1)]
        def replace(match: re.Match[str]) -> str:
            if match.group(1) not in context:
                raise ProviderError("请求模板包含未知变量；请检查配置。")
            return str(context[match.group(1)])
        return PLACEHOLDER.sub(replace, value)
    return value


def validate_url_syntax(url: str, *, allow_private: bool = False) -> str:
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        raise ProviderError("URL 格式无效。") from None
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise ProviderError("URL 必须有主机名，且不可嵌入账号或密码。")
    if parts.fragment:
        raise ProviderError("URL 不可包含 fragment。")
    if parts.scheme != "https" and not (allow_private and parts.scheme == "http"):
        raise ProviderError("真实 API 和图片地址必须使用 HTTPS。")
    if not allow_private:
        try:
            address = ipaddress.ip_address(parts.hostname)
        except ValueError:
            if parts.hostname.lower() in {"localhost", "localhost.localdomain"}:
                raise ProviderError("禁止访问本机或私有网络。") from None
        else:
            if not address.is_global:
                raise ProviderError("禁止访问本机或私有网络。")
    return parts.hostname.lower()


async def validate_network_url(url: str, *, allow_private: bool = False) -> str:
    host = validate_url_syntax(url, allow_private=allow_private)
    if not allow_private:
        try:
            addresses = await asyncio.get_running_loop().getaddrinfo(
                host, urlsplit(url).port or 443, type=socket.SOCK_STREAM
            )
        except OSError:
            raise ProviderError("无法解析上游主机名。") from None
        if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
            raise ProviderError("禁止访问解析到私有网络的主机。")
    return host


def decode_image(encoded: str, limit: int) -> bytes:
    if encoded.startswith("data:"):
        header, separator, encoded = encoded.partition(",")
        if not separator or not header.startswith("data:image/") or ";base64" not in header:
            raise ProviderError("上游返回的 data URI 不是 base64 图片。")
    if len(encoded) > ((limit + 2) // 3) * 4:
        raise ProviderError("上游图片超过配置的体积上限。")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ProviderError("上游图片 base64 格式错误。") from None
    if len(data) > limit:
        raise ProviderError("上游图片超过配置的体积上限。")
    return data


def mock_image(size: str, index: int) -> bytes:
    width, height = map(int, size.split("x"))
    image = Image.new("RGB", (width, height), (27, 38, 59))
    draw = ImageDraw.Draw(image)
    draw.rectangle((width // 8, height // 8, width * 7 // 8, height * 7 // 8),
                   outline=(91, 192, 190), width=8)
    draw.text((width // 8 + 30, height // 8 + 35),
              f"MOCK MODE / IMAGE {index + 1}\n\nNo provider request. No API charge.\n\n{size}",
              fill=(255, 255, 255), font_size=30)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class HttpProvider:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.settings = settings
        self.config = settings.provider
        self.client = client

    async def request_json(self, url: str, body: dict[str, Any], method: str) -> dict[str, Any]:
        try:
            async with asyncio.timeout(self.settings.request_timeout_seconds):
                return await self._request_json(url, body, method)
        except TimeoutError:
            raise ProviderError("上游请求超过总时间限制；不自动重试提交。", ambiguous=True) from None

    async def _request_json(self, url: str, body: dict[str, Any], method: str) -> dict[str, Any]:
        await validate_network_url(url, allow_private=self.config.allow_private_hosts)
        key = os.environ.get(self.config.api_key_env, "").strip()
        if not key:
            raise ProviderError("尚未配置 API Key；未发送请求。")
        header = f"{self.config.auth_scheme} {key}".strip()
        headers = {self.config.auth_header: header, "Accept": "application/json",
                   "x-jdcloud-request-id": str(uuid.uuid4())}
        arguments = {"params": body} if method == "GET" else {"json": body}
        try:
            async with self.client.stream(method, url, headers=headers, **arguments) as response:
                if response.status_code >= 300:
                    ambiguous = response.status_code >= 500 or 300 <= response.status_code < 400
                    raise ProviderError(
                        f"上游 HTTP {response.status_code}；原始响应已隐藏。", ambiguous=ambiguous
                    )
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > self.settings.max_json_bytes:
                        raise ProviderError("上游 JSON 超过体积上限。", ambiguous=True)
        except httpx.HTTPError:
            # Retrying a paid POST after a timeout can create a duplicate charge.
            raise ProviderError("上游网络请求失败或超时；不自动重试提交。", ambiguous=True) from None
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ProviderError("上游未返回有效 JSON；原始响应已隐藏。", ambiguous=True) from None
        if not isinstance(result, dict):
            raise ProviderError("上游 JSON 应为对象；请检查接口适配。", ambiguous=True)
        return result

    def parse(self, data: dict[str, Any], *, submitted: bool) -> dict[str, Any]:
        mapping = self.config.response
        ids = first_values(data, mapping.task_id_paths)
        statuses = first_values(data, mapping.status_paths)
        status = str(statuses[0]).lower() if statuses else ""
        failures = first_values(data, mapping.failure_paths)
        success_flags = [flag for path in mapping.success_flag_paths for flag in values_at(data, path)]
        if any(failures) or any(flag is False for flag in success_flags) or status in mapping.failure_values:
            return {"status": "failed", "message": "上游报告任务失败；详细内容已隐藏。"}
        urls = first_values(data, mapping.image_url_paths)
        encoded = first_values(data, mapping.image_base64_paths)
        if (urls or encoded) and (not statuses or status in mapping.success_values):
            if not all(isinstance(value, str) for value in urls + encoded):
                raise ProviderError("图片响应映射不是字符串；请修改 response 配置。", ambiguous=True)
            return {"status": "succeeded", "urls": urls, "base64": encoded,
                    "provider_task_id": str(ids[0]) if ids else None}
        if status in mapping.success_values:
            raise ProviderError("上游任务已完成但未找到图片；请检查图片字段映射。", ambiguous=True)
        if ids or not submitted:
            return {"status": "pending", "provider_task_id": str(ids[0]) if ids else None}
        raise ProviderError("未识别图片或任务 ID；请检查 response 字段映射。", ambiguous=True)

    async def check_connection(self, model: str) -> dict[str, Any]:
        """Read-only model listing: never sends a generation POST or reveals a model list."""
        if not self.config.models_url:
            return {"checked": False, "reason": "当前自定义接口未配置 models_url。"}
        try:
            async with asyncio.timeout(min(20, self.settings.request_timeout_seconds)):
                data = await self.request_json(self.config.models_url, {}, "GET")
        except (ProviderError, TimeoutError) as error:
            return {"checked": True, "reachable": False,
                    "message": str(error) if isinstance(error, ProviderError) else "只读检查超时。",
                    "generation_request_sent": False}
        items = data.get("data")
        if not isinstance(items, list):
            return {"checked": True, "reachable": True, "model_list_recognized": False,
                    "generation_request_sent": False}
        found = any(isinstance(item, dict) and item.get("id") == model for item in items)
        return {"checked": True, "reachable": True, "model_list_recognized": True,
                "target_model_listed": found, "generation_request_sent": False,
                "message": "认证成功且模型在列表中；这不是实际出图验证。" if found else
                           "认证成功，但模型未出现在列表中；不据此判定绝对不可用。"}

    async def submit(self, request: dict[str, Any]) -> dict[str, Any]:
        context = {**request, "negative_prompt": request["negative_prompt"] or ""}
        body = render_template(self.config.submit_body, context)
        data = await self.request_json(self.config.submit_url, body, "POST")
        return self.parse(data, submitted=True)

    async def query(self, task_id: str) -> dict[str, Any]:
        if not self.config.query_url:
            raise ProviderError("已提交上游任务，但 query_url 尚未配置；未重新提交。")
        context = {"provider_task_id": task_id}
        url = render_template(self.config.query_url, {"provider_task_id": quote(task_id, safe="")})
        body = render_template(self.config.query_body, context)
        data = await self.request_json(url, body, self.config.query_method)
        return self.parse(data, submitted=False)

    async def download(self, url: str) -> bytes:
        try:
            async with asyncio.timeout(self.settings.request_timeout_seconds):
                return await self._download(url)
        except TimeoutError:
            raise ProviderError("图片下载超过总时间限制；查询原任务可重试，不会重新出图。") from None

    async def _download(self, url: str) -> bytes:
        # Authorization is deliberately NOT attached to image/CDN requests.
        if url.startswith("data:"):
            return decode_image(url, self.settings.max_image_bytes)
        host = validate_url_syntax(url, allow_private=self.config.allow_private_hosts)
        allowed = {item.lower() for item in self.config.image_download_hosts}
        allowed.add(urlsplit(self.config.submit_url).hostname)
        if host not in allowed and not self.config.trust_provider_image_hosts:
            raise ProviderError("图片下载主机不在允许列表；请配置 image_download_hosts。")
        await validate_network_url(url, allow_private=self.config.allow_private_hosts)
        try:
            async with self.client.stream("GET", url) as response:
                if response.status_code >= 300:
                    raise ProviderError(f"图片下载 HTTP {response.status_code}；不会跟随重定向。")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > self.settings.max_image_bytes:
                        raise ProviderError("图片下载超过体积上限。")
                return bytes(data)
        except httpx.HTTPError:
            raise ProviderError("图片下载失败或超时；可查询原任务重试下载，不会重新出图。") from None
