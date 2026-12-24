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
- 使用连续场论功能方法：2PI/nPI 有效作用量、功能重整化群（FRG）、Nambu-Jona-Lasinio/PNJL 等模型
- 研究夸克/胶子/鬼场传播子、质量函数、顶点函数（quark-gluon、ghost-gluon、three-gluon vertex）
- 动力学手征对称性破缺（DCSB）、禁闭的红外机制、胶子凝聚/夸克凝聚
- 用非微扰方法（连续场论、张量网络、哈密顿量方法、有效模型）计算强子束缚态、形状因子、PDF/GPD/TMD、分布振幅、衰变常数
- 有限温度/密度下的 QCD 相变与相图（非微扰方法）
- 明确以 DSE / 连续场论方法为主题的综述

【不算】
- 格点 QCD 的研究（包括格点传播子、顶点、DCSB、强子谱），除非论文以 DSE/连续场论方法为主，或与 DSE 结果直接对比
- 微扰 QCD 高阶计算；基于微扰演化的 PDF 拟合与全局分析
- 有效场论（HQET/NRQCD/SCET）、全息 QCD、AdS/QCD
- 重离子碰撞唯象（流体力学、集体流、喷注淬火、HBT 关联）
- 夸克模型、袋模型等唯象模型（除非明确以 DSE 为出发点）
- 强场 QED 的 Schwinger 效应/机制、Schwinger boson、Schwinger-Keldysh 形式、二维 Schwinger 模型
- 弦论、宇宙学、引力、凝聚态等其他领域中出现相关字样的论文
- 只在参考文献或摘要里顺带提到 DSE、主题与之无关的论文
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


DETAIL_SYSTEM = "你是高能物理文献编辑，写中文论文解读，口语但准确。只输出 JSON。"

DSE_CSS = """<style>
.dse-inline { display:inline-block; vertical-align:baseline; }
.dse-inline > summary { display:inline-block; cursor:pointer; list-style:none; color:#2459a6; font-weight:700; text-decoration:underline dotted; }
.dse-inline > summary::-webkit-details-marker { display:none; }
.dse-inline[open] > summary::before { content:""; position:fixed; left:0; top:0; right:0; bottom:0; z-index:99998; background:rgba(0,0,0,.30); }
.dse-overlay { position:fixed; left:50%; top:45%; transform:translate(-50%,-50%); width:82%; max-width:320px; z-index:99999; background:#ffffff; color:#111111; border-radius:14px; padding:16px 18px; box-shadow:0 10px 50px rgba(0,0,0,.45); font-size:15px; line-height:1.7; text-align:left; }
.dse-fold { margin:16px 0; padding:2px 14px; border:1px solid #d8e2f0; border-radius:8px; background:#f7faff; }
.dse-fold > summary { font-weight:700; color:#2459a6; font-size:16px; padding:8px 0; cursor:pointer; list-style:none; }
.dse-fold > summary::-webkit-details-marker { display:none; }
.dse-fold p { font-size:14px; line-height:1.9; margin:6px 0; }
</style>"""

P_STYLE = 'style="font-size:16px;line-height:1.9;margin:10px 0;word-break:normal;"'


def esc(value: Any) -> str:
    import html

    return html.escape(str(value or ""), quote=True)


def build_detail(
    client: Any, provider: str, model: str, paper: dict[str, Any], cn_title: str
) -> dict[str, Any]:
    user = (
        "下面是一篇 arXiv 论文：\n"
        f"标题: {paper['title']}\n"
        f"分类: {', '.join(paper['categories'])}\n"
        f"摘要:\n{paper['abstract']}\n\n"
        "请写一份给做 DSE / 非微扰 QCD 的同行看的「详解」，简体中文、稍微口语、严谨、不要编造。返回 JSON：\n"
        '{"one_liner": "一句话（≤45字）说这篇做了什么/发现了什么",\n'
        ' "paragraphs": ["…","…","…"],\n'
        ' "symbols": [{"symbol": "C_BS", "meaning": "…"}],\n'
        ' "background": ["…"]}\n'
        "要求：\n"
        "- paragraphs 写 3–4 段，每段 60–130 字：先讲在问什么（问题/背景），再讲怎么做，然后讲看到的结果，最后讲意义或局限。像跟同事讲话，别用“该文”。\n"
        "- symbols：列 3–8 条正文里出现的符号、缩写或术语，symbol 用纯文本写法（如 C_BS、χ_BS、DSE），meaning ≤40 字。\n"
        "- background：2–4 条这个方向的基础知识/名词解释（每条 ≤80 字），不要重复符号小抄。\n"
        "- 只用纯文本和普通 Unicode 符号，不要用 Markdown，不要用 LaTeX 的 $ 或反斜杠。\n"
        "- 所有数字、结论必须来自上面的摘要；没有的不要补。"
    )
    arguments: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": DETAIL_SYSTEM},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
        "max_tokens": 2000,
    }
    if provider.lower() == "deepseek":
        arguments["extra_body"] = {"thinking": {"type": "disabled"}}
    response = client.chat.completions.create(**arguments)
    content = response.choices[0].message.content
    if not content:
        raise ValueError("empty detail response")
    data = digest.parse_model_json(content)
    if not isinstance(data, dict):
        raise ValueError("detail response is not a JSON object")
    return data


