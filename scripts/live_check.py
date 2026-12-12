"""Read-only by default. --generate-one explicitly makes at most one idempotent paid request."""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


def structured(result):
    if result.isError:
        # The server already redacts tool errors; do not print protocol contents here.
        raise RuntimeError("MCP tool error; inspect the saved task using list_image_tasks")
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(next(part.text for part in result.content if part.type == "text"))


async def run(generate_one: bool):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "image_generation_mcp", "--config", str(ROOT / "config.json"),
              "--env-file", str(ROOT / ".env")],
        cwd=str(ROOT),
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            info = structured(await session.call_tool("get_image_service_info"))
            connection = structured(await session.call_tool("check_image_connection"))
            summary = {"transport": "stdio", "mode": info["mode"],
                       "auto_configured": info["auto_configured"], "ready": info["ready"],
                       "models": info["models"], "endpoint": info["resolved_submit_endpoint"],
                       "connection": connection, "generation_requested": generate_one}
            if generate_one:
                if (not info["ready"] or info["mode"] != "http"
                        or not connection.get("target_model_listed")):
                    summary["generation_skipped"] = True
                    summary["passed"] = False
                else:
                    signature = hashlib.sha256(
                        (info["models"][0] + "|" + info["resolved_submit_endpoint"]).encode()
                    ).hexdigest()[:16]
                    task = structured(await session.call_tool("generate_image", {
                        "prompt": "A single simple blue square centered on a white background. "
                                  "Minimal flat geometric test image. No text, no letters.",
                        "idempotency_key": f"live-connection-{signature}-v1",
                        "size": "1024x1024", "quality": "low", "n": 1,
                    }))
                    summary["task"] = task
                    if task["status"] == "succeeded":
                        image = await session.call_tool("read_generated_image", {
                            "task_id": task["task_id"], "max_edge": 512,
                        })
                        images = [part for part in image.content if part.type == "image"]
                        summary["image_content_verified"] = (
                            not image.isError and len(images) == 1
                            and base64.b64decode(images[0].data).startswith(b"\x89PNG")
                        )
                        summary["passed"] = summary["image_content_verified"]
                    else:
                        # Never loop/retry a generation. A pending task can be queried separately.
                        summary["passed"] = False
            else:
                summary["passed"] = bool(info["ready"] and connection.get("target_model_listed"))
            output = ROOT / ("output/live-generation-check.json" if generate_one
                             else "output/live-connection-check.json")
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
            print(json.dumps(summary, ensure_ascii=False))
            return summary


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Check the actual MCP connection")
    parser.add_argument("--generate-one", action="store_true",
                        help="Generate one 1024x1024 low-quality test image; may incur an API charge")
    arguments = parser.parse_args()
    try:
        result = asyncio.run(run(arguments.generate_one))
    except Exception as error:
        print(json.dumps({"passed": False, "client_error_type": type(error).__name__,
                          "notice": "No automatic generation retry. Inspect existing tasks."}))
        raise SystemExit(1) from None
    raise SystemExit(0 if result["passed"] else 2)
