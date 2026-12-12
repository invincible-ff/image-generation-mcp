"""An actual MCP stdio client: always uses mock mode; never calls a paid API."""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]


def structured(result):
    if result.isError:
        raise RuntimeError("MCP tool returned an error")
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(next(content.text for content in result.content if content.type == "text"))


async def main(config_path: Path):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "image_generation_mcp", "--config", str(config_path)],
        cwd=str(ROOT),
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            assert names == sorted([
                "get_image_service_info", "check_image_connection", "generate_image", "get_image_task",
                "read_generated_image", "list_image_tasks",
            ])
            info = structured(await session.call_tool("get_image_service_info"))
            assert info["mode"] == "mock" and info["ready"]
            connection = structured(await session.call_tool("check_image_connection"))
            assert not connection["checked"] and not connection["generation_request_sent"]
            task = structured(await session.call_tool("generate_image", {
                "prompt": "MCP stdio smoke test; this is only a placeholder image.",
                "idempotency_key": "smoke-stdio-demo-v2", "size": "1024x1024", "n": 1,
            }))
            assert task["status"] == "succeeded"
            again = structured(await session.call_tool("generate_image", {
                "prompt": "MCP stdio smoke test; this is only a placeholder image.",
                "idempotency_key": "smoke-stdio-demo-v2", "size": "1024x1024", "n": 1,
            }))
            assert again["task_id"] == task["task_id"]
            queried = structured(await session.call_tool("get_image_task", {
                "task_id": task["task_id"],
            }))
            assert queried["status"] == "succeeded"
            image_result = await session.call_tool("read_generated_image", {
                "task_id": task["task_id"], "max_edge": 512,
            })
            assert not image_result.isError
            images = [part for part in image_result.content if part.type == "image"]
            assert len(images) == 1 and images[0].mimeType == "image/png"
            assert base64.b64decode(images[0].data).startswith(b"\x89PNG")
            recent = structured(await session.call_tool("list_image_tasks", {"limit": 5}))
            assert any(item["task_id"] == task["task_id"] for item in recent["tasks"])
            print(json.dumps({"passed": True, "transport": "stdio", "mode": "mock",
                              "tools": names, "task_id": task["task_id"],
                              "image": task["images"][0]["path"]}, ensure_ascii=False))


if __name__ == "__main__":
    # Each run has isolated mock storage: no collisions with migrated tasks or daily quotas.
    with tempfile.TemporaryDirectory(prefix="image-generation-smoke-") as directory:
        temporary = Path(directory).resolve()
        config = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8-sig"))
        config["mode"] = "mock"
        config["output_dir"] = str(temporary / "images")
        config_path = temporary / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        asyncio.run(main(config_path))
