from __future__ import annotations

import argparse
import html
import os
import sys

import requests


PUSHPLUS_URL = "https://www.pushplus.plus/send"


def env_text(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a PushPlus failure alert")
    parser.add_argument("--workflow", required=True)
    parser.add_argument("--run-url", required=True)
    arguments = parser.parse_args()

    token = env_text("PUSHPLUS_TOKEN")
    if not token:
        print("PUSHPLUS_TOKEN is empty; skipping the failure alert")
        return 0

    content = (
        f"<p>{html.escape(arguments.workflow)} 本次运行失败，"
        "当天的日报可能没有生成或没有推送。</p>"
        f"<p><a href=\"{html.escape(arguments.run_url, quote=True)}\">"
        "打开 Actions 运行日志</a></p>"
    )
    payload: dict[str, str] = {
        "token": token,
        "title": f"[失败] {arguments.workflow}",
        "content": content,
        "template": "html",
    }
    topic = env_text("PUSHPLUS_TOPIC")
    if topic:
        payload["topic"] = topic

    try:
        response = requests.post(PUSHPLUS_URL, json=payload, timeout=(15, 45))
        response.raise_for_status()
        result = response.json()
        print(
            "failure alert sent: "
            f"code={result.get('code')} msg={result.get('msg', '')}"
        )
    except Exception as exc:  # noqa: BLE001
        # An alert that fails must not hide the original job failure.
        print(
            f"failure alert could not be sent: {type(exc).__name__}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
