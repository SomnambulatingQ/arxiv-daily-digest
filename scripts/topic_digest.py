from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as digest  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
CACHE_FILE = ROOT / "data" / "translations.json"
RUNTIME_FILE = ROOT / "runtime" / "topic-dse.json"
PUSHPLUS_URL = "https://www.pushplus.plus/send"
BATCH_SIZE = 8
TOPIC_TITLE = "【DSE】"

KEYWORDS = [
    r"\bdyson\b",
    r"schwinger-?\s*dyson",
    r"bethe-?\s*salpeter",
    r"gap equation",
    r"mass function",
    r"quark condensate",
    r"quark propagator",
    r"gluon propagator",
    r"ghost propagator",
    r"\bpropagator",
    r"three-?gluon vertex",
    r"quark-?gluon vertex",
    r"ghost-?gluon vertex",
    r"\bvertex function",
    r"rainbow-?ladder",
    r"\b2pi\b",
    r"functional renormalization",
    r"dynamical chiral symmetry breaking",
    r"\bdcsb\b",
    r"chiral symmetry breaking",
    r"constituent quark",
    r"nambu-?jona-?lasinio",
    r"\bnjl\b",
    r"form factor",
    r"parton distribution",
    r"distribution amplitude",
    r"\bpdfs?\b",
    r"\bgpd",
    r"\btmd",
    r"\bpion\b",
    r"\bkaon\b",
    r"\bdiquark",
    r"\bfaddeev",
    r"bound state",
    r"confinement",
    r"non-?perturbative",
]
KEYWORD_PATTERN = re.compile("|".join(KEYWORDS), re.IGNORECASE)

SYSTEM_PROMPT = (
    "你是高能物理文献分类助手。你的任务只有一个：判断一篇论文"
    "是否与 Dyson-Schwinger 方程（DSE）方向的 QCD 研究直接相关。"
    "只输出 JSON，不要解释。"
)

RUBRIC = """
判定标准（必须严格遵守）：
【算】研究对象是 QCD / 强子 / 夸克-胶子自由度，且满足以下任一：
- 使用 Dyson-Schwinger 方程、Bethe-Salpeter 方程（含 rainbow-ladder 等截断）研究 QCD
- 使用连续场论功能方法：2PI/nPI 有效作用量、功能重整化群（FRG）、Nambu-Jona-Lasinio/PNJL 等模型作为 DSE 的近似
- 研究夸克/胶子/鬼场传播子、质量函数、顶点函数（quark-gluon、ghost-gluon、three-gluon vertex）
- 动力学手征对称性破缺（DCSB）、禁闭的红外机制、传播子的红外行为
- 用上述连续场论方法计算强子束缚态、形状因子、PDF/GPD/TMD、分布振幅、衰变常数
- 有限温度/密度下的 QCD 相图与相变，使用 DSE/FRG 等方法
- 格点 QCD 对传播子、顶点、DCSB 的研究（与 DSE 直接对话的主题）
- 明确以 DSE / 连续场论方法为主题的综述

【不算】
- 只有格点强子谱/谱学计算，不涉及传播子、顶点或 DCSB
- 微扰 QCD 高阶计算、有效场论（HQET/NRQCD/SCET）、全息 QCD、AdS/QCD
- 全局拟合的 PDF、重离子碰撞唯象（流体力学、集体流、喷注淬火）
- 夸克模型、袋模型等唯象模型（除非明确以 DSE 为出发点）
- 强场 QED 的 Schwinger 效应/机制、Schwinger boson、Schwinger-Keldysh 形式、二维 Schwinger 模型
- 只在参考文献或摘要里顺带提到 DSE，主题与之无关的论文

注意：关键词里出现 "Schwinger" 但实际是 Schwinger 效应/boson/模型的，一律不算。
"""


def load_chinese_titles() -> dict[str, str]:
    if not CACHE_FILE.exists():
        return {}
    try:
        cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    items = cache.get("items")
    if not isinstance(items, dict):
        return {}
    titles: dict[str, str] = {}
    for record in items.values():
        if not isinstance(record, dict):
            continue
        paper_id = record.get("paper_id")
        result = record.get("result")
        if isinstance(paper_id, str) and isinstance(result, dict):
            title = result.get("cn_title")
            if isinstance(title, str) and title.strip():
                titles[paper_id] = title.strip()
    return titles


def collect_candidates() -> tuple[int, list[dict[str, Any]], str]:
    categories = digest.parse_categories(digest.env_text("CATS"))
    announce_types = digest.parse_announce_types(digest.env_text("ANNOUNCE_TYPES", "new,cross"))
    contact = digest.env_text("ARXIV_CONTACT")
    if not contact:
        raise ValueError("ARXIV_CONTACT is required")

    client = digest.ArxivClient(contact)
    feed_url = digest.FEED_BASE + "+".join(categories)
    feed_updated, papers = digest.parse_feed(client.get(feed_url), announce_types)
    papers = [
        paper
        for paper in papers
        if any(digest.category_matches(category, paper["categories"]) for category in categories)
    ]

    candidates: list[dict[str, Any]] = []
    for paper in papers:
        text = f"{paper['title']} {paper['abstract']}"
        terms = sorted({match.group(0).lower() for match in KEYWORD_PATTERN.finditer(text)})
        if terms:
            paper["_terms"] = terms
            candidates.append(paper)
    date = digest.announcement_date_for(papers, feed_updated)
    return len(papers), candidates, date


