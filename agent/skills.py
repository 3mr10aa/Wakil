"""Markdown skills: drop .md files in skills/ and the planner/loop use them.

Format:
---
name: research
description: بحث عميق بمصادر
tools: web_search, web_fetch, deep_research
---
تعليمات المهارة...
Skills are Amr's own files (trusted local config), unlike web/tool content.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Skill:
    name: str
    description: str = ""
    tools: list[str] = field(default_factory=list)
    body: str = ""
    path: str = ""


def parse_skill(text: str, path: str = "") -> Skill | None:
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            for line in text[3:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
            body = text[end + 4:].strip()
    name = meta.get("name") or (Path(path).stem if path else "")
    if not name:
        return None
    tools = [t.strip() for t in meta.get("tools", "").split(",") if t.strip()]
    return Skill(name=name, description=meta.get("description", ""),
                 tools=tools, body=body[:6000], path=path)


def load_skills(skills_dir: str | Path) -> list[Skill]:
    base = Path(skills_dir)
    if not base.is_dir():
        return []
    skills = []
    # Progressive discovery (v1.0.3): flat skills/*.md plus one level of
    # skills/<name>/SKILL.md packages; only name+description enter the
    # catalog, bodies load on relevance (relevant_skills).
    paths = sorted(base.glob("*.md")) + sorted(base.glob("*/SKILL.md"))
    for p in paths[:100]:
        try:
            skill = parse_skill(p.read_text(encoding="utf-8", errors="ignore"), str(p))
        except OSError:
            continue
        if skill:
            skills.append(skill)
    return skills


def relevant_skills(skills: list[Skill], text: str, limit: int = 2) -> list[Skill]:
    words = set(re.findall(r"[\w\u0600-\u06FF]+", (text or "").lower()))
    scored = []
    for skill in skills:
        hay = set(re.findall(r"[\w\u0600-\u06FF]+",
                             f"{skill.name} {skill.description}".lower()))
        score = len(words & hay)
        if score:
            scored.append((score, skill))
    return [s for _n, s in sorted(scored, key=lambda x: -x[0])[:limit]]


def skill_catalog(skills: list[Skill]) -> str:
    """Name+description only — cheap index for progressive disclosure."""
    return "\n".join(f"- {s.name}: {s.description}" for s in skills)
