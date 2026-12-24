from __future__ import annotations

import argparse
import html
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as digest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CACHE_FILE = ROOT / "data" / "translations.json"
PUSHPLUS_URL = "https://www.pushplus.plus/send"
BASE_URL = "https://somnambulatingq.github.io/arxiv-daily-digest/"


def load_cn_titles() -> dict[str, str]:
    if not CACHE_FILE.exists():
        return {}
    try:
        cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    titles: dict[str, str] = {}
    for record in (cache.get("items") or {}).values():
        if not isinstance(record, dict):
            continue
        pid = record.get("paper_id")
        result = record.get("result")
        if isinstance(pid, str) and isinstance(result, dict):
            title = result.get("cn_title")
            if isinstance(title, str) and title.strip():
                titles[pid] = title.strip()
    return titles


def call_json(client: Any, provider: str, model: str, system: str, user: str, max_tokens: int = 1600) -> dict[str, Any]:
    args: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.3,
        "max_tokens": max_tokens,
    }
    if provider.lower() == "deepseek":
        args["extra_body"] = {"thinking": {"type": "disabled"}}
    response = client.chat.completions.create(**args)
    content = response.choices[0].message.content
    if not content:
        raise ValueError("empty model response")
    return digest.parse_model_json(content)


def build_overview(client: Any, provider: str, model: str, papers: list[dict[str, Any]], date: str) -> dict[str, Any]:
    lines = []
    for i, p in enumerate(papers, 1):
        lines.append(
            f'[{i}] {p["id"]} | {p["primary_category"]} | {p["title"]}\n摘要: {p["abstract"]}'
        )
    counts = defaultdict(int)
    for p in papers:
        counts[p["primary_category"]] += 1
    top_counts = ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])[:8])

    user = (
        f"今天是 {date}。下面是 arXiv 当天在 hep-th, hep-ph, hep-lat, hep-ex, nucl-ex, nucl-th "
        f"这批 {len(papers)} 篇论文的标题、主分类和摘要（按 arXiv id 排序）：\n\n"
        + "\n".join(lines)
        + "\n\n请写一份「今日导读」，读者是懒得分篇读论文的高能物理研究者。"
        "要求口语、像组会里同事随口讲两句的感觉，不要官腔，不要堆术语。\n"
        "返回一个 JSON 对象：\n"
        '{"intro": "一句总起（≤50字）",\n'
        ' "themes": [{"title": "主线标题（≤12字）", "text": "60–100字"}],\n'
        ' "terms": [{"term": "名词", "meaning": "≤35字的解释"}],\n'
        ' "featured": [{"id": "...", "why": "一句话（≤30字）为什么选它"}]}\n'
        "要求：\n"
        "- themes 写 3–4 条主线，每条单独成段；每条只举 1–2 个例子（中文短名或 arXiv id 都行），别像报菜名一样罗列。\n"
        "- 说人话：能不用术语就不用；一定要用的术语（比如 LaMET、NNLO、可积性）要在 terms 里用大白话解释。\n"
        "- terms 列 4–8 条导读里出现的、读者可能不熟的名词。\n"
        "- featured 挑 4 篇最值得高能物理读者看的工作（新颖、重要或有趣）。请基于摘要判断："
        "看它的结果或方法是否真的有意思、是否扎实，不要只看标题里的热词。why 要指出具体亮点（≤30字）。\n"
        "- id 必须取自上面列表（带 v 号的原样 id），不要编造。\n"
        "- 不要用 Markdown，不要用列表符号；所有数字要准确，不要编造列表里没有的内容。\n"
        f"背景数字（主分类篇数）：{top_counts}。"
    )
    print(f"overview prompt chars: {len(user)}", flush=True)
    data = call_json(
        client,
        provider,
        model,
        "你是高能物理文献编辑，写中文导读口语、简洁、有判断力、不浮夸。只输出 JSON。",
        user,
        max_tokens=1800,
    )
    return data


