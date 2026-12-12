from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from image_generation_mcp.provider import (
    HttpProvider, ProviderError, decode_image, mock_image, render_template, validate_network_url,
    validate_url_syntax, values_at,
)
from image_generation_mcp.server import redact
from image_generation_mcp.service import ImageService, ServiceError
from image_generation_mcp.settings import Settings, expand_environment, load_settings
from image_generation_mcp.store import StoreError


@pytest.fixture
def settings(tmp_path):
    return Settings(output_dir=str(tmp_path / "output"), models=["mock-image-v1"],
                    allowed_sizes=["256x256"], max_images_per_call=2)


@pytest.fixture
async def service(settings):
    def no_network(_: httpx.Request):
        pytest.fail("Mock mode unexpectedly attempted a network request")
    client = httpx.AsyncClient(transport=httpx.MockTransport(no_network))
    instance = ImageService(settings, client)
    yield instance
    await instance.close()


def http_settings(tmp_path, *, query=False, urls=False):
    return Settings(
        mode="http", models=["test-model"], allowed_sizes=["256x256"],
        output_dir=str(tmp_path / "output"),
        provider={
            "submit_url": "https://api.example.com/submit",
            "query_url": "https://api.example.com/query" if query else "",
            "allow_private_hosts": True,  # Test transport only, never enable in production.
            "image_download_hosts": ["cdn.example.com"],
            "response": {
                "task_id_paths": ["result.result.genTaskId"] if query else [],
                "status_paths": ["result.result.taskStatus"],
                "image_url_paths": ["result.result.taskResults.*.url"] if urls else [],
                "image_base64_paths": [] if urls else ["data.*.b64_json"],
                "failure_paths": ["error", "result.result.error"],
                "success_flag_paths": ["result.result.success"],
                "success_values": ["4"], "failure_values": ["2"],
            },
        },
    )


async def test_mock_flow_and_no_secrets(service, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "NEVER-EXPOSE-THIS")
    task = await service.generate("test prompt", "test-1", size="256x256")
    assert task["status"] == "succeeded"
    assert task["mode"] == "mock"
    assert "request" not in task and "pending_artifacts" not in task
    assert len(task["images"]) == 1
    assert Path(task["images"][0]["path"]).is_file()
    assert service.read_image(task["task_id"]).startswith(b"\x89PNG")
    assert (await service.get_task(task["task_id"]))["status"] == "succeeded"
    assert service.recent_tasks()[0]["task_id"] == task["task_id"]
    assert "NEVER-EXPOSE-THIS" not in json.dumps(service.info())


async def test_idempotency_and_conflict(service):
    first = await service.generate("prompt", "stable-key", size="256x256")
    second = await service.generate("prompt", "stable-key", size="256x256")
    assert second["task_id"] == first["task_id"]
    assert second["reused_existing_task"] is True
    with pytest.raises(StoreError, match="不同"):
        await service.generate("changed", "stable-key", size="256x256")


async def test_persistence_across_restart(settings):
    first = ImageService(settings)
    task = await first.generate("prompt", "restart-key", size="256x256")
    await first.close()
    second = ImageService(settings)
    try:
        restored = await second.get_task(task["task_id"])
        assert restored["status"] == "succeeded"
        assert second.read_image(task["task_id"]).startswith(b"\x89PNG")
    finally:
        await second.close()


async def test_daily_quota(service):
    service.settings.max_images_per_day = 1
    await service.generate("one", "quota-1", size="256x256")
    with pytest.raises(StoreError, match="额度"):
        await service.generate("two", "quota-2", size="256x256")
    assert len(service.recent_tasks()) == 1


@pytest.mark.parametrize("kwargs", [
    {"prompt": ""}, {"prompt": " "}, {"prompt": "x" * 8001},
    {"idempotency_key": "../key"}, {"idempotency_key": ""},
    {"n": 0}, {"n": 3}, {"model": "not-allowed"}, {"size": "999x999"},
    {"negative_prompt": "x" * 4001}, {"reference_images": ["https://x"] * 5},
])
async def test_request_validation(service, kwargs):
    arguments = {"prompt": "prompt", "idempotency_key": "valid", "size": "256x256", **kwargs}
    with pytest.raises(ServiceError):
        await service.generate(**arguments)
    assert service.recent_tasks() == []


