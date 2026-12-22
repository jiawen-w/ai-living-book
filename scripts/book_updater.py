#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
《AI 认知地图》（Living Book）动态活体书引擎（支持多小节、点亮新节、动态增节、动态增章）

三种运行模式：
  1. --extract [--date YYYY-MM-DD]
     每日资料员模式：从新播客笔记提炼 0–3 条长期硬核洞见卡片写入 insights/<date>.md，
     自动匹配到现有小节（如 1.4），或提议 NEW_SECTION（新增小节）/ NEW_CHAPTER（新增全新大章）。

  2. --merge
     每周主编模式：读取所有待合并卡片，按个人知识体系档案（短段散文 + 场景 + 跨界类比 + 自然嵌入播客出处）：
       - 命中已成文小节（✅）→ 有机融入并更新信源
       - 命中待点亮小节（🌱）→ 点亮为 ✅ 并写成完整独立小节
       - 命中 NEW_SECTION → 动态在对应章节下新增小节并成文
       - 命中 NEW_CHAPTER → 动态新增全新大章（第八章、第九章…）与首节并成文
     随后刷新 TOC.md、CHANGELOG.md、Git commit，并自动同步最新版到飞书云盘。

  3. --sync-feishu
     单独把当前最新版《AI 认知地图》合集同步到飞书云盘 `小宇宙播客笔记/AI 认知地图（活体书）/`。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
BOOK_DIR = Path(__file__).resolve().parent.parent
CHAPTERS_DIR = BOOK_DIR / "chapters"
INSIGHTS_DIR = BOOK_DIR / "insights"
STRUCTURE_FILE = BOOK_DIR / "book_structure.json"
STATE_FILE = BOOK_DIR / "book_state.json"
TOC_FILE = BOOK_DIR / "TOC.md"
CHANGELOG_FILE = BOOK_DIR / "CHANGELOG.md"

PODCAST_SCRIPTS_DIR = Path(os.path.expanduser(os.environ.get("PODCAST_SCRIPTS_DIR", "~/Downloads/工作项目/Python 脚本")))
PODCAST_NOTES_ROOT = Path(os.path.expanduser(os.environ.get("PODCAST_NOTES_ROOT", "~/Downloads/工作项目/xiaoyuzhou_daily")))

CN_NUMS = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二", "十三", "十四", "十五"]


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(PODCAST_SCRIPTS_DIR / ".env")
_load_dotenv(BOOK_DIR / ".env")

AI_BASE_URL = os.environ.get("XIAOYUZHOU_AI_BASE_URL", "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
AI_API_KEY = os.environ.get("XIAOYUZHOU_AI_API_KEY", "")
AI_MODEL = os.environ.get("XIAOYUZHOU_AI_MODEL", "deepseek-v4.1-flash")

LARK_CLI = os.environ.get("LARK_CLI") or shutil.which("lark-cli") or os.path.expanduser("~/.hermes/node/bin/lark-cli")
LARK_PROFILE = os.environ.get("LARK_PROFILE", "personal")
BOOK_FEISHU_FOLDER_NAME = "AI 认知地图（活体书）"


def log(msg: str) -> None:
    ts = datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] [living-book] {msg}", flush=True)


def sanitize_filename(name: str, max_len: int = 40) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|，。！？：；、\s]+', "", name).strip(".")
    return (cleaned or "section")[:max_len]


def cn_chapter_num(n: int) -> str:
    return CN_NUMS[n] if 0 <= n < len(CN_NUMS) else str(n)


def load_structure() -> dict:
    return json.loads(STRUCTURE_FILE.read_text(encoding="utf-8"))


def save_structure(structure: dict) -> None:
    STRUCTURE_FILE.write_text(json.dumps(structure, ensure_ascii=False, indent=2), encoding="utf-8")


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "version": 3,
        "extracted_notes": [],
        "merged_insight_files": ["2026-12-21.md"],
        "feishu_book_folder": {},
        "last_feishu_doc_url": "",
    }


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def ai_chat(prompt: str, max_tokens: int = 8192) -> str:
    if not AI_API_KEY:
        raise RuntimeError("未配置 XIAOYUZHOU_AI_API_KEY")
    import requests

    url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": AI_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=300)
    if resp.status_code != 200:
        raise RuntimeError(f"AI HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    choice = (data.get("choices") or [{}])[0]
    return ((choice.get("message") or {}).get("content") or "").strip()


def git_commit(message: str) -> None:
    if not (BOOK_DIR / ".git").exists():
        return
    subprocess.run(["git", "add", "-A"], cwd=str(BOOK_DIR), capture_output=True)
    status = subprocess.run(["git", "status", "--porcelain"], cwd=str(BOOK_DIR), capture_output=True, text=True)
    if not status.stdout.strip():
        return
    res = subprocess.run(["git", "commit", "-m", message], cwd=str(BOOK_DIR), capture_output=True, text=True)
    if res.returncode == 0:
        log(f"✓ Git 已提交：{message}")


def format_structure_for_prompt(structure: dict) -> str:
    lines = []
    for ch in structure["chapters"]:
        lines.append(f"第{ch['num']}章：{ch['title']}")
        for sec in ch["sections"]:
            icon = "✅" if sec["status"] == "written" else "🌱"
            lines.append(f"  - {sec['id']} [{icon}] {sec['title']}")
    return "\n".join(lines)


def rebuild_toc(structure: dict, today_str: str) -> None:
    ver_str = f"v0.{structure.get('version', 3)}"
    total_sec = sum(len(ch["sections"]) for ch in structure["chapters"])
    written_sec = sum(1 for ch in structure["chapters"] for s in ch["sections"] if s["status"] == "written")

    lines = [
        "# 《AI 认知地图》（Living Book）",
        "",
        "> **定位**：一本面向所有读者的 AI 活体书——持续吸收 29+ 顶级中美科技/AI 播客的一手洞见，以短段散文与大众日常比喻讲透底层规律，正文自然嵌入播客出处并加粗标注核心洞见。",
        f"> **当前版本**：{ver_str}（{today_str}） ｜ **当前进度**：已点亮 **{written_sec} / {total_sec}** 节（共 {len(structure['chapters'])} 章）",
        "> **动态演进**：`✅` 表示已成文小节，`🌱` 表示待新播客点亮的规划小节；遇到全新重要主题时，可自动新增小节甚至新增全新大章。",
        "",
        "---",
        "",
        "## 全书目录（Table of Contents）",
        "",
    ]
    for ch in structure["chapters"]:
        lines.append(f"### {ch['title']}")
        for sec in ch["sections"]:
            if sec["status"] == "written" and sec.get("file"):
                lines.append(f"- ✅ `{sec['id']}` [{sec['title']}](chapters/{ch['dir']}/{sec['file']})")
            else:
                lines.append(f"- 🌱 `{sec['id']}` {sec['title']}")
        lines.append("")

    TOC_FILE.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    log(f"✓ 已刷新目录 TOC.md（{ver_str}，已点亮 {written_sec}/{total_sec} 节）")


# ── 模式 1：每日抽洞见卡片 (--extract) ─────────────────────────────────────────

EXTRACT_PROMPT = """\
你是《AI 认知地图》（个人私家活体书）的首席资料员。
下面是一篇今天刚生成的播客/视频结构化笔记，以及当前全书的章节与小节蓝图。

你的任务：严格筛选出 **0 到 3 条真正经得起半年后重读的「硬核洞见」**。
【筛选铁律】
- 宁缺毋滥！普通新闻快讯、闲聊、情绪宣泄或老生常谈直接输出空数组 `[]`。
- 只保留：反共识判断、一线真实数据/工程事实、商业/技术底层规律、大佬之间的明确分歧。
- 必须忠实于原笔记，绝不编造数字、人名或原话。

【归位规则（target 字段三选一）】
1. 优先归入现有小节（不论 ✅ 还是 🌱）：填小节编号，如 `"1.4"`、`"3.2"`。
2. 如果属于某现有大章但现有小节都不贴切：填 `"NEW_SECTION:<章号>:<建议小节标题>"`，如 `"NEW_SECTION:2:AI 编程工具的价格战与商业模式"`。
3. 如果属于一个全新的重大领域、现有所有大章都装不下：填 `"NEW_CHAPTER:<新大章标题>|<首节标题>"`，如 `"NEW_CHAPTER:AI 与医疗健康革命|普通人如何用 AI 管理长期健康"`。

【当前全书结构】
{structure_text}

【今日播客笔记】
{note}

请严格输出一个 JSON 数组（不要任何额外文字）：
[
  {{
    "title": "10-24字的一句话硬核标题",
    "target": "1.4",
    "podcast_name": "播客或YouTube频道名（如 张小珺Jùn｜商业访谈录）",
    "episode_title": "具体期数或节目标题简写",
    "pub_date": "YYYY-MM-DD",
    "speaker": "具体说话人（如 斯坦福教授丛乐）",
    "insight": "100-180字的核心洞见，含具体事实、场景或数据支撑，无空话",
    "quote": "最有信息量的1句原话（没有就留空字符串）",
    "is_divergence": false
  }}
]
"""


def run_extract(target_date: str) -> int:
    state = load_state()
    structure = load_structure()
    extracted_set = set(state.get("extracted_notes", []))

    all_notes = sorted(PODCAST_NOTES_ROOT.rglob("*_知识库.md"))
    candidates = [
        p for p in all_notes
        if str(p) not in extracted_set and (not target_date or target_date in p.name)
    ]
    if not candidates:
        log(f"日期 {target_date or '全部'} 暂无未抽取的新播客笔记。")
        return 0

    structure_text = format_structure_for_prompt(structure)
    new_cards: list[dict] = []

    for note_path in candidates:
        note_text = note_path.read_text(encoding="utf-8")
        log(f"正在审阅笔记：{note_path.name}")
        try:
            raw = ai_chat(
                EXTRACT_PROMPT.format(structure_text=structure_text, note=note_text[:12000]),
                max_tokens=4096,
            )
            items = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
            for it in items:
                if it.get("target") and it.get("insight"):
                    new_cards.append(it)
            log(f"  ✓ 提炼出 {len(items)} 条洞见卡片")
            extracted_set.add(str(note_path))
        except Exception as e:
            log(f"  ⚠ 抽洞见失败（{note_path.name}）：{e}")

    state["extracted_notes"] = sorted(extracted_set)
    save_state(state)

    if not new_cards:
        log("本批笔记未发现需入书的长期洞见。")
        return 0

    day_str = target_date or datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")
    INSIGHTS_DIR.mkdir(parents=True, exist_ok=True)
    out_file = INSIGHTS_DIR / f"{day_str}.md"

    lines = []
    if not out_file.exists():
        lines.append(f"# 洞见卡片 · {day_str}\n\n> 状态：待合并\n")

    ts_tag = day_str.replace("-", "")
    existing_count = out_file.read_text(encoding="utf-8").count("### [I-") if out_file.exists() else 0

    for idx, c in enumerate(new_cards, existing_count + 1):
        lines.append(f"\n### [I-{ts_tag}-{idx:02d}] {c['title']}")
        lines.append(f"- **目标位置**：`{c['target']}`")
        lines.append(f"- **播客出处**：《{c.get('podcast_name', '')}》{c.get('episode_title', '')}（{c.get('pub_date', day_str)}）｜**说话人**：{c.get('speaker', '')}")
        lines.append(f"- **核心洞见**：{c['insight']}")
        if c.get("quote"):
            lines.append(f"- **原话摘录**：\n  > 「{c['quote']}」— {c.get('speaker', '')}")
        if c.get("is_divergence"):
            lines.append("- **分歧标记**：是（同步收入 7.1 未解分歧对照表）")

    with open(out_file, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    log(f"✓ 共写入 {len(new_cards)} 张洞见卡片 -> {out_file.name}")
    git_commit(f"insights: extract {len(new_cards)} cards for {day_str}")
    return len(new_cards)


# ── 模式 2：每周主编合并 (--merge) ─────────────────────────────────────────────

WRITE_OR_UPDATE_SECTION_PROMPT = """\
你是《AI 认知地图》（面向大众与科技从业者的公开活体书）的执笔作家，正在撰写或修订书中的某一个独立小节（绝不是 PPT 提纲或清单体简报）。

【本节写作与修订铁律】
1. **短段书本散文体（最重要）**：每段严格控制在 **1–2 句话（约 40–80 字，手机端不超过 3–4 行）**，节奏轻快好读。绝不要写成满屏 bullet 列表（仅 7.1 分歧对照表保留表格）。
2. **核心洞见必须加粗标重点**：每节最核心的判断、反共识洞见和关键结论，用 `**加粗**` 突出标注（每 2–3 段出现 1 处重点加粗，不整段全加粗），让读者顺着读像看书，扫一眼也能抓住全部干货。
3. **面向所有人的通用类比（禁止垂直行业黑话）**：引入陌生概念或技术时，先讲一个具体的人和真实场景，再用**所有人日常生活都懂的通用比喻**（如做饭、开车、盖房子、印刷机、流媒体等，不要局限于教培或某单一细分行业）打比方，并说明这个比方在哪里不成立。
4. **自然嵌入播客出处**：行文中自然交代人物与播客来源（例如：“在《张小珺商业访谈录》第 161 期里，斯坦福教授丛乐提到……”“在《硅谷101》第 265 期，黄东旭算了一笔账……”），绝不突兀甩出无来历的人名。
5. **强去 AI 味红线**：冷静平视，禁用「赋能、颠覆、降维打击、封神、炸裂、护城河、撕开遮羞布」；禁用「不是 X 而是 Y / 不止是 X 更是 Y」套路对仗；禁用「值得注意的是 / 换句话说 / 接下来让我们 / 总而言之」；禁用感叹号堆砌和口号升华。
6. **结构固定**：
   - 第一行必须是 `## {section_id} {section_title}`；
   - 正文约 900–1600 字（若是修订已有小节，将新洞见自然揉进叙事，保留旧有优质内容与时间演化/分歧，不生硬拼接）；
   - 结尾用一条 `---` 分割线 + 1–2 个短段写「这一节最值得带走的认知」；
   - 最后一行固定附 `> **本节一手信源**：...` 列出本节引用的全部播客期数与日期。
7. 直接输出完整小节 Markdown，不要任何多余解释。

【本节当前状态】
{existing_content}

【待融入的新洞见卡片】
{cards}
"""


def _find_section(structure: dict, sec_id: str) -> tuple[dict, dict] | None:
    for ch in structure["chapters"]:
        for sec in ch["sections"]:
            if sec["id"] == sec_id:
                return ch, sec
    return None


def _ensure_target_section(structure: dict, target: str) -> tuple[dict, dict, str]:
    """
    解析 target（现有小节号 / NEW_SECTION:<章号>:<标题> / NEW_CHAPTER:<章名>|<节名>），
    必要时动态在 structure 中新增小节或全新大章，返回 (chapter_dict, section_dict, action_label)。
    """
    target = target.strip()

    # 1. 命中现有小节
    found = _find_section(structure, target)
    if found:
        ch, sec = found
        action = "修订" if sec["status"] == "written" else "点亮新节"
        return ch, sec, action

    # 2. 动态新增小节 NEW_SECTION:<章号>:<小节标题>
    if target.startswith("NEW_SECTION:"):
        parts = target.split(":", 2)
        ch_num = int(re.sub(r"\D", "", parts[1]) or "1") if len(parts) >= 2 else 1
        sec_title = parts[2].strip() if len(parts) >= 3 else "新观察"
        ch = next((c for c in structure["chapters"] if c["num"] == ch_num), structure["chapters"][0])
        next_idx = len(ch["sections"]) + 1
        sec_id = f"{ch['num']}.{next_idx}"
        sec_file = f"{sec_id}_{sanitize_filename(sec_title)}.md"
        sec = {"id": sec_id, "title": sec_title, "status": "planned", "file": sec_file}
        ch["sections"].append(sec)
        return ch, sec, "动态新增小节"

    # 3. 动态新增全新大章 NEW_CHAPTER:<新章名>|<首节名>
    if target.startswith("NEW_CHAPTER:"):
        payload = target[len("NEW_CHAPTER:"):].strip()
        if "|" in payload:
            ch_raw_title, sec_title = [p.strip() for p in payload.split("|", 1)]
        else:
            ch_raw_title, sec_title = payload, payload
        next_ch_num = max(c["num"] for c in structure["chapters"]) + 1
        full_ch_title = f"第{cn_chapter_num(next_ch_num)}章：{ch_raw_title}" if not ch_raw_title.startswith("第") else ch_raw_title
        ch_dir = f"{next_ch_num:02d}_{sanitize_filename(ch_raw_title)}"
        sec_id = f"{next_ch_num}.1"
        sec_file = f"{sec_id}_{sanitize_filename(sec_title)}.md"
        sec = {"id": sec_id, "title": sec_title, "status": "planned", "file": sec_file}
        ch = {"num": next_ch_num, "dir": ch_dir, "title": full_ch_title, "sections": [sec]}
        structure["chapters"].append(ch)
        return ch, sec, "动态新增大章"

    # 兜底：归入 7.1
    ch, sec = _find_section(structure, "7.1") or (structure["chapters"][-1], structure["chapters"][-1]["sections"][0])
    return ch, sec, "修订"


def run_merge(sync_feishu: bool = True) -> bool:
    state = load_state()
    structure = load_structure()
    merged_set = set(state.get("merged_insight_files", []))

    pending_files = sorted(p for p in INSIGHTS_DIR.glob("*.md") if p.name not in merged_set)
    if not pending_files:
        log("当前没有待合并的新洞见卡片。")
        return False

    cards_by_target: dict[str, list[str]] = {}
    for pf in pending_files:
        content = pf.read_text(encoding="utf-8")
        blocks = re.split(r"(?=^### \[I-)", content, flags=re.MULTILINE)
        for blk in blocks:
            if not blk.strip().startswith("### [I-"):
                continue
            m_t = re.search(r"目标位置\*\*：`([^`]+)`", blk)
            target = m_t.group(1).strip() if m_t else "7.1"
            cards_by_target.setdefault(target, []).append(blk.strip())
            if "分歧标记**：是" in blk and target != "7.1":
                cards_by_target.setdefault("7.1", []).append(blk.strip())

    if not cards_by_target:
        log("待合并文件中未解析出有效卡片。")
        return False

    change_notes: list[str] = []
    for target, card_list in cards_by_target.items():
        ch, sec, action = _ensure_target_section(structure, target)
        if not sec.get("file"):
            sec["file"] = f"{sec['id']}_{sanitize_filename(sec['title'])}.md"
        sec_path = CHAPTERS_DIR / ch["dir"] / sec["file"]
        sec_path.parent.mkdir(parents=True, exist_ok=True)

        existing = sec_path.read_text(encoding="utf-8") if sec_path.exists() else "（本节尚未撰写，请从零起草一篇完整独立小节）"
        log(f"[{action}] {sec['id']} {sec['title']}（融入 {len(card_list)} 张洞见卡片）…")

        new_text = ai_chat(
            WRITE_OR_UPDATE_SECTION_PROMPT.format(
                section_id=sec["id"],
                section_title=sec["title"],
                existing_content=existing,
                cards="\n\n".join(card_list),
            ),
            max_tokens=10000,
        )
        if not new_text.startswith("##"):
            new_text = f"## {sec['id']} {sec['title']}\n\n" + new_text
        sec_path.write_text(new_text.strip() + "\n", encoding="utf-8")
        sec["status"] = "written"
        change_notes.append(f"{action} `{sec['id']} {sec['title']}`（+{len(card_list)} 条洞见）")
        log(f"  ✓ 完成：{sec_path.name}")

    if not change_notes:
        return False

    next_ver = int(structure.get("version", 3)) + 1
    structure["version"] = next_ver
    ver_str = f"v0.{next_ver}"
    today_str = datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")

    save_structure(structure)
    rebuild_toc(structure, today_str)

    old_cl = CHANGELOG_FILE.read_text(encoding="utf-8") if CHANGELOG_FILE.exists() else "# 修订日志（CHANGELOG）\n"
    entry = (
        f"\n## {ver_str} — {today_str}\n"
        f"- **合并洞见档案**：{', '.join(p.name for p in pending_files)}\n"
        f"- **演化明细**：{'; '.join(change_notes)}\n"
    )
    parts = old_cl.split("\n", 1)
    CHANGELOG_FILE.write_text(parts[0] + "\n" + entry + (parts[1] if len(parts) > 1 else ""), encoding="utf-8")

    for pf in pending_files:
        txt = pf.read_text(encoding="utf-8").replace("> 状态：待合并", f"> 状态：已合并至 {ver_str} 正文")
        pf.write_text(txt, encoding="utf-8")
        merged_set.add(pf.name)

    state["version"] = next_ver
    state["merged_insight_files"] = sorted(merged_set)
    save_state(state)

    git_commit(f"book: merge insights into {ver_str} ({today_str})")
    if sync_feishu:
        run_sync_feishu()
    return True


# ── 模式 3：同步飞书云盘 (--sync-feishu) ──────────────────────────────────────

def _lark_cmd() -> list[str]:
    cmd = [LARK_CLI]
    if LARK_PROFILE:
        cmd.extend(["--profile", LARK_PROFILE])
    return cmd


def _ensure_book_feishu_folder(state: dict) -> tuple[str, str]:
    cached = state.get("feishu_book_folder") or {}
    if cached.get("token"):
        return cached["token"], cached.get("url", "")

    parent_token = ""
    pod_state_file = PODCAST_NOTES_ROOT / "processed_episodes.json"
    if pod_state_file.exists():
        try:
            ps = json.loads(pod_state_file.read_text(encoding="utf-8"))
            root_info = (ps.get("feishu_topic_folders") or {}).get("__root__") or (ps.get("feishu_folders") or {}).get("__root__")
            parent_token = (root_info or {}).get("token", "")
        except Exception:
            pass

    if not parent_token:
        res = subprocess.run(
            _lark_cmd() + ["api", "GET", "/open-apis/drive/explorer/v2/root_folder/meta", "--as", "user"],
            capture_output=True, text=True, timeout=30,
        )
        parent_token = (json.loads(res.stdout).get("data") or {}).get("token", "")

    res_list = subprocess.run(
        _lark_cmd() + ["api", "GET", "/open-apis/drive/v1/files", "--as", "user",
                       "--params", json.dumps({"folder_token": parent_token, "page_size": 200})],
        capture_output=True, text=True, timeout=30,
    )
    if res_list.returncode == 0:
        for item in (json.loads(res_list.stdout).get("data") or {}).get("files") or []:
            if item.get("type") == "folder" and item.get("name") == BOOK_FEISHU_FOLDER_NAME:
                tok = item.get("token", "")
                url = item.get("url") or f"https://my.feishu.cn/drive/folder/{tok}"
                state["feishu_book_folder"] = {"token": tok, "url": url}
                save_state(state)
                return tok, url

    res_create = subprocess.run(
        _lark_cmd() + ["api", "POST", "/open-apis/drive/v1/files/create_folder", "--as", "user",
                       "--data", json.dumps({"name": BOOK_FEISHU_FOLDER_NAME, "folder_token": parent_token})],
        capture_output=True, text=True, timeout=30,
    )
    if res_create.returncode != 0:
        raise RuntimeError(f"创建飞书活体书文件夹失败：{res_create.stderr or res_create.stdout}")
    data = json.loads(res_create.stdout).get("data") or {}
    tok = data.get("token", "")
    url = data.get("url") or f"https://my.feishu.cn/drive/folder/{tok}"
    state["feishu_book_folder"] = {"token": tok, "url": url}
    save_state(state)
    return tok, url


def run_sync_feishu() -> str:
    state = load_state()
    structure = load_structure()
    ver_str = f"v0.{structure.get('version', 3)}"
    today_str = datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")

    rebuild_toc(structure, today_str)
    parts = [TOC_FILE.read_text(encoding="utf-8").strip()]
    for ch in structure["chapters"]:
        written_secs = [s for s in ch["sections"] if s["status"] == "written" and s.get("file")]
        if not written_secs:
            continue
        ch_block = [f"\n---\n\n# {ch['title']}"]
        for sec in written_secs:
            sec_path = CHAPTERS_DIR / ch["dir"] / sec["file"]
            if sec_path.exists():
                ch_block.append("\n" + sec_path.read_text(encoding="utf-8").strip())
        parts.append("\n".join(ch_block))

    full_md = "\n\n".join(parts) + "\n"
    (BOOK_DIR / "AI_认知地图_合集.md").write_text(full_md, encoding="utf-8")

    folder_token, folder_url = _ensure_book_feishu_folder(state)
    doc_title = f"《AI 认知地图》{ver_str} ({today_str})"

    cmd = _lark_cmd() + [
        "docs", "+create",
        "--as", "user",
        "--folder-token", folder_token,
        "--title", doc_title,
        "--markdown", "-",
    ]
    res = subprocess.run(cmd, input=full_md, capture_output=True, text=True, timeout=90)
    if res.returncode != 0:
        raise RuntimeError(f"飞书同步失败：{res.stderr or res.stdout}")

    m_url = re.search(r"https://[^\s\"'<>]+/(?:docx|wiki)/[A-Za-z0-9]+", res.stdout)
    doc_url = m_url.group(0) if m_url else res.stdout.strip()
    state["last_feishu_doc_url"] = doc_url
    state["version"] = structure.get("version", 3)
    save_state(state)
    log(f"✓ 《AI 认知地图》{ver_str} 已同步到飞书：{doc_url}")
    log(f"  所属文件夹：{folder_url}")
    return doc_url


def main() -> int:
    parser = argparse.ArgumentParser(description="《AI 认知地图》动态活体书引擎")
    parser.add_argument("--extract", action="store_true", help="每日模式：从新播客笔记抽取洞见卡片")
    parser.add_argument("--date", default="", help="配合 --extract 使用的日期 YYYY-MM-DD（默认今日）")
    parser.add_argument("--merge", action="store_true", help="每周模式：点亮/修订小节或动态增章并更新目录")
    parser.add_argument("--no-feishu", action="store_true", help="合并时不自动同步飞书")
    parser.add_argument("--sync-feishu", action="store_true", help="将当前最新版合集同步到飞书云盘")
    args = parser.parse_args()

    if args.extract:
        run_extract(args.date or datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d"))
    if args.merge:
        run_merge(sync_feishu=not args.no_feishu)
    elif args.sync_feishu:
        run_sync_feishu()

    if not (args.extract or args.merge or args.sync_feishu):
        parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
