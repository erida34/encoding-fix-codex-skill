#!/usr/bin/env python3
"""
Fast UTF-8 BOM + mojibake fixer for text/code repositories.
Always uses ftfy for text repair. If ftfy is missing, installs it automatically.

Examples:
  python scripts/fix_mojibake.py src --dry-run
  python scripts/fix_mojibake.py . --extensions .py .js .ts .md
  py -3 scripts/fix_mojibake.py . --dry-run
"""

from __future__ import annotations

import argparse
import concurrent.futures
import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

BOM_UTF8 = b"\xef\xbb\xbf"
DEFAULT_EXTENSIONS = {
    ".php",
    ".phtml",
    ".html",
    ".htm",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".json",
    ".xml",
    ".yml",
    ".yaml",
    ".md",
    ".txt",
    ".sql",
    ".ini",
    ".conf",
    ".py",
}
SKIP_DIRS = {
    ".git",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "vendor",
    "node_modules",
    "runtime",
    "cache",
}

SUSPECT_CYR = "\u0402\u0403\u0404\u0405\u0406\u0407\u0408\u0409\u040A\u040B\u040C\u040E\u040F\u0452\u0453\u0454\u0455\u0456\u0457\u0458\u0459\u045A\u045B\u045C\u045E\u045F"
RUS_LOW = "\u0430-\u044f\u0451"
RUS_UP = "\u0410-\u042f\u0401"
CP1251_MOJIBAKE_RE = re.compile(rf"[\u0420\u0421](?:[{SUSPECT_CYR}]|[\u0080-\u00FF]|[\u2018-\u203A])")
EMBEDDED_CP1251_MOJIBAKE_RE = re.compile(rf"(?<=[{RUS_UP}{RUS_LOW}])[\u0420\u0421](?:[{RUS_UP}{RUS_LOW}]|[\u2116])")
LATIN1_UTF8_MOJIBAKE_RE = re.compile(r"[\u00D0\u00D1][\u0080-\u00BF\u00C0-\u00FF]")
LATIN1_GARBAGE_RE = re.compile(r"[\u00C0-\u00FF]{2,}")
LINE_SUSPECT_RE = re.compile(
    rf"(?:[\u0420\u0421](?:[{SUSPECT_CYR}]|[\u0080-\u00FF]|[\u2018-\u203A])|[\u00D0\u00D1][\u0080-\u00BF\u00C0-\u00FF]|[\u00C0-\u00FF]{{3,}})"
)

ftfy_fix_text = None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fix UTF-8 BOM and mojibake using ftfy.")
    parser.add_argument("targets", nargs="*", default=["."], help="Files and/or directories to scan.")
    parser.add_argument("--dry-run", action="store_true", help="Only print files that would be changed.")
    parser.add_argument(
        "--extensions",
        nargs="+",
        default=sorted(DEFAULT_EXTENSIONS),
        help="Allowed file extensions (example: .php .js .css).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=max(4, (os.cpu_count() or 4) * 2),
        help="Parallel workers for scanning/writing.",
    )
    parser.add_argument(
        "--include-vendor",
        action="store_true",
        help="Include vendor/node_modules/runtime folders.",
    )
    return parser.parse_args()


def ensure_ftfy() -> bool:
    global ftfy_fix_text

    try:
        ftfy_fix_text = importlib.import_module("ftfy").fix_text
        return True
    except Exception:
        pass

    print("[INFO] 'ftfy' is not installed. Installing with pip...")
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "ftfy"], check=True)
    except Exception as exc:
        print(f"[ERROR] Failed to install 'ftfy': {exc}")
        return False

    try:
        ftfy_fix_text = importlib.import_module("ftfy").fix_text
    except Exception as exc:
        print(f"[ERROR] 'ftfy' installed but import failed: {exc}")
        return False
    return True


def normalize_extensions(extensions: list[str]) -> set[str]:
    out: set[str] = set()
    for ext in extensions:
        ext = ext.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        out.add(ext)
    return out


