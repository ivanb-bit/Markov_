import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
import markov3 as bot_core  # noqa: E402

MIN_PARAGRAPH_WORDS = 10


def iter_paragraphs(text: str):
    """Режет текст на абзацы, сохраняя связи между предложениями внутри абзаца."""
    for raw_block in re.split(r"\n\s*\n", text):
        cleaned = " ".join(raw_block.split()).strip()
        if len(cleaned.split()) >= MIN_PARAGRAPH_WORDS:
            yield cleaned


def feed_file(file_path: Path) -> int:
    content = file_path.read_text(encoding="utf-8")
    blocks_fed = 0
    for paragraph in iter_paragraphs(content):
        bot_core.learn(paragraph)
        blocks_fed += 1
    return blocks_fed


def main():
    parser = argparse.ArgumentParser(
        description="Сразу скармливает все .txt файлы из указанной папки в базу цепи Маркова."
    )
    parser.add_argument(
        "folder",
        nargs="?",
        default="wiki_cleaned",
        help="Папка с .txt файлами (по умолчанию: wiki_cleaned)",
    )
    parser.add_argument(
        "-db",
        "--db-file",
        default=None,
        help="Путь к JSON-базе (по умолчанию: bot/chain_clean.json)",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Забирать .txt файлы также из вложенных подпапок",
    )
    parser.add_argument(
        "--every-save",
        type=int,
        default=1000,
        help="Как часто делать промежуточное сохранение во время импорта",
    )
    args = parser.parse_args()

    folder_path = Path(args.folder)
    if not folder_path.exists() or not folder_path.is_dir():
        raise SystemExit(f"Папка не найдена: {folder_path}")

    pattern = "**/*.txt" if args.recursive else "*.txt"
    txt_files = sorted(p for p in folder_path.glob(pattern) if p.is_file())

    if not txt_files:
        print(f"[WARN] В папке {folder_path} не найдено .txt файлов")
        return

    if args.db_file:
        bot_core.DB_FILE = args.db_file

    bot_core.load()
    orig_save_every = bot_core.SAVE_EVERY
    bot_core.SAVE_EVERY = max(1, args.every_save)
    bot_core.learned_counter = 0

    total_blocks = 0
    try:
        for idx, file_path in enumerate(txt_files, start=1):
            fed = feed_file(file_path)
            total_blocks += fed
            if idx % 20 == 0 or idx == len(txt_files):
                print(f"[{idx}/{len(txt_files)}] {file_path.name}: +{fed} абзацев (всего: {total_blocks})")
    finally:
        bot_core.SAVE_EVERY = orig_save_every
        bot_core.save()

    print(
        f"[DONE] Готово. Файлов: {len(txt_files)}, абзацев добавлено: {total_blocks}, "
        f"состояний в {bot_core.DB_FILE}: {len(bot_core.chain)}"
    )


if __name__ == "__main__":
    main()