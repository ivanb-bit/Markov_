import hashlib
import os
import time
import requests

# Настройки
LANG = "ru"              # Язык Википедии: "ru", "en", "et" и т.д.
COUNT = 100              # Количество статей
FOLDER = "wiki_articles" # Папка для сохранения
BATCH_SIZE = 20          # Сколько случайных статей запрашивать за один раз (до 500 в MediaWiki)
MIN_TEXT_LEN = 50        # Минимальная длина текста, чтобы не сохранять совсем пустые заглушки

os.makedirs(FOLDER, exist_ok=True)
url = f"https://{LANG}.wikipedia.org/w/api.php"
headers = {"User-Agent": "WikiTxtDownloader/1.1 (contact@example.com)"}


def make_safe_filename(title: str, page_id: str | int) -> str:
    cleaned = "".join(c for c in title if c.isalnum() or c in " -_").strip()
    cleaned = "_".join(cleaned.split())[:60]
    short_hash = hashlib.md5(f"{page_id}:{title}".encode("utf-8")).hexdigest()[:6]
    base = cleaned if cleaned else f"article_{page_id}"
    return f"{base}_{short_hash}.txt"


def fetch_json(params: dict, retries: int = 3) -> dict | None:
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            print(f"[WARN] Ошибка запроса (попытка {attempt}/{retries}): {exc}")
            time.sleep(1.0 * attempt)
    return None


downloaded = 0
seen_ids: set[str] = set()

while downloaded < COUNT:
    need = COUNT - downloaded
    limit = min(BATCH_SIZE, max(need * 2, 10))

    params_random = {
        "action": "query",
        "format": "json",
        "list": "random",
        "rnnamespace": 0,
        "rnlimit": limit,
    }

    data_random = fetch_json(params_random)
    if not data_random:
        time.sleep(1.5)
        continue

    random_pages = data_random.get("query", {}).get("random", [])
    titles = []
    for p in random_pages:
        pid = str(p.get("id", ""))
        title = p.get("title", "")
        if title and pid not in seen_ids:
            seen_ids.add(pid)
            titles.append(title)

    if not titles:
        time.sleep(0.5)
        continue

    params_text = {
        "action": "query",
        "format": "json",
        "prop": "extracts",
        "explaintext": True,
        "redirects": True,
        "titles": "|".join(titles),
    }

    data_text = fetch_json(params_text)
    if not data_text:
        time.sleep(1.5)
        continue

    pages = data_text.get("query", {}).get("pages", {})
    for page_id, page_data in pages.items():
        if downloaded >= COUNT:
            break
        if str(page_id) == "-1" or "missing" in page_data:
            continue

        title = page_data.get("title", f"article_{page_id}")
        text = (page_data.get("extract") or "").strip()

        if len(text) < MIN_TEXT_LEN:
            continue

        filename = make_safe_filename(title, page_id)
        filepath = os.path.join(FOLDER, filename)

        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"{title}\n\n{text}")

        downloaded += 1
        print(f"[{downloaded}/{COUNT}] Сохранено: {filename}")

    time.sleep(0.5)