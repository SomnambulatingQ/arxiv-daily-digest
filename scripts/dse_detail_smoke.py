"""One-off end-to-end test of the DSE detailed article path on a known paper."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import topic_digest as td  # noqa: E402
import run as digest  # noqa: E402

SOURCE_ID = "2612.31941"


def main() -> int:
    arx = digest.ArxivClient(digest.env_text("ARXIV_CONTACT"))
    xml_text = arx.get(digest.API_URL, params={"id_list": SOURCE_ID})
    meta = digest.parse_api_response(xml_text).get(SOURCE_ID)
    if not meta:
        raise SystemExit("paper not found from arXiv API")
    paper = {
        "id": SOURCE_ID + "v1",
        "base_id": SOURCE_ID,
        "title": meta["title"],
        "abstract": meta["abstract"],
        "authors": meta["authors"],
        "categories": meta["categories"],
        "primary_category": meta["primary_category"],
    }
    titles = td.load_chinese_titles()
    cn_title = titles.get(paper["id"], "")
    print("cn_title:", cn_title, flush=True)

    provider = digest.env_text("AI_PROVIDER", "openai-compatible")
    model = digest.env_text("AI_MODEL")
    client = digest.create_ai_client(digest.env_text("AI_API_KEY"), digest.env_text("AI_BASE_URL"))
    detail = td.build_detail(client, provider, model, paper, cn_title)
    print("one_liner:", detail.get("one_liner"), flush=True)
    print("paragraphs:", len(detail.get("paragraphs") or []), flush=True)
    print("symbols:", len(detail.get("symbols") or []), flush=True)
    print("background:", len(detail.get("background") or []), flush=True)

    content = td.build_content([{"paper": paper, "detail": detail, "cn_title": cn_title}], "2026-12-24")
    print("content chars:", len(content), flush=True)
    print("=====CONTENT_START=====", flush=True)
    print(content, flush=True)
    print("=====CONTENT_END=====", flush=True)
    td.send_pushplus("【DSE·详版测试】2612.31941", content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
