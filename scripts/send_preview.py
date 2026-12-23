from __future__ import annotations

import os
import sys

import requests

PUSHPLUS_URL = "https://www.pushplus.plus/send"


def main() -> int:
    token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    title = os.environ.get("PREVIEW_TITLE", "").strip()
    content = os.environ.get("PREVIEW_CONTENT", "").strip()
    if not token:
        print("PUSHPLUS_TOKEN is empty", file=sys.stderr)
        return 1
    if not title or not content:
        print("PREVIEW_TITLE and PREVIEW_CONTENT are required", file=sys.stderr)
        return 1

    payload = {
        "token": token,
        "title": title,
        "content": content,
        "template": "html",
    }
    topic = os.environ.get("PUSHPLUS_TOPIC", "").strip()
    if topic:
        payload["topic"] = topic

    response = requests.post(PUSHPLUS_URL, json=payload, timeout=(15, 45))
    print("http", response.status_code, response.text[:300])
    response.raise_for_status()
    result = response.json()
    print(f"code={result.get('code')} msg={result.get('msg', '')}")
    return 0 if str(result.get("code")) == "200" else 1


if __name__ == "__main__":
    raise SystemExit(main())
