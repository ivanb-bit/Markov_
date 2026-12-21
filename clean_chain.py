import json
import sys
from pathlib import Path

BANNED_SUBSTRINGS = [
    "http",
    "🟥",
    "◼️",
    "🇺🇦",
    "матьтрахни",
    "Зайчэкконченный",
    "ВАЗХЪ",
    "бррр",
    "скибиди",
    "навайбкоденый",
    "навайбкодил",
    "покади",
    "бюбюбюбюббю",
    "минут-1",
]


def is_trash(text: str) -> bool:
    if any(b.lower() in text.lower() for b in BANNED_SUBSTRINGS):
        return True
    for w in text.split():
        alpha = "".join(ch for ch in w if ch.isalpha())
        if len(alpha) >= 4 and alpha.isupper():
            return True
    return False


def clean_chain(input_path: str, output_path: str, max_words: int = 6) -> None:
    with open(input_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    max_steps = max_words

    def can_reach_end(a: str, b: str, steps_left: int) -> bool:
        node = f"{a} {b}"
        if node not in data or steps_left <= 0:
            return False
        for candidate in data[node]:
            if candidate == "\u0003":
                return True
            if not is_trash(candidate) and can_reach_end(b, candidate, steps_left - 1):
                return True
        return False

    final_chain = {"\u0002 \u0002": {}}

    for start_key, next_map in data.items():
        if not start_key.startswith("\u0002 ") or start_key == "\u0002 \u0002":
            continue
        w1 = start_key[2:]
        if is_trash(w1):
            continue
        for w2, weight in next_map.items():
            if is_trash(w2):
                continue
            if w2 == "\u0003" or can_reach_end(w1, w2, max_steps - 2):
                final_chain.setdefault(start_key, {})[w2] = weight
                final_chain["\u0002 \u0002"][w1] = data["\u0002 \u0002"].get(w1, 1.0)

                stack = [(w1, w2, max_steps - 2)]
                visited = set()
                while stack:
                    a, b, rem = stack.pop()
                    node = f"{a} {b}"
                    if (node, rem) in visited or node not in data or rem <= 0:
                        continue
                    visited.add((node, rem))
                    for nxt, nw in data[node].items():
                        if nxt == "\u0003":
                            final_chain.setdefault(node, {})["\u0003"] = nw
                        elif not is_trash(nxt) and can_reach_end(b, nxt, rem - 1):
                            final_chain.setdefault(node, {})[nxt] = nw
                            stack.append((b, nxt, rem - 1))

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(final_chain, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    in_file = sys.argv[1] if len(sys.argv) > 1 else "chain.json"
    out_file = sys.argv[2] if len(sys.argv) > 2 else str(Path(__file__).resolve().parent / "bot" / "chain_clean.json")
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 6
    clean_chain(in_file, out_file, limit)
    print(f"Готово: {in_file} -> {out_file} (макс. слов: {limit})")