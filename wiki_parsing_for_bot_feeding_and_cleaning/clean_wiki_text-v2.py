import argparse
import re
from pathlib import Path

HEADING_RE = re.compile(r"^=+\s*(.+?)\s*=+$")
SKIP_SECTIONS = {
    "участники",
    "временные рамки",
    "текущий состав",
    "бывшие участники",
    "ссылки",
    "примечания",
    "см. также",
    "литература",
}


def clean_article_text(raw_text: str) -> str:
    """Оставляет только текст содержания статьи, вырезая заголовки разделов, пустые рубрики и служебные блоки."""
    lines = raw_text.splitlines()
    blocks: list[str] = []
    current_lines: list[str] = []
    current_section_skipped = False
    has_seen_heading = False

    start_idx = 0
    non_empty_indices = [i for i, line in enumerate(lines) if line.strip()]
    if non_empty_indices:
        first_idx = non_empty_indices[0]
        second_idx = non_empty_indices[1] if len(non_empty_indices) > 1 else None
        if second_idx is not None:
            first_line = lines[first_idx].strip()
            second_line = lines[second_idx].strip()
            if not HEADING_RE.match(first_line) and second_line.startswith(first_line):
                start_idx = second_idx

    def flush_block():
        nonlocal current_lines
        if current_lines and not current_section_skipped:
            joined = " ".join(part.strip() for part in current_lines if part.strip())
            joined = re.sub(r"\s{2,}", " ", joined).strip()
            if joined:
                blocks.append(joined)
        current_lines = []

    for line in lines[start_idx:]:
        stripped = line.strip()
        heading_match = HEADING_RE.match(stripped)

        if heading_match:
            flush_block()
            has_seen_heading = True
            heading_title = heading_match.group(1).strip().lower()
            current_section_skipped = heading_title in SKIP_SECTIONS
            continue

        if not stripped:
            flush_block()
            continue

        if has_seen_heading and not current_section_skipped and re.fullmatch(
            r"Эпизод(?:ы)?\s+[0-9,\s\-–—]+", stripped
        ):
            continue

        if not current_section_skipped:
            current_lines.append(stripped)

    flush_block()
    return "\n\n".join(blocks)


def process_file(input_path: Path, output_path: Path):
    raw_text = input_path.read_text(encoding="utf-8")
    cleaned = clean_article_text(raw_text)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(cleaned + ("\n" if cleaned else ""), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(
        description="Переделывает все .txt статьи из указанной папки в очищенные файлы."
    )
    parser.add_argument(
        "folder",
        nargs="?",
        default="wiki_articles",
        help="Папка с исходными .txt статьями (по умолчанию: wiki_articles)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="wiki_cleaned",
        help="Папка для сохранения очищенных .txt файлов (по умолчанию: wiki_cleaned)",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Искать .txt файлы также во вложенных подпапках",
    )
    args = parser.parse_args()

    src_dir = Path(args.folder)
    dst_dir = Path(args.output)

    if not src_dir.exists() or not src_dir.is_dir():
        raise SystemExit(f"Папка не найдена: {src_dir}")

    pattern = "**/*.txt" if args.recursive else "*.txt"
    txt_files = sorted(p for p in src_dir.glob(pattern) if p.is_file())

    if not txt_files:
        print(f"[WARN] В папке {src_dir} не найдено .txt файлов")
        return

    count = 0
    for file_path in txt_files:
        rel_path = file_path.relative_to(src_dir)
        process_file(file_path, dst_dir / rel_path)
        count += 1

    print(f"[OK] Переделано файлов: {count} из {src_dir} -> {dst_dir}")


if __name__ == "__main__":
    main()
