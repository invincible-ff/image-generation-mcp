from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field


class ResponseMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Paths are dot-separated; '*' expands an array. First nonempty path wins.
    task_id_paths: list[str] = Field(default_factory=list)
    status_paths: list[str] = Field(default_factory=list)
    image_url_paths: list[str] = Field(default_factory=lambda: ["data.*.url"])
    image_base64_paths: list[str] = Field(default_factory=lambda: ["data.*.b64_json"])
    failure_paths: list[str] = Field(default_factory=lambda: ["error"])
    success_flag_paths: list[str] = Field(default_factory=list)
    success_values: list[str] = Field(default_factory=lambda: ["succeeded", "success", "completed"])
    failure_values: list[str] = Field(default_factory=lambda: ["failed", "failure", "error", "cancelled"])


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    compatibility: Literal["custom", "openai-images"] = "custom"
    submit_url: str = ""
    models_url: str = ""
    query_url: str = ""
    query_method: Literal["GET", "POST"] = "POST"
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    api_key_env: str = "IMAGE_API_KEY"
    required_request_fields: list[str] = Field(default_factory=list)
    submit_body: dict[str, Any] = Field(default_factory=lambda: {
        "model": "{{model}}", "prompt": "{{prompt}}", "size": "{{size}}", "n": "{{n}}"
    })
    query_body: dict[str, Any] = Field(default_factory=lambda: {
        "task_id": "{{provider_task_id}}"
    })
    response: ResponseMapping = Field(default_factory=ResponseMapping)
    # Explicit allowlist for download CDNs; never inferred from arbitrary tool inputs.
    image_download_hosts: list[str] = Field(default_factory=list)
    trust_provider_image_hosts: bool = False
    allow_private_hosts: bool = False


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["mock", "http"] = "mock"
    models: list[str] = Field(min_length=1, default_factory=lambda: ["mock-image-v1"])
    allowed_sizes: list[str] = Field(min_length=1, default_factory=lambda: [
        "1024x1024", "1024x1536", "1536x1024"
    ])
    auto_configured: bool = False
    default_quality: Literal["low", "medium", "high", "auto"] = "low"
    output_dir: str = "output"
    max_images_per_call: int = Field(default=2, ge=1, le=4)
    max_images_per_day: int = Field(default=20, ge=1, le=1000)
    quota_utc_offset_hours: int = Field(default=8, ge=-12, le=14)
    request_timeout_seconds: int = Field(default=90, ge=1, le=300)
    max_json_bytes: int = Field(default=32 * 1024 * 1024, ge=1024, le=64 * 1024 * 1024)
    max_image_bytes: int = Field(default=15 * 1024 * 1024, ge=1024, le=32 * 1024 * 1024)
    max_image_pixels: int = Field(default=16_000_000, ge=1, le=32_000_000)
    provider: ProviderConfig = Field(default_factory=ProviderConfig)

    def readiness(self) -> list[str]:
        if self.mode == "mock":
            return []
        missing = []
        if self.auto_configured and not os.environ.get("IMAGE_API_URL", "").strip():
            missing.append("IMAGE_API_URL")
        if not self.provider.submit_url:
            missing.append("provider.submit_url / IMAGE_API_URL")
        if self.provider.response.task_id_paths and not self.provider.query_url:
            missing.append("provider.query_url / IMAGE_QUERY_URL")
        if not self.models or any(not model.strip() for model in self.models):
            missing.append("models / IMAGE_MODEL")
        if not os.environ.get(self.provider.api_key_env, "").strip():
            missing.append(self.provider.api_key_env)
        for field in self.provider.required_request_fields:
            value: Any = self.provider.submit_body
            for part in field.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if value is None or value == "":
                missing.append(f"provider.submit_body.{field}")
        return missing


ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def expand_environment(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: expand_environment(item) for key, item in value.items()}
    if isinstance(value, list):
        return [expand_environment(item) for item in value]
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if any(secret in name.upper() for secret in ("API_KEY", "SECRET", "TOKEN")):
                raise ValueError("Secrets cannot be interpolated into config; use api_key_env.")
            return os.environ.get(name, "")
        return ENV_PATTERN.sub(replace, value)
    return value


def normalize_image_endpoint(value: str) -> tuple[str, str]:
    """Accept a host, a /v1 base URL or a complete Images endpoint. Never guess extra hosts."""
    if not value.strip():
        return "", ""
    try:
        parts = urlsplit(value.strip())
        _ = parts.port
    except ValueError:
        raise ValueError("API URL 格式无效。") from None
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ValueError("自动配置需要不含凭据、query 或 fragment 的 HTTPS URL。")
    path = parts.path.rstrip("/")
    if path.endswith("/images/generations"):
        base_path = path[:-len("/images/generations")]
    elif path.endswith(("/chat/completions", "/responses", "/models", "/images/edits")):
        raise ValueError("请填写基础 URL 或图片生成地址，不要填写其他 API 的地址。")
    else:
        base_path = path or "/v1"
    origin = (parts.scheme, parts.netloc)
    return (
        urlunsplit((*origin, base_path + "/images/generations", "", "")),
        urlunsplit((*origin, base_path + "/models", "", "")),
    )


def load_settings(config_path: Path, env_file: Path | None = None) -> Settings:
    config_path = config_path.resolve()
    # Clients need only an absolute config path; .env is discovered next to it.
    env_path = env_file.resolve() if env_file is not None else config_path.parent / ".env"
    load_dotenv(env_path, override=False, encoding="utf-8-sig")
    # Legacy environment names remain accepted when the generic field is absent.
    aliases = {
        "IMAGE_API_KEY": "JDCLOUD_API_KEY", "IMAGE_API_URL": "JDCLOUD_IMAGE_API_URL",
        "IMAGE_MODEL": "JDCLOUD_IMAGE_MODEL", "IMAGE_QUERY_URL": "JDCLOUD_IMAGE_QUERY_URL",
        "IMAGE_API_ID": "JDCLOUD_IMAGE_API_ID",
    }
    for current, legacy in aliases.items():
        if current not in os.environ and legacy in os.environ:
            os.environ[current] = os.environ[legacy]
    raw = expand_environment(json.loads(config_path.read_text(encoding="utf-8-sig")))
    if raw.get("mode") == "auto":
        raw["mode"] = "http"
        raw["auto_configured"] = True
        raw["models"] = [os.environ.get("IMAGE_MODEL", "").strip()]
        provider = raw.setdefault("provider", {})
        provider["compatibility"] = "openai-images"
        provider.setdefault("trust_provider_image_hosts", True)
        endpoint, models_url = normalize_image_endpoint(
            os.environ.get("IMAGE_API_URL", "")
        )
        provider["submit_url"] = endpoint
        provider["models_url"] = models_url
        provider.setdefault("submit_body", {
            "model": "{{model}}", "prompt": "{{prompt}}", "size": "{{size}}",
            "n": "{{n}}", "quality": "{{quality}}",
        })
    elif raw.get("provider", {}).get("compatibility") == "openai-images":
        provider = raw["provider"]
        endpoint, models_url = normalize_image_endpoint(provider.get("submit_url", ""))
        provider["submit_url"] = endpoint
        provider.setdefault("models_url", models_url)
    settings = Settings.model_validate(raw)
    output = Path(settings.output_dir)
    if not output.is_absolute():
        output = config_path.parent / output
    settings.output_dir = str(output.resolve())
    return settings
