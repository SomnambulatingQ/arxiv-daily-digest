from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as digest  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
CACHE_FILE = ROOT / "data" / "translations.json"
RUNTIME_FILE = ROOT / "runtime" / "topic-npqcd.json"
PUSHPLUS_URL = "https://www.pushplus.plus/send"
BATCH_SIZE = 8

KEYWORDS = [
    r"\blattice\b",
    r"non-?perturbative",
    r"\bconfinement\b",
    r"chiral symmetry",
    r"chiral perturbation",
    r"\binstanton",
    r"\bsphaleron",
    r"qcd sum rule",
    r"light-?cone sum rule",
    r"dyson-?schwinger",
    r"bethe-?salpeter",
    r"hadron structure",
    r"hadron spectroscopy",
    r"\bhadronic\b",
    r"\bhadron\b",
    r"form factor",
    r"parton distribution",
    r"\bpdfs?\b",
    r"\bgpd",
    r"\btmd",
    r"quark-?gluon plasma",
    r"deconfinement",
    r"\bqgp\b",
    r"hadronization",
    r"glueball",
    r"tetraquark",
    r"pentaquark",
    r"quark mass",
    r"wilson loop",
    r"string tension",
    r"topological susceptibility",
    r"axial anomaly",
    r"chiral anomaly",
    r"\bchiral\b",
]
KEYWORD_PATTERN = re.compile("|".join(KEYWORDS), re.IGNORECASE)

SYSTEM_PROMPT = (
    "你是高能物理文献分类助手。你的任务只有一个：判断一篇论文是否属于"
    "“非微扰量子色动力学（non-perturbative QCD）”研究。"
    "只输出 JSON，不要解释。"
)

RUBRIC = """
判定标准（必须严格遵守）：
【算】满足以下任一且主题确实围绕 QCD/强相互作用：
- 格点 QCD 计算（强子谱、矩阵元、衰变常数、有限温度/密度相变、状态方程）
- 手征对称性自发破缺、手征微扰论（ChPT）
- 禁闭、瞬时子、拓扑荷、U(1)_A 反常
- QCD 求和规则、光锥求和规则
- Dyson-Schwinger 方程、Bethe-Salpeter 方程
- 强子结构（PDF/GPD/TMD 的非微扰计算或模型）、形状因子、强子谱、奇特强子（tetraquark/pentaquark/glueball）
- 夸克模型、势模型、非微扰重整化
- 明确以“非微扰 QCD”为主题的综述

【不算】
- 微扰 QCD 的高阶计算（截面、喷注、微扰系数），即使出现 form factor / hadron 字样
- 全息 QCD、AdS/QCD、规范/引力对偶
- 有效场论（HQET、NRQCD、SCET、ChPT 之外的 EFT 作为主要方法）
- 全局拟合得到的 PDF（现象学工作）
- 重离子碰撞唯象（流体力学、集体流、喷注淬火、HBT 关联），除非核心是格点 QCD 或第一性原理非微扰计算
- 弦论、宇宙学、引力、凝聚态等其他领域中出现 instanton/lattice/non-perturbative 字样的论文
- 只在摘要里顺带提到非微扰一词、主题无关的论文

注意：格点 QCD 与手征微扰论算；全息 QCD、EFT、全局拟合 PDF 不算。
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


def collect_candidates() -> list[dict[str, Any]]:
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
        lattice = "hep-lat" in paper["categories"]
        if terms or lattice:
            paper["_terms"] = terms
            paper["_lattice"] = lattice
            candidates.append(paper)
    date = digest.announcement_date_for(papers, feed_updated)
    return len(papers), candidates, date


def classify(client: Any, provider: str, model: str, papers: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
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
            index = item.get("index")
            paper = by_index.get(index)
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
    return (
        f"<p>官方公告日：{date}，共 {len(matches)} 篇与你的方向相关。</p>"
        + "".join(rows)
    )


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
    parser = argparse.ArgumentParser(description="Send the non-perturbative QCD digest")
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
    for paper in matches:
        print(f"  {paper['id']:<14} {paper['primary_category']:<12} {paper['title'][:70]}")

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

    title = f"【非微扰QCD】{date} · {len(matches)} 篇"
    content = build_content(matches, date)
    if arguments.dry_run or arguments.no_push:
        print("dry run, not sending")
        print(content[:1500])
        return 0
    send_pushplus(title, content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