def build_detail(client: Any, provider: str, model: str, paper: dict[str, Any]) -> dict[str, Any]:
    user = (
        "下面是一篇 arXiv 论文：\n"
        f"标题: {paper['title']}\n"
        f"分类: {', '.join(paper['categories'])}\n"
        f"摘要:\n{paper['abstract']}\n\n"
        "请写一份给高能物理同行看的「详解」，用简体中文、稍微口语一点、严谨、不要编造。返回 JSON：\n"
        '{"one_liner": "一句话（≤45字）说这篇做了什么/发现了什么",\n'
        ' "paragraphs": ["…","…","…"],\n'
        ' "symbols": [{"symbol": "C_BS", "meaning": "…"}],\n'
        ' "background": ["…"]}\n'
        "要求：\n"
        "- paragraphs 写 3 段，每段 60–100 字：先讲在问什么（问题/背景），再讲怎么做，然后讲看到的结果，最后讲意义或局限。像跟同事讲话，别用“该文”。\n"
        "- symbols：列 3–6 条正文里出现的符号或缩写，symbol 用纯文本写法（如 C_BS、χ_BS），meaning ≤30 字。\n"
        "- background：2–3 条这个方向的基础知识（每条 ≤50 字），不要重复符号小抄。\n"
        "- 只用纯文本和普通 Unicode 符号，不要用 Markdown、不要用 LaTeX 的 $ 或反斜杠。\n"
        "- 所有数字、结论必须来自上面的摘要；没有的不要补。"
    )
    data = call_json(
        client,
        provider,
        model,
        "你是高能物理文献编辑，写中文论文解读，口语但准确。只输出 JSON。",
        user,
        max_tokens=2000,
    )
    return data


def esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


STYLE = """<style>
.w-fold { margin:14px 0; padding:2px 14px; border:1px solid #d8e2f0; border-radius:8px; background:#f7faff; }
.w-fold > summary { font-weight:700; color:#2459a6; font-size:16px; padding:8px 0; cursor:pointer; list-style:none; }
.w-fold > summary::-webkit-details-marker { display:none; }
.w-fold p { font-size:14px; line-height:1.9; margin:6px 0; }
</style>"""

P = 'style="font-size:16px;line-height:1.9;margin:10px 0;word-break:normal;"'