@pytest.mark.parametrize("url", [
    "http://example.com/a.png", "https://127.0.0.1/x", "https://169.254.169.254/x",
    "https://localhost/x", "https://user:pass@example.com/x", "file:///etc/passwd",
    "https://example.com/x#fragment", "https://[::1]/x",
])
def test_private_or_unsafe_urls_rejected(url):
    with pytest.raises(ProviderError):
        validate_url_syntax(url)


async def test_dns_private_address_rejected(monkeypatch):
    import asyncio
    loop = asyncio.get_running_loop()
    async def addresses(*_, **__):
        return [(2, 1, 6, "", ("10.0.0.1", 443))]
    monkeypatch.setattr(loop, "getaddrinfo", addresses)
    with pytest.raises(ProviderError, match="私有"):
        await validate_network_url("https://public-name.example.com/image")


def test_mapping_and_typed_template():
    assert values_at({"data": [{"url": "a"}, {"url": "b"}]}, "data.*.url") == ["a", "b"]
    assert values_at({"data": [{"id": 0}]}, "$.data.0.id") == [0]
    rendered = render_template({"n": "{{n}}", "refs": "{{reference_images}}",
                                "prompt": "{{prompt}}"},
                               {"n": 2, "reference_images": [], "prompt": 'quote " {{n}}'})
    assert rendered == {"n": 2, "refs": [], "prompt": 'quote " {{n}}'}
    with pytest.raises(ProviderError):
        render_template("{{unknown}}", {})


