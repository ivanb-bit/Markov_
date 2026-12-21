import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bot"))
import markov3 as bot_core  # noqa: E402


def iter_dialogues_from_json(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("JSON должен содержать список диалогов")
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("lines"), list):
            lines = [str(x).strip() for x in item["lines"] if str(x).strip()]
            if lines:
                yield " ".join(lines), lines
        elif isinstance(item, list):
            lines = [str(x).strip() for x in item if str(x).strip()]
            if lines:
                yield " ".join(lines), lines


def iter_dialogues_from_txt(path: Path):
    raw = path.read_text(encoding="utf-8")
    for block in re.split(r"\n\s*\n", raw):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if lines:
            yield " ".join(lines), lines


def main():
    parser = argparse.ArgumentParser(
        description="Скармливает набор бытовых диалогов в базу цепи Маркова."
    )
    parser.add_argument(
        "source",
        nargs="?",
        default=str(Path(__file__).resolve().with_name("dialogues_300.txt")),
        help="Путь к корпусу TXT или JSON (по умолчанию: dialogues_300.txt рядом со скриптом)",
    )
    parser.add_argument(
        "-db",
        "--db-file",
        default=None,
        help="Путь к JSON-базе цепи Маркова (по умолчанию: bot/chain_clean.json)",
    )
    parser.add_argument(
        "--by-line",
        action="store_true",
        help="Учить каждую реплику отдельно вместо склейки всего диалога в связный блок",
    )
    args = parser.parse_args()

    src = Path(args.source)
    if not src.exists():
        raise SystemExit(f"Файл не найден: {src}")

    if args.db_file:
        bot_core.DB_FILE = args.db_file

    bot_core.load()
    orig_save_every = bot_core.SAVE_EVERY
    bot_core.SAVE_EVERY = 10_000
    bot_core.learned_counter = 0

    count = 0
    try:
        iterator = iter_dialogues_from_json(src) if src.suffix.lower() == ".json" else iter_dialogues_from_txt(src)
        for joined_text, lines in iterator:
            if args.by_line:
                for ln in lines:
                    bot_core.learn(ln)
            else:
                bot_core.learn(joined_text)
            count += 1
    finally:
        bot_core.SAVE_EVERY = orig_save_every
        bot_core.save()

    print(
        f"[DONE] Скормлено диалогов: {count} из {src.name} -> {bot_core.DB_FILE} "
        f"(состояний в базе: {len(bot_core.chain)})"
    )


if __name__ == "__main__":
    main()