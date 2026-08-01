from __future__ import annotations

import argparse
import json

from app.agent import get_agent_service
from app.config import get_settings
from app.db import init_db, session_scope
from app.rag import RAGService
from app.seed import seed_database


def main() -> None:
    parser = argparse.ArgumentParser(description="IoT Sentinel Agent 命令行")
    parser.add_argument("message", help="例如：device_002 温度一直升高，帮我分析")
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()

    init_db()
    with session_scope() as db:
        seed_database(db)
        RAGService(get_settings()).ensure_index(db)

    result = get_agent_service().diagnose(args.message, args.session_id)
    if args.as_json:
        print(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2))
    else:
        print(format_report(result.model_dump(mode="json")))


def format_report(result: dict) -> str:
    lines = [
        f"诊断结果：{result['summary']}",
        f"严重程度：{result['severity']}",
        f"运行模式：{result['mode']}",
        "",
        "证据：",
        *[f"- {item}" for item in result["evidence"]],
        "",
        "可能原因：",
        *[f"{index}. {item}" for index, item in enumerate(result["possible_causes"], 1)],
        "",
        "排查建议：",
        *[f"{index}. {item}" for index, item in enumerate(result["suggestions"], 1)],
        "",
        "工具调用：",
        *[
            f"- {item['step']}. {item['tool']}({item['arguments']})"
            for item in result["tool_trace"]
        ],
    ]
    if result["approval_requests"]:
        lines.extend(["", "待人工审批："])
        lines.extend(
            f"- {item['action']} / {item['device_id']} / 风险 {item['risk_level']}"
            for item in result["approval_requests"]
        )
    return "\n".join(lines)


if __name__ == "__main__":
    main()
