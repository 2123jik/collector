import datetime
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "seen.json"
README_FILE = ROOT / "README.md"
ARCHIVE_DIR = ROOT / "archives"

LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()
LLM_BASE_URL = os.environ.get(
    "LLM_BASE_URL", "https://openrouter.ai/api/v1/chat/completions"
).strip()
LLM_MODEL = os.environ.get("LLM_MODEL", "openrouter/free").strip()

SYSTEM_PROMPT = """你是一个毒舌但眼光很准的开源项目猎手。
用户讨厌满大街的 AI/LLM/Agent/RAG/MCP/大模型套壳项目，想看真正有意思的「非 AI」开源项目。

我会给你一批 GitHub 仓库列表（包含 idx、name、lang、stars、topics、desc）。
请你严格筛选：
1. 凡是和 AI、大模型、Agent、提示词、RAG、MCP、AI 编程助手、训练/推理框架有关的，全部淘汰（哪怕写得很花哨）。
2. 凡是纯教程、面试题、awesome-list 合集、空壳脚本，全部淘汰。
3. 只留下你觉得**真有意思、有巧思、实用或硬核**的非 AI 项目（比如游戏、模拟器、逆向/Hook、桌面效率工具、图形学、有创意的小玩具、系统底层工具等）。

只返回 JSON 数组（不要输出任何解释文字），最多选 8 个，格式严格如下：
[
  {"idx": 0, "tag": "分类标签(如: 游戏逆向/桌面工具/硬核底层/趣味玩具)", "reason": "用一句大白话中文说出它好玩或实用在哪（35字以内）"}
]
如果这批全都很无聊，返回 []。"""


def github_search(query: str, sort: str = "stars", per_page: int = 35) -> list[dict]:
    params = urllib.parse.urlencode(
        {"q": query, "sort": sort, "order": "desc", "per_page": per_page}
    )
    url = f"https://api.github.com/search/repositories?{params}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Fun-Repo-Hunter",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8")).get("items", [])


def ask_free_llm(candidates: list[dict]) -> list[dict]:
    if not LLM_API_KEY:
        raise RuntimeError("未设置 LLM_API_KEY 环境变量！")

    compact = [
        {
            "idx": i,
            "name": c["full_name"],
            "lang": c["language"],
            "stars": c["stars"],
            "topics": c["topics"][:6],
            "desc": c["description"][:180],
        }
        for i, c in enumerate(candidates)
    ]

    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(compact, ensure_ascii=False)},
        ],
        "temperature": 0.3,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LLM_API_KEY}",
        "User-Agent": "Fun-Repo-Hunter",
    }
    req = urllib.request.Request(
        LLM_BASE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        res = json.loads(resp.read().decode("utf-8"))

    text = res["choices"][0]["message"]["content"]
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    return json.loads(m.group(0))


def build_queries(today: datetime.date) -> list[tuple[str, str]]:
    d10 = (today - datetime.timedelta(days=10)).isoformat()
    d30 = (today - datetime.timedelta(days=30)).isoformat()
    d180 = (today - datetime.timedelta(days=180)).isoformat()
    day_idx = today.timetuple().tm_yday

    langs = ["C++", "Rust", "C", "Zig", "Go", "Python"]
    topics = ["emulator", "reverse-engineering", "gamedev", "windows", "desktop-app", "retro"]
    lang = langs[day_idx % len(langs)]
    topic = topics[day_idx % len(topics)]

    return [
        (f"created:>={d10} stars:>50 archived:false", "stars"),
        (f"language:{lang} created:>={d180} pushed:>={d30} stars:40..5000 archived:false", "stars"),
        (f"topic:{topic} pushed:>={d30} stars:>30 archived:false", "updated"),
    ]


def load_seen() -> dict:
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return {}


def save_seen(seen: dict) -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")


def format_table(items: list[dict]) -> str:
    if not items:
        return "_今天模型翻了一圈觉得都没啥意思，空手而归。_\n"
    lines = [
        "| 标签 | 项目 | ⭐ | 语言 | AI 毒舌评语（为什么有意思） |",
        "| --- | --- | ---: | --- | --- |",
    ]
    for it in items:
        tag = it["tag"].replace("|", "/")
        name = it["full_name"]
        url = it["html_url"]
        stars = it["stars"]
        lang = it["language"] or "-"
        reason = it["reason"].replace("|", "\\|").replace("\n", " ").strip()
        lines.append(f"| {tag} | [{name}]({url}) | {stars} | {lang} | {reason} |")
    return "\n".join(lines) + "\n"


def main():
    today = datetime.date.today()
    today_str = today.isoformat()
    month_str = today.strftime("%Y-%m")

    seen = load_seen()
    candidates = []
    seen_in_batch = set()

    for q, sort in build_queries(today):
        for r in github_search(q, sort=sort, per_page=30):
            if r.get("archived") or r.get("fork"):
                continue
            desc = (r.get("description") or "").strip()
            full_name = r["full_name"]
            if not desc or full_name in seen or full_name in seen_in_batch:
                continue
            seen_in_batch.add(full_name)
            candidates.append(
                {
                    "full_name": full_name,
                    "html_url": r["html_url"],
                    "stars": r.get("stargazers_count", 0),
                    "language": r.get("language") or "-",
                    "topics": r.get("topics") or [],
                    "description": desc,
                }
            )
        time.sleep(2)

    picked = []
    # 每 35 个一批发给免费模型筛选，一天只消耗 1~3 次请求
    for start in range(0, len(candidates), 35):
        batch = candidates[start : start + 35]
        choices = ask_free_llm(batch)
        for ch in choices:
            idx = ch.get("idx")
            if isinstance(idx, int) and 0 <= idx < len(batch):
                repo = batch[idx]
                picked.append(
                    {
                        **repo,
                        "tag": ch.get("tag", "有趣"),
                        "reason": ch.get("reason", repo["description"]),
                    }
                )
        time.sleep(3)

    # 把本批看过的都记录下来，防止明天重复送审
    for c in candidates:
        seen[c["full_name"]] = {"date": today_str, "stars": c["stars"]}
    save_seen(seen)

    # 按 star 排序保留最多 12 个精选
    picked.sort(key=lambda x: x["stars"], reverse=True)
    picked = picked[:12]

    table_md = format_table(picked)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    archive_file = ARCHIVE_DIR / f"{month_str}.md"
    section = f"## {today_str}（从 {len(candidates)} 个候选里精选 {len(picked)} 个）\n\n{table_md}\n"
    if archive_file.exists():
        old = archive_file.read_text(encoding="utf-8")
        if f"## {today_str}" not in old:
            archive_file.write_text(section + old, encoding="utf-8")
    else:
        archive_file.write_text(f"# {month_str} 归档\n\n" + section, encoding="utf-8")

    readme = (
        "# 🎯 今日有趣非 AI 开源精选\n\n"
        "> 每天抓一批新鲜 GitHub 仓库交给免费大模型“去 AI 化”鉴赏，只留真正好玩/实用的项目。\n\n"
        f"- **更新日期**：`{today_str}` | **送审**：`{len(candidates)}` 个 | **入选**：`{len(picked)}` 个 | **模型**：`{LLM_MODEL}`\n"
        f"- **本月归档**：[`archives/{month_str}.md`](archives/{month_str}.md)\n\n"
        f"{table_md}"
    )
    README_FILE.write_text(readme, encoding="utf-8")
    print(f"Done: candidates={len(candidates)}, picked={len(picked)}")


if __name__ == "__main__":
    main()