def _popup(symbol: str, meaning: str) -> str:
    return (
        f'<details class="dse-inline"><summary>{esc(symbol)}</summary>'
        '<div class="dse-overlay">'
        f'<p style="margin:0 0 4px;"><b>{esc(symbol)}</b></p>'
        f'<p style="margin:0;">{esc(meaning)}</p>'
        "</div></details>"
    )


def _paragraph_with_popups(text: str, symbols: list[Any], used: set[str]) -> str:
    candidates: list[tuple[int, str, str]] = []
    for item in symbols or []:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol", "")).strip()
        meaning = str(item.get("meaning", "")).strip()
        if not sym or sym in used:
            continue
        idx = text.find(sym)
        if idx < 0:
            continue
        candidates.append((idx, sym, meaning))
    candidates.sort(key=lambda x: (x[0], -len(x[1])))
    chosen: list[tuple[int, str, str]] = []
    pos = 0
    for idx, sym, meaning in candidates:
        if idx < pos:
            continue
        chosen.append((idx, sym, meaning))
        pos = idx + len(sym)
    if not chosen:
        return esc(text)
    out: list[str] = []
    pos = 0
    for idx, sym, meaning in chosen:
        out.append(esc(text[pos:idx]))
        out.append(_popup(sym, meaning))
        used.add(sym)
        pos = idx + len(sym)
    out.append(esc(text[pos:]))
    return "".join(out)


def render_article(paper: dict[str, Any], detail: dict[str, Any], cn_title: str, date: str) -> str:
    pid = paper["id"]
    out: list[str] = []
    out.append(
        f'<p style="color:#888;font-size:13px;margin:0 0 6px;">{esc(date)} · {esc(paper["primary_category"])} · arXiv:{esc(pid)}</p>'
    )
    out.append(
        f'<p style="font-size:19px;font-weight:700;line-height:1.45;margin:0 0 4px;"><a href="https://arxiv.org/abs/{esc(pid)}" style="color:#2459a6;text-decoration:none;">{esc(cn_title or paper["title"])}</a></p>'
    )
    authors = paper.get("authors") or []
    if authors:
        author_text = ", ".join(str(a) for a in authors[:8])
        if len(authors) > 8:
            author_text += " et al."
        out.append(f'<p style="color:#666;font-size:13px;margin:0 0 12px;">{esc(author_text)}</p>')

    one = str(detail.get("one_liner", "") or "").strip()
    if one:
        out.append(
            f'<p style="font-size:15px;line-height:1.9;margin:10px 0;padding:8px 12px;background:#eef4fd;border-radius:8px;"><b>一句话</b>：{esc(one)}</p>'
        )
    symbols = detail.get("symbols") or []
    if symbols:
        out.append(
            '<p style="color:#999;font-size:12px;margin:0 0 10px;">（蓝色点下划线的符号可以点，会弹出解释）</p>'
        )

    used: set[str] = set()
    paragraphs = [str(p).strip() for p in (detail.get("paragraphs") or []) if str(p).strip()]
    for i, para in enumerate(paragraphs):
        out.append(f"<p {P_STYLE}>{_paragraph_with_popups(para, symbols, used)}</p>")

    rows = []
    for item in symbols:
        if isinstance(item, dict) and item.get("symbol"):
            rows.append(f'{esc(item.get("symbol"))}：{esc(item.get("meaning", ""))}')
    if rows:
        out.append(
            '<details class="dse-fold"><summary>▸ 符号小抄（点开）</summary>'
            f'<p>{"<br>".join(rows)}</p></details>'
        )
    background = [str(x).strip() for x in (detail.get("background") or []) if str(x).strip()]
    if background:
        out.append(
            '<details class="dse-fold"><summary>▸ 背景知识（点开）</summary>'
            + "".join(f"<p>{esc(x)}</p>" for x in background)
            + "</details>"
        )
    out.append(
        f'<p style="text-align:center;margin:16px 0 0;"><a href="https://arxiv.org/abs/{esc(pid)}" style="color:#2459a6;">→ 看原文 arXiv:{esc(pid)}</a></p>'
    )
    return "\n".join(out)