async def test_synchronous_http_and_local_idempotency(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    calls = []
    image = base64.b64encode(mock_image("256x256", 0)).decode()
    def handle(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer test-secret"
        body = json.loads(request.content)
        assert body["model"] == "test-model" and body["n"] == 1
        return httpx.Response(200, json={"data": [{"b64_json": image}]})
    instance = ImageService(http_settings(tmp_path),
                            httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        task = await instance.generate("prompt", "sync", size="256x256")
        again = await instance.generate("prompt", "sync", size="256x256")
        assert task["status"] == "succeeded" and len(calls) == 1
        assert again["task_id"] == task["task_id"]
    finally:
        await instance.close()


async def test_async_query_download_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    calls = []
    def handle(request):
        calls.append(str(request.url))
        if request.url.path == "/submit":
            return httpx.Response(200, json={"result": {"result": {"genTaskId": "upstream-1"}}})
        if request.url.path == "/query":
            assert request.headers["authorization"] == "Bearer test-secret"
            return httpx.Response(200, json={"result": {"result": {
                "taskStatus": 4, "success": True, "error": None,
                "taskResults": [{"url": "https://cdn.example.com/image.png"}],
            }}})
        assert request.url.host == "cdn.example.com"
        assert "authorization" not in request.headers
        assert "x-jdcloud-request-id" not in request.headers
        return httpx.Response(200, content=mock_image("256x256", 0))
    settings = http_settings(tmp_path, query=True, urls=True)
    first = ImageService(settings, httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    task = await first.generate("prompt", "async", size="256x256")
    assert task["status"] == "pending" and task["provider_task_id"] == "upstream-1"
    await first.close()
    second = ImageService(settings, httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        completed = await second.get_task(task["task_id"])
        assert completed["status"] == "succeeded"
        assert len(completed["images"]) == 1
        assert calls.count("https://api.example.com/submit") == 1
    finally:
        await second.close()


async def test_http_error_redaction_and_no_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(503, text="Bearer test-secret malicious raw error")
    instance = ImageService(http_settings(tmp_path),
                            httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        task = await instance.generate("prompt", "timeout-key", size="256x256")
        assert task["status"] == "unknown"
        assert "test-secret" not in json.dumps(task)
        assert "malicious" not in json.dumps(task)
        await instance.generate("prompt", "timeout-key", size="256x256")
        await instance.get_task(task["task_id"])
        assert len(calls) == 1
    finally:
        await instance.close()


async def test_transport_timeout_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    def handle(request):
        raise httpx.ReadTimeout("test-secret", request=request)
    instance = ImageService(http_settings(tmp_path),
                            httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        task = await instance.generate("prompt", "net-timeout", size="256x256")
        assert task["status"] == "unknown"
        assert "test-secret" not in task["message"]
    finally:
        await instance.close()


async def test_failed_download_retried_without_generation(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    calls = []
    downloads = 0
    def handle(request):
        nonlocal downloads
        calls.append(request.url.path)
        if request.url.path == "/submit":
            return httpx.Response(200, json={"result": {"result": {
                "taskResults": [{"url": "https://cdn.example.com/image.png"}]
            }}})
        downloads += 1
        if downloads == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=mock_image("256x256", 0))
    instance = ImageService(http_settings(tmp_path, urls=True),
                            httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        task = await instance.generate("prompt", "download-retry", size="256x256")
        assert task["status"] == "download_pending"
        assert "pending_artifacts" not in task
        completed = await instance.get_task(task["task_id"])
        assert completed["status"] == "succeeded"
        assert calls.count("/submit") == 1 and downloads == 2
    finally:
        await instance.close()


async def test_missing_key_blocks_before_submission(tmp_path, monkeypatch):
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    instance = ImageService(http_settings(tmp_path))
    try:
        assert not instance.info()["ready"]
        with pytest.raises(ServiceError, match="配置"):
            await instance.generate("prompt", "missing", size="256x256")
        assert instance.recent_tasks() == []
    finally:
        await instance.close()


async def test_image_download_allowlist_and_invalid_bytes(tmp_path):
    instance = ImageService(http_settings(tmp_path, urls=True))
    try:
        with pytest.raises(ProviderError, match="允许列表"):
            await instance.provider.download("https://unexpected.example.com/image.png")
        with pytest.raises(ProviderError, match="图片"):
            instance.save_images({"task_id": "a" * 32}, [b"not an image"])
    finally:
        await instance.close()


async def test_changed_adapter_cannot_poll_existing_task(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    def handle(request):
        return httpx.Response(200, json={"result": {"result": {"genTaskId": "existing"}}})
    settings = http_settings(tmp_path, query=True)
    instance = ImageService(settings, httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        task = await instance.generate("prompt", "adapter", size="256x256")
        settings.provider.query_url = "https://different.example.com/query"
        with pytest.raises(ServiceError, match="配置已改变"):
            await instance.get_task(task["task_id"])
    finally:
        await instance.close()


async def test_image_read_rejects_arbitrary_paths(service, tmp_path):
    task = await service.generate("prompt", "path-check", size="256x256")
    stored = service.store.get(task["task_id"])
    stored["images"][0]["path"] = str(tmp_path / "outside.png")
    service.store.save(stored)
    with pytest.raises(ServiceError, match="超出"):
        service.read_image(task["task_id"])
    with pytest.raises(ServiceError):
        await service.get_task("../outside")


async def test_empty_error_and_partial_async_images(tmp_path):
    settings = http_settings(tmp_path, query=True, urls=True)
    client = httpx.AsyncClient()
    provider = HttpProvider(settings, client)
    pending = provider.parse({"error": {}, "result": {"result": {
        "genTaskId": "task", "taskStatus": 1, "success": True,
        "taskResults": [{"url": "https://cdn.example.com/partial.png"}],
    }}}, submitted=False)
    assert pending["status"] == "pending"
    failure = provider.parse({"result": {"result": {"success": False}}}, submitted=False)
    assert failure["status"] == "failed"
    await client.aclose()


def test_base64_validation():
    with pytest.raises(ProviderError):
        decode_image("not base64!", 1024)
    with pytest.raises(ProviderError):
        decode_image("A" * 2048, 8)
    with pytest.raises(ProviderError):
        decode_image("data:text/plain;base64,AAAA", 1024)


def test_config_env_loading_and_relative_output(tmp_path, monkeypatch):
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.setenv("IMAGE_API_KEY", "temporary")
    monkeypatch.setenv("IMAGE_MODEL", "temporary")
    monkeypatch.delenv("IMAGE_API_KEY")
    monkeypatch.delenv("IMAGE_MODEL")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"mode": "mock", "models": ["${IMAGE_MODEL}"],
                                  "output_dir": "images"}), encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text("IMAGE_API_KEY=local-test-key\nIMAGE_MODEL=env-model\n",
                   encoding="utf-8")
    settings = load_settings(config, env)
    assert settings.models == ["env-model"]
    assert settings.output_dir == str((tmp_path / "images").resolve())
    assert redact({"nested": ["local-test-key"]}, settings) == {"nested": ["[REDACTED]"]}
    # dotenv intentionally mutates process environment; keep this test isolated.
    monkeypatch.delenv("IMAGE_API_KEY")
    monkeypatch.delenv("IMAGE_MODEL")


def test_secret_interpolation_forbidden(monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    with pytest.raises(ValueError, match="Secrets"):
        expand_environment({"body": "${IMAGE_API_KEY}"})


def test_joycreator_profile_requires_api_id(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    monkeypatch.setenv("IMAGE_MODEL", "chosen-model")
    monkeypatch.delenv("IMAGE_API_ID", raising=False)
    root = Path(__file__).resolve().parents[1]
    settings = load_settings(root / "profiles/joycreator-seedream.example.json")
    assert "provider.submit_body.apiId" in settings.readiness()
    monkeypatch.setenv("IMAGE_API_ID", "confirmed-id")
    assert load_settings(root / "profiles/joycreator-seedream.example.json").readiness() == []


async def test_database_idempotency_shared_by_two_servers(settings):
    one = ImageService(settings)
    two = ImageService(settings)
    try:
        results = await __import__("asyncio").gather(
            one.generate("shared", "cross-server-key", size="256x256"),
            two.generate("shared", "cross-server-key", size="256x256"),
        )
        assert results[0]["task_id"] == results[1]["task_id"]
        assert len(one.recent_tasks()) == 1
    finally:
        await one.close()
        await two.close()


async def test_mock_references_never_use_network(service, monkeypatch):
    async def unexpected(*_, **__):
        pytest.fail("Mock mode must not perform DNS or HTTP requests")
    monkeypatch.setattr("image_generation_mcp.service.validate_network_url", unexpected)
    task = await service.generate("ref", "mock-ref", size="256x256",
                                  reference_images=["https://public.example.com/ref.png"])
    assert task["status"] == "succeeded"


async def test_json_response_size_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    settings = http_settings(tmp_path)
    settings.max_json_bytes = 1024
    def handle(request):
        return httpx.Response(200, text='{"data":"' + "x" * 2048 + '"}')
    instance = ImageService(settings, httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        result = await instance.generate("bounded", "large-json", size="256x256")
        assert result["status"] == "unknown"
        assert "体积" in result["message"]
    finally:
        await instance.close()


async def test_redirect_is_not_followed_or_given_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    calls = []
    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://evil.example.com/secret"})
    instance = ImageService(http_settings(tmp_path),
                            httpx.AsyncClient(transport=httpx.MockTransport(handle),
                                              follow_redirects=False))
    try:
        task = await instance.generate("redirect", "redirect", size="256x256")
        assert task["status"] == "unknown"
        assert calls == ["https://api.example.com/submit"]
    finally:
        await instance.close()


async def test_unsupported_parameters_fail_before_paid_request(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    instance = ImageService(http_settings(tmp_path))
    try:
        with pytest.raises(ServiceError, match="negative_prompt"):
            await instance.generate("prompt", "unsupported", size="256x256",
                                    negative_prompt="avoid text")
        assert instance.recent_tasks() == []
    finally:
        await instance.close()


async def test_download_host_allowlist_can_be_fixed_after_submission(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    calls = []
    def handle(request):
        calls.append(request.url.path)
        if request.url.path == "/submit":
            return httpx.Response(200, json={"result": {"result": {
                "taskResults": [{"url": "https://cdn.example.com/image.png"}]
            }}})
        return httpx.Response(200, content=mock_image("256x256", 0))
    settings = http_settings(tmp_path, urls=True)
    settings.provider.image_download_hosts = []
    instance = ImageService(settings, httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        task = await instance.generate("allowlist", "allowlist-fix", size="256x256")
        assert task["status"] == "download_pending"
        settings.provider.image_download_hosts = ["cdn.example.com"]
        completed = await instance.get_task(task["task_id"])
        assert completed["status"] == "succeeded"
        assert calls.count("/submit") == 1
    finally:
        await instance.close()


@pytest.mark.parametrize("base, endpoint, models_url", [
    ("https://api.example.com/v1", "https://api.example.com/v1/images/generations", "https://api.example.com/v1/models"),
    ("https://api.example.com/v1/", "https://api.example.com/v1/images/generations", "https://api.example.com/v1/models"),
    ("https://api.example.com", "https://api.example.com/v1/images/generations", "https://api.example.com/v1/models"),
    ("https://api.example.com/v1/images/generations", "https://api.example.com/v1/images/generations", "https://api.example.com/v1/models"),
])
def test_auto_endpoint_normalization(base, endpoint, models_url):
    from image_generation_mcp.settings import normalize_image_endpoint
    assert normalize_image_endpoint(base) == (endpoint, models_url)


@pytest.mark.parametrize("url", [
    "http://api.example.com/v1", "https://user:secret@api.example.com/v1",
    "https://api.example.com/v1?api_key=secret", "https://api.example.com/v1#secret",
    "https://api.example.com/v1/chat/completions", "https://api.example.com/v1/responses",
])
def test_auto_endpoint_rejects_unsafe_or_wrong_api(url):
    from image_generation_mcp.settings import normalize_image_endpoint
    with pytest.raises(ValueError):
        normalize_image_endpoint(url)


def test_three_fields_auto_connect_and_implicit_dotenv(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(os, "environ", dict(os.environ))
    for name in ("IMAGE_API_KEY", "IMAGE_API_URL", "IMAGE_MODEL"):
        os.environ.pop(name, None)
    config = tmp_path / "config.json"
    config.write_text('{"mode":"auto"}', encoding="utf-8")
    (tmp_path / ".env").write_text(
        "IMAGE_API_KEY=private-test-key\n"
        "IMAGE_API_URL=https://api.example.com/v1\n"
        "IMAGE_MODEL=gpt-image-2\n", encoding="utf-8"
    )
    settings = load_settings(config)
    assert settings.mode == "http" and settings.auto_configured
    assert settings.models == ["gpt-image-2"]
    assert settings.provider.submit_url == "https://api.example.com/v1/images/generations"
    assert settings.provider.models_url == "https://api.example.com/v1/models"
    assert settings.provider.trust_provider_image_hosts
    assert settings.readiness() == []


def test_auto_missing_fields_is_not_a_fake_ready_mock(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(os, "environ", dict(os.environ))
    for name in ("IMAGE_API_KEY", "IMAGE_API_URL", "IMAGE_MODEL"):
        os.environ.pop(name, None)
    config = tmp_path / "config.json"
    config.write_text('{"mode":"auto"}', encoding="utf-8")
    settings = load_settings(config)
    assert settings.mode == "http"
    assert "IMAGE_API_KEY" in settings.readiness()
    assert "IMAGE_API_URL" in settings.readiness()
    assert "models / IMAGE_MODEL" in settings.readiness()


async def test_auto_low_quality_and_connection_probe_do_not_create_extra_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    monkeypatch.setenv("IMAGE_API_URL", "https://api.example.com/v1")
    monkeypatch.setenv("IMAGE_MODEL", "gpt-image-2")
    config = tmp_path / "config.json"
    config.write_text('{"mode":"auto", "allowed_sizes":["256x256"]}', encoding="utf-8")
    settings = load_settings(config)
    settings.provider.allow_private_hosts = True
    calls = []
    encoded = base64.b64encode(mock_image("256x256", 0)).decode()
    def handle(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "gpt-image-2"}, {"id": "other-model"}]})
        body = json.loads(request.content)
        assert body["quality"] == "low" and body["n"] == 1
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})
    instance = ImageService(settings, httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        connection = await instance.check_connection()
        assert connection["target_model_listed"] and not connection["generation_request_sent"]
        assert instance.recent_tasks() == []
        assert "other-model" not in json.dumps(connection)
        task = await instance.generate("prompt", "auto-low", size="256x256")
        assert task["status"] == "succeeded"
        assert calls == [("GET", "/v1/models"), ("POST", "/v1/images/generations")]
    finally:
        await instance.close()


async def test_mock_connection_probe_never_uses_network(service):
    result = await service.check_connection()
    assert not result["checked"] and not result["generation_request_sent"]


async def test_auto_cdn_download_does_not_send_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGE_API_KEY", "test-secret")
    settings = http_settings(tmp_path, urls=True)
    settings.provider.image_download_hosts = []
    settings.provider.trust_provider_image_hosts = True
    def handle(request):
        assert "authorization" not in request.headers
        return httpx.Response(200, content=mock_image("256x256", 0))
    instance = ImageService(settings, httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        data = await instance.provider.download("https://new-provider-cdn.example.com/image.png")
        assert data.startswith(b"\x89PNG")
    finally:
        await instance.close()