def render_page(
    papers: list[dict[str, Any]],
    date: str,
    overview: dict[str, Any],
    featured: list[tuple[dict[str, Any], dict[str, Any]]],
    cn_titles: dict[str, str],
) -> str:
    parts: list[str] = [STYLE]
    parts.append(
        f'<p style="color:#888;font-size:13px;margin:0 0 6px;">arXiv 每日速览 · {esc(date)} · {len(papers)} 篇</p>'
    )
    parts.append(
        '<p style="font-size:20px;font-weight:700;line-height:1.4;margin:0 0 4px;">今日 arXiv 速览</p>'
    )
    counts: dict[str, int] = defaultdict(int)
    for p in papers:
        counts[p["primary_category"]] += 1
    summary_counts = " · ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])[:6])
    parts.append(
        f'<p style="color:#666;font-size:13px;margin:0 0 10px;">{esc(summary_counts)}</p>'
    )
    parts.append(
        '<p style="font-size:15px;font-weight:700;color:#2459a6;margin:16px 0 4px;">今日导读</p>'
    )
    ov = overview if isinstance(overview, dict) else {"intro": str(overview or "")}
    intro = str(ov.get("intro", "") or "").strip()
    themes = [t for t in (ov.get("themes") or []) if isinstance(t, dict)]
    terms = [t for t in (ov.get("terms") or []) if isinstance(t, dict) and t.get("term")]
    if intro:
        parts.append(
            f'<p style="font-size:16px;line-height:1.9;margin:4px 0;padding:8px 12px;background:#eef4fd;border-radius:8px;word-break:normal;">{esc(intro)}</p>'
        )
    marks = "①②③④⑤⑥⑦⑧"
    for i, theme in enumerate(themes):
        title = str(theme.get("title", "") or "").strip()
        text = str(theme.get("text", "") or "").strip()
        if not text:
            continue
        mark = marks[i] if i < len(marks) else str(i + 1)
        parts.append(
            f'<p style="font-size:16px;font-weight:700;line-height:1.6;margin:18px 0 2px;">{mark} {esc(title)}</p>'
        )
        parts.append(
            f'<p style="font-size:16px;line-height:1.9;margin:0 0 8px;word-break:normal;">{esc(text)}</p>'
        )
    if terms:
        rows = "<br>".join(
            f'{esc(t.get("term"))}：{esc(t.get("meaning", ""))}' for t in terms
        )
        parts.append(
            '<details class="w-fold"><summary>▸ 名词解释（点开）</summary>'
            f'<p>{rows}</p></details>'
        )

    parts.append(
        '<p style="font-size:15px;font-weight:700;color:#2459a6;margin:22px 0 4px;">今日精选（4 篇）</p>'
    )
    for i, (paper, detail) in enumerate(featured, 1):
        cn = cn_titles.get(paper["id"]) or paper["title"]
        parts.append(
            f'<p style="font-size:13px;color:#888;margin:16px 0 0;">{i}</p>'
            f'<p style="font-size:18px;font-weight:700;line-height:1.4;margin:0 0 2px;"><a href="https://arxiv.org/abs/{esc(paper["id"])}" style="color:#2459a6;text-decoration:none;">{esc(cn)}</a></p>'
            f'<p style="color:#666;font-size:12px;margin:0 0 4px;">{esc(paper["id"])} · {esc(paper["primary_category"])}</p>'
        )
        one = detail.get("one_liner") or ""
        if one:
            parts.append(
                f'<p style="font-size:15px;line-height:1.8;margin:4px 0;"><b>一句话：</b>{esc(one)}</p>'
            )
        why = detail.get("why") or ""
        if why:
            parts.append(
                f'<p style="font-size:14px;line-height:1.8;margin:2px 0;color:#8a5a00;"><b>为什么选它：</b>{esc(why)}</p>'
            )
        for para in detail.get("paragraphs") or []:
            if isinstance(para, str) and para.strip():
                parts.append(f'<p {P}>{esc(para.strip())}</p>')

        symbols = detail.get("symbols") or []
        if symbols:
            rows = []
            for item in symbols:
                if isinstance(item, dict) and item.get("symbol"):
                    rows.append(f'{esc(item.get("symbol"))}：{esc(item.get("meaning", ""))}')
            if rows:
                parts.append(
                    '<details class="w-fold"><summary>▸ 符号小抄（点开）</summary>'
                    f'<p>{"<br>".join(rows)}</p></details>'
                )
        background = detail.get("background") or []
        if background:
            rows = [f'<p>{esc(x)}</p>' for x in background if isinstance(x, str) and x.strip()]
            if rows:
                parts.append(
                    '<details class="w-fold"><summary>▸ 背景知识（点开）</summary>'
                    + "".join(rows)
                    + "</details>"
                )

    # full list, folded, grouped by primary category
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in papers:
        groups[p["primary_category"]].append(p)
    blocks = []
    for cat in sorted(groups, key=lambda c: -len(groups[c])):
        rows = []
        for p in groups[cat]:
            t = cn_titles.get(p["id"])
            if not t:
                t = p["title"]
                if len(t) > 70:
                    t = t[:70].rstrip() + "…"
            rows.append(f"· {esc(t)}")
        blocks.append(
            f'<p><b>{esc(cat)}（{len(groups[cat])}）</b><br>' + "<br>".join(rows) + "</p>"
        )
    parts.append(
        f'<details class="w-fold"><summary>▸ 全部 {len(papers)} 篇（按主分类，点开）</summary>'
        + "".join(blocks)
        + "</details>"
    )
    parts.append(
        f'<p style="text-align:center;margin:16px 0 0;"><a href="{BASE_URL}" style="color:#2459a6;">→ 打开分类页面（每篇的中文摘要与评述）</a></p>'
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
    print("pushplus http", response.status_code, response.text[:200], flush=True)
    response.raise_for_status()
    result = response.json()
    if str(result.get("code")) != "200":
        raise RuntimeError(f"PushPlus rejected: {result}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cats = digest.parse_categories(digest.env_text("CATS"))
    announce_types = digest.parse_announce_types(digest.env_text("ANNOUNCE_TYPES", "new,cross"))
    contact = digest.env_text("ARXIV_CONTACT")
    if not contact:
        raise ValueError("ARXIV_CONTACT is required")

    client_arx = digest.ArxivClient(contact)
    updated, papers = digest.parse_feed(client_arx.get(digest.FEED_BASE + "+".join(cats)), announce_types)
    papers = [p for p in papers if any(digest.category_matches(c, p["categories"]) for c in cats)]
    date = digest.announcement_date_for(papers, updated)
    print(f"batch={len(papers)} date={date}", flush=True)

    cn_titles = load_cn_titles()
    print("cn titles:", len(cn_titles), flush=True)

    provider = digest.env_text("AI_PROVIDER", "openai-compatible")
    model = digest.env_text("AI_MODEL")
    key = digest.env_text("AI_API_KEY")
    if not model or not key:
        raise ValueError("AI_MODEL / AI_API_KEY required")
    llm = digest.create_ai_client(key, digest.env_text("AI_BASE_URL"))

    if args.dry_run:
        print("dry run (no LLM call)")
        return 0

    ov = build_overview(llm, provider, model, papers, date)
    print("overview intro:", (ov.get("intro") or "")[:120], flush=True)
    print("themes:", len(ov.get("themes") or []), "terms:", len(ov.get("terms") or []), flush=True)

    by_id = {p["id"]: p for p in papers}
    by_base = {p["base_id"]: p for p in papers}
    chosen = []
    why_by_id: dict[str, str] = {}
    for item in ov.get("featured", []) or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id", "")).strip()
        p = by_id.get(pid) or by_base.get(pid)
        if p and p not in chosen:
            chosen.append(p)
            why_by_id[p["id"]] = str(item.get("why", "")).strip()
    print("featured chosen:", [p["id"] for p in chosen], flush=True)
    if not chosen:
        raise RuntimeError("no featured papers chosen")
    chosen = chosen[:4]

    details = []
    for p in chosen:
        print("detail for", p["id"], flush=True)
        d = build_detail(llm, provider, model, p)
        d["why"] = why_by_id.get(p["id"], "")
        details.append((p, d))
        print("  one_liner:", (d.get("one_liner") or "")[:80], flush=True)
        print("  why:", d["why"][:100], flush=True)

    content = render_page(papers, date, ov, details, cn_titles)
    print("content chars:", len(content), flush=True)
    if len(content) >= 20000:
        for _, d in details:
            d["background"] = []
        content = render_page(papers, date, ov, details, cn_titles)
        print("trimmed background lists ->", len(content), flush=True)
    if len(content) >= 20000:
        for _, d in details:
            d["symbols"] = []
        content = render_page(papers, date, ov, details, cn_titles)
        print("trimmed symbol lists ->", len(content), flush=True)
    while len(details) > 1 and len(content) >= 20000:
        details.pop()
        content = render_page(papers, date, ov, details, cn_titles)
        print("dropped last featured ->", len(details), len(content), flush=True)
    if len(content) >= 20000:
        raise RuntimeError(f"content too long for PushPlus: {len(content)}")
    print("=====CONTENT_START=====", flush=True)
    print(content, flush=True)
    print("=====CONTENT_END=====", flush=True)
    title = f"【整arXiv·预览 v3b】{date} · {len(papers)} 篇 · 摘要选精选"
    if args.dry_run:
        return 0
    send_pushplus(title, content)
    print("sent", title, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