def iter_files(targets: list[str], extensions: set[str], include_vendor: bool):
    for raw in targets:
        path = Path(raw).resolve()
        if not path.exists():
            continue

        if path.is_file():
            if path.suffix.lower() in extensions:
                yield path
            continue

        for root, dirs, files in os.walk(path):
            if not include_vendor:
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                file_path = Path(root) / name
                if file_path.suffix.lower() in extensions:
                    yield file_path


def russian_letters_count(text: str) -> int:
    total = 0
    for ch in text:
        code = ord(ch)
        if 0x0410 <= code <= 0x044F or code in (0x0401, 0x0451):
            total += 1
    return total


def mojibake_score(text: str) -> int:
    if not text:
        return 0
    score = 0
    score += len(CP1251_MOJIBAKE_RE.findall(text)) * 3
    score += len(EMBEDDED_CP1251_MOJIBAKE_RE.findall(text)) * 3
    score += len(LATIN1_UTF8_MOJIBAKE_RE.findall(text)) * 3
    score += len(LATIN1_GARBAGE_RE.findall(text))
    score += sum(text.count(ch) for ch in ("\u00D0", "\u00D1", "\u00C2", "\u00C3", "\u0420", "\u0421"))
    return score


def should_accept_repair(before: str, after: str) -> bool:
    if before == after:
        return False
    bad_before = mojibake_score(before)
    bad_after = mojibake_score(after)
    if bad_before < 2:
        return False
    if bad_after > bad_before:
        return False

    good_before = russian_letters_count(before)
    good_after = russian_letters_count(after)
    if good_after + bad_before // 2 < good_before:
        return False
    if bad_after == bad_before and good_after == good_before:
        return False
    return True


def repair_text(text: str) -> tuple[str, bool]:
    # Always use ftfy as the repair engine.
    fixed = ftfy_fix_text(text)
    return fixed, should_accept_repair(text, fixed)


def first_suspicious_line(text: str) -> int | None:
    for idx, line in enumerate(text.splitlines(), start=1):
        if LINE_SUSPECT_RE.search(line):
            return idx
    return None


def process_file(path: Path, dry_run: bool) -> dict:
    try:
        data = path.read_bytes()
    except OSError as exc:
        return {"path": path, "error": str(exc)}

    if b"\x00" in data:
        return {"path": path, "skipped_binary": True}

    had_bom = data.startswith(BOM_UTF8)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return {"path": path, "skipped_non_utf8": True}

    fixed, repaired = repair_text(text)
    if not (had_bom or repaired):
        return {"path": path, "unchanged": True}

    if not dry_run:
        try:
            path.write_bytes(fixed.encode("utf-8"))
        except OSError as exc:
            return {"path": path, "error": str(exc)}

    return {
        "path": path,
        "changed": True,
        "removed_bom": had_bom,
        "repaired_mojibake": repaired,
        "line": first_suspicious_line(text) if repaired else None,
    }


def main() -> int:
    args = parse_args()
    if not ensure_ftfy():
        return 2

    extensions = normalize_extensions(args.extensions)
    files = list(iter_files(args.targets, extensions, args.include_vendor))
    if not files:
        print("No files matched.")
        return 0

    changed = 0
    repaired = 0
    bom_only = 0
    errors = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(process_file, path, args.dry_run) for path in files]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            if result.get("error"):
                errors += 1
                print(f"[ERROR] {result['path']}: {result['error']}")
                continue
            if not result.get("changed"):
                continue

            changed += 1
            path = result["path"]
            if result.get("repaired_mojibake"):
                repaired += 1
                line = result.get("line")
                suffix = f":{line}" if line else ""
                print(f"[FIXED-MOJIBAKE] {path}{suffix}")
            elif result.get("removed_bom"):
                bom_only += 1
                print(f"[REMOVED-BOM] {path}")

    action = "Would change" if args.dry_run else "Changed"
    print(
        f"{action}: {changed} file(s) | Mojibake fixed: {repaired} | BOM removed only: {bom_only} | Errors: {errors}"
    )
    if args.dry_run and changed > 0:
        return 1
    return 0 if errors == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