def build_content(matches: list[dict[str, Any]], date: str) -> str:
    parts: list[str] = [DSE_CSS]
    for i, match in enumerate(matches):
        if i > 0:
            parts.append('<p style="text-align:center;color:#bbbbbb;margin:26px 0 8px;">· · ·</p>')
        parts.append(
            render_article(
                match["paper"],
                match["detail"],
                match.get("cn_title", ""),
                date,
            )
        )
    return "\n".join(parts)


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

    matched = [p for p in candidates if verdicts.get(p["id"], {}).get("relevant")]
    print(f"relevant={len(matched)}/{len(candidates)}", flush=True)
    print("=== all verdicts ===", flush=True)
    for paper in candidates:
        verdict = verdicts.get(paper["id"], {"relevant": None, "reason": "no verdict"})
        mark = "OK " if verdict.get("relevant") else "no "
        print(
            f"  {mark}{paper['id']:<14} {paper['primary_category']:<12} "
            f"{paper['title'][:66]} | {verdict.get('reason', '')}",
            flush=True,
        )

    if not matched:
        RUNTIME_FILE.parent.mkdir(parents=True, exist_ok=True)
        RUNTIME_FILE.write_text(
            json.dumps(
                {"date": date, "total": total, "candidates": len(candidates), "matches": []},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print("nothing relevant today; no push")
        return 0

    try:
        digest.enrich_metadata(digest.ArxivClient(digest.env_text("ARXIV_CONTACT")), matched)
    except Exception as exc:  # noqa: BLE001
        print(f"warning: metadata enrich failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    details: list[dict[str, Any]] = []
    for paper in matched:
        print(f"detail for {paper['id']}", flush=True)
        try:
            detail = build_detail(client, provider, model, paper, titles.get(paper["id"], ""))
        except Exception as exc:  # noqa: BLE001
            print(
                f"warning: detail failed for {paper['id']}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            detail = {
                "one_liner": verdicts.get(paper["id"], {}).get("reason", ""),
                "paragraphs": [],
                "symbols": [],
                "background": [],
            }
        details.append(detail)
        print("  one_liner:", str(detail.get("one_liner", ""))[:80], flush=True)

    entries = [
        {"paper": paper, "detail": detail, "cn_title": titles.get(paper["id"], "")}
        for paper, detail in zip(matched, details)
    ]

    RUNTIME_FILE.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME_FILE.write_text(
        json.dumps(
            {
                "date": date,
                "total": total,
                "candidates": len(candidates),
                "matches": [
                    {
                        "id": paper["id"],
                        "cn_title": titles.get(paper["id"], ""),
                        "primary_category": paper["primary_category"],
                        "reason": verdicts[paper["id"]].get("reason", ""),
                    }
                    for paper in matched
                ],
                "details": details,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    content = build_content(entries, date)
    print("content chars:", len(content), flush=True)
    if len(content) >= 20000:
        for detail in details:
            detail["background"] = []
        content = build_content(entries, date)
        print("trimmed background ->", len(content), flush=True)
    if len(content) >= 20000:
        for detail in details:
            detail["symbols"] = []
        content = build_content(entries, date)
        print("trimmed symbols ->", len(content), flush=True)
    while len(entries) > 1 and len(content) >= 20000:
        entries.pop()
        details.pop()
        matched.pop()
        content = build_content(entries, date)
        print("dropped last article ->", len(entries), len(content), flush=True)
    if len(content) >= 20000:
        raise RuntimeError(f"content too long for PushPlus: {len(content)}")

    title = f"{TOPIC_TITLE}{date} · {len(matched)} 篇"
    if arguments.dry_run or arguments.no_push:
        print("dry run, not sending")
        print(content[:1500])
        return 0
    send_pushplus(title, content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