def classify(
    client: Any, provider: str, model: str, papers: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    verdicts: dict[str, dict[str, Any]] = {}
    for start in range(0, len(papers), BATCH_SIZE):
        chunk = papers[start : start + BATCH_SIZE]
        blocks = []
        for index, paper in enumerate(chunk, 1):
            abstract = paper["abstract"][:900]
            blocks.append(
                f'<paper index="{index}" id="{paper["id"]}">\n'
                f"标题: {paper['title']}\n"
                f"分类: {', '.join(paper['categories'])}\n"
                f"摘要: {abstract}\n"
                f"</paper>"
            )
        user_prompt = (
            RUBRIC
            + "\n请逐条判断下面的论文，返回 JSON："
            + '{"results":[{"index":1,"relevant":true/false,"reason":"不超过25字的中文理由"}]}'
            + "\n\n"
            + "\n\n".join(blocks)
        )
        arguments: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "max_tokens": 1500,
        }
        if provider.lower() == "deepseek":
            arguments["extra_body"] = {"thinking": {"type": "disabled"}}

        response = client.chat.completions.create(**arguments)
        content = response.choices[0].message.content
        if not content:
            print(f"warning: empty classification response for batch {start}", file=sys.stderr)
            continue
        parsed = digest.parse_model_json(content)
        results = parsed.get("results")
        if not isinstance(results, list):
            print(f"warning: malformed batch {start}", file=sys.stderr)
            continue
        by_index = {index: paper for index, paper in enumerate(chunk, 1)}
        for item in results:
            if not isinstance(item, dict):
                continue
            paper = by_index.get(item.get("index"))
            if paper is None:
                continue
            verdicts[paper["id"]] = {
                "relevant": bool(item.get("relevant")),
                "reason": str(item.get("reason", "")).strip(),
            }
        print(
            f"  batch {start // BATCH_SIZE + 1}: "
            f"{sum(1 for paper in chunk if verdicts.get(paper['id'], {}).get('relevant'))} relevant "
            f"of {len(chunk)}",
            flush=True,
        )
    return verdicts


def build_content(matches: list[dict[str, Any]], date: str) -> str:
    rows = []
    for paper in matches:
        title = paper.get("cn_title") or paper["title"]
        reason = paper.get("reason") or ""
        link = f"https://arxiv.org/abs/{paper['id']}"
        rows.append(
            '<p style="margin:14px 0;line-height:1.5;">'
            f'<a href="{link}" style="font-weight:600;text-decoration:none;">{title}</a>'
            f'<br><span style="color:#666;font-size:14px;">'
            f"{paper['id']} · {paper['primary_category']} · {reason}</span></p>"
        )
    return f"<p>官方公告日：{date}，命中 {len(matches)} 篇。</p>" + "".join(rows)


def send_pushplus(title: str, content: str) -> None:
    token = digest.env_text("PUSHPLUS_TOKEN")
    if not token:
        raise ValueError("PUSHPLUS_TOKEN is empty")
    payload: dict[str, Any] = {
        "token": token,
        "title": title,
        "content": content,
        "template": "html",
    }
    topic = digest.env_text("PUSHPLUS_TOPIC")
    if topic:
        payload["topic"] = topic
    response = requests.post(PUSHPLUS_URL, json=payload, timeout=(15, 45))
    response.raise_for_status()
    result = response.json()
    if str(result.get("code")) != "200":
        raise RuntimeError(f"PushPlus rejected: {result}")
    print(f"PushPlus accepted: code={result.get('code')} msg={result.get('msg', '')}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Send the DSE digest")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-push", action="store_true")
    arguments = parser.parse_args()

    total, candidates, date = collect_candidates()
    print(f"batch={total} candidates={len(candidates)} date={date}", flush=True)
    if not candidates:
        print("no candidates; nothing to send")
        return 0

    api_key = digest.env_text("AI_API_KEY")
    if not api_key:
        raise ValueError("AI_API_KEY is empty")
    provider = digest.env_text("AI_PROVIDER", "openai-compatible")
    model = digest.env_text("AI_MODEL")
    if not model:
        raise ValueError("AI_MODEL is required")
    client = digest.create_ai_client(api_key, digest.env_text("AI_BASE_URL"))

    verdicts = classify(client, provider, model, candidates)
    titles = load_chinese_titles()

    matches = []
    for paper in candidates:
        verdict = verdicts.get(paper["id"])
        if not verdict or not verdict["relevant"]:
            continue
        matches.append(
            {
                "id": paper["id"],
                "title": paper["title"],
                "cn_title": titles.get(paper["id"], ""),
                "primary_category": paper["primary_category"],
                "reason": verdict["reason"],
                "terms": paper["_terms"],
            }
        )

    print(f"relevant={len(matches)}/{len(candidates)}", flush=True)
    print("=== all verdicts ===", flush=True)
    for paper in candidates:
        verdict = verdicts.get(paper["id"], {"relevant": None, "reason": "no verdict"})
        mark = "OK " if verdict.get("relevant") else "no "
        print(
            f"  {mark}{paper['id']:<14} {paper['primary_category']:<12} "
            f"{paper['title'][:66]} | {verdict.get('reason', '')}",
            flush=True,
        )

    RUNTIME_FILE.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME_FILE.write_text(
        json.dumps(
            {"date": date, "total": total, "candidates": len(candidates), "matches": matches},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    if not matches:
        print("nothing relevant today; no push")
        return 0

    title = f"{TOPIC_TITLE}{date} · {len(matches)} 篇"
    content = build_content(matches, date)
    if arguments.dry_run or arguments.no_push:
        print("dry run, not sending")
        print(content[:1500])
        return 0
    send_pushplus(title, content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
