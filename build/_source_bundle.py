"""يجمع كل ملفات سورس نسخة الويندوز في ملف نصي واحد بفهرس.

بيستثني: .git، مخلفات البناء (.build, dist, build/__pycache__)، الحزم
الخارجية، الملفات المولّدة، والثنائيات. كل ملف بيبدأ بسطر فاصل فيه مساره،
وبعده محتواه كما هو، وبعده عدد أسطره في الفهرس اللي في الأول.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "/downloads/wakil-source.txt")

SKIP_DIRS = {
    ".git", ".build", ".pytest_cache", "__pycache__", "node_modules", ".venv",
    "venv", "dist", "build_output", ".mypy_cache", ".ruff_cache", "data",
    "logs", ".idea", ".vscode", "site-packages", ".eggs",
}
SKIP_SUFFIX = {
    ".pyc", ".pyo", ".so", ".dll", ".exe", ".zip", ".gz", ".tar", ".whl",
    ".gguf", ".bin", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp",
    ".woff", ".woff2", ".ttf", ".otf", ".pdf", ".mp3", ".mp4", ".wav",
    ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".lock", ".pkl",
    ".jar", ".apk", ".aab", ".onnx", ".safetensors", ".pt",
}
SKIP_NAMES = {"Wakil.spec", ".DS_Store"}
TEXT_SUFFIX = {
    ".py", ".ps1", ".psm1", ".bat", ".cmd", ".sh", ".toml", ".ini", ".cfg",
    ".yml", ".yaml", ".json", ".md", ".txt", ".html", ".css", ".js", ".ts",
    ".tsx", ".jsx", ".sql", ".xml", ".kt", ".java", ".gradle", ".properties",
    ".gitignore", ".gitattributes", ".env.example", ".cff", ".in", ".spec",
}


def is_text(path: Path) -> bool:
    if path.name in {"Dockerfile", "Makefile", "LICENSE", "NOTICE"}:
        return True
    if path.suffix.lower() in SKIP_SUFFIX:
        return False
    if path.suffix.lower() in TEXT_SUFFIX:
        return True
    if path.suffix == "":
        return True
    return False


def walk() -> list[Path]:
    files: list[Path] = []
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and d != ".git")
        for name in sorted(names):
            if name in SKIP_NAMES:
                continue
            path = Path(base) / name
            if path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_size > 2_000_000:
                continue
            if is_text(path):
                files.append(path)
    return files


def main() -> int:
    files = walk()
    entries = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        entries.append((rel, text, text.count("\n") + (0 if text.endswith("\n") else 1)))

    total_lines = sum(e[2] for e in entries)
    parts = [
        "=" * 78,
        "Wakil — سورس نسخة الويندوز كامل في ملف واحد",
        f"الجذر: {ROOT.name}",
        f"عدد الملفات: {len(entries)}   إجمالي الأسطر: {total_lines}",
        "=" * 78,
        "",
        "الفهرس:",
        "",
    ]
    for rel, _, lines in entries:
        parts.append(f"  {lines:>7}  {rel}")
    parts.append("")
    parts.append("=" * 78)
    parts.append("")

    for rel, text, lines in entries:
        parts.append("-" * 78)
        parts.append(f"FILE: {rel}  ({lines} lines)")
        parts.append("-" * 78)
        parts.append(text if text.endswith("\n") else text + "\n")
        parts.append("")

    body = "\n".join(parts)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(body, encoding="utf-8")
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    print(f"file: {OUT}")
    print(f"files: {len(entries)}")
    print(f"lines: {total_lines}")
    print(f"bytes: {len(body.encode('utf-8'))}")
    print(f"sha256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
