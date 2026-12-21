import asyncio
import json
import os
import random
import re
from collections import OrderedDict
from pathlib import Path
from time import monotonic
from urllib.parse import urlparse

import aiohttp
import discord
from discord.ext import commands

from dotenv import load_dotenv
load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
PARTNER_BOT_ID = os.getenv("MARKOV_PARTNER_BOT_ID", "").strip()
PARTNER_CHANNEL_ID = os.getenv("MARKOV_PARTNER_CHANNEL_ID", "").strip()
PARTNER_REPLY_LIMIT = 100000
PARTNER_IDLE_SECONDS = 60
PARTNER_REPLY_DELAY = 10
PREFIX = "!"
DB_FILE = str(Path(__file__).resolve().parent / "chain_clean.json")
GIF_DB_FILE = str(Path(__file__).resolve().parent / "gifs.json")
REPLY_CHANCE = 1          # шанс, что бот сам вставит реплику (0 = выключено)
GIF_CHANCE = 0.40         # шанс отправить гифку вместо текста при срабатывании ответа (0 = выключено)
SEED_CHANCE = 0.85        # шанс попробовать зацепиться за сид-слова из сообщения
SEED_COUNT = 3            # сколько сид-слов брать из сообщения
RARE_STATE_CHANCE = 0.65  # шанс выбрать редкое состояние вместо более частого/живого
TARGET_SENTENCES = 3    # целевое количество предложений в ответе
MAX_WORDS = 70            # жёсткий потолок слов на один ответ
HISTORY_BATCH_SIZE = 6    # по сколько сообщений склеивать при обучении истории
PUNISH_FACTOR = 0.8       # во сколько раз режется вес при наказании
BOOST_FACTOR = 1.5        # во сколько раз поднимается вес при бусте
MIN_WEIGHT = 0.2          # ниже этого переход удаляется
MAX_WEIGHT = 50.0         # потолок веса перехода
SAVE_EVERY = 50           # сохранять каждые N выученных блоков
SUPERVISOR_ID = 1133333113221677058

START, END = "\x02", "\x03"
URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
SENTENCE_END_RE = re.compile(r"[.!?…]+$")
GIF_HOSTS = ("tenor.com", "media.tenor.com", "giphy.com", "media.giphy.com", "i.giphy.com")
QUESTION_WORDS = {
    "кто", "что", "где", "куда", "откуда", "зачем",
    "почему", "как", "когда", "сколько", "чей", "какой",
}

intents = discord.Intents.default()
intents.message_content = True  # включить в Developer Portal -> Bot -> Privileged Intents
bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None)

chain: dict[str, dict[str, float]] = {}
gif_pool: list[str] = []
sent_paths: "OrderedDict[int, list]" = OrderedDict()  # id сообщения бота -> использованные переходы
learned_counter = 0
partner_reply_lock = asyncio.Lock()
partner_replies = 0
partner_last_message_at = None


def _atomic_write_json(path: str, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load():
    global chain, gif_pool
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            chain = json.load(f)
    if os.path.exists(GIF_DB_FILE):
        with open(GIF_DB_FILE, "r", encoding="utf-8") as f:
            loaded_gifs = json.load(f)
            if isinstance(loaded_gifs, list):
                gif_pool = [u for u in loaded_gifs if isinstance(u, str) and _is_valid_gif_url(u)]


def save():
    _atomic_write_json(DB_FILE, chain)
    _atomic_write_json(GIF_DB_FILE, gif_pool)


def _is_valid_gif_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip(".,!?()[]<>\"'"))
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    path_lower = parsed.path.lower()
    host_lower = parsed.netloc.lower()
    if path_lower.endswith(".gif"):
        return True
    return any(host_lower == h or host_lower.endswith("." + h) for h in GIF_HOSTS)


def extract_gif_urls(message: discord.Message) -> list[str]:
    """Достаёт ссылки на гифки из текста сообщения и вложений."""
    found: list[str] = []
    for raw_url in URL_RE.findall(message.content or ""):
        clean_url = raw_url.strip(".,!?()[]<>\"'")
        if _is_valid_gif_url(clean_url) and clean_url not in found:
            found.append(clean_url)
    for att in message.attachments:
        is_gif_att = (
            (att.content_type and "gif" in att.content_type.lower())
            or att.filename.lower().endswith(".gif")
        )
        if is_gif_att and _is_valid_gif_url(att.url) and att.url not in found:
            found.append(att.url)
    return found


def learn_gifs(urls: list[str]):
    """Добавляет новые гифки в отдельный пул без попадания в текстовую цепь."""
    if not urls:
        return
    changed = False
    for url in urls:
        if url not in gif_pool:
            gif_pool.append(url)
            changed = True
    if changed:
        _atomic_write_json(GIF_DB_FILE, gif_pool)


def _clean_text_for_chain(text: str) -> str:
    """Убирает URL, чтобы ссылки не ломали марковскую цепь."""
    without_urls = URL_RE.sub("", text)
    return " ".join(without_urls.split())


def learn(text: str):
    global learned_counter
    cleaned = _clean_text_for_chain(text)
    words = cleaned.split()
    if not words:
        return
    tokens = [START, START] + words + [END]
    for a, b, nxt in zip(tokens, tokens[1:], tokens[2:]):
        nxts = chain.setdefault(f"{a} {b}", {})
        nxts[nxt] = nxts.get(nxt, 0.0) + 1.0
    learned_counter += 1
    if learned_counter % SAVE_EVERY == 0:
        save()


def pick_gif(query: str | None = None) -> str | None:
    """Выбирает гифку из пула, при наличии запроса пробует подобрать по подстроке в URL."""
    if not gif_pool:
        return None
    if query:
        q = query.strip().lower()
        matched = [u for u in gif_pool if q in u.lower()]
        if matched:
            return random.choice(matched)
    return random.choice(gif_pool)


def _state_branch_score(key: str) -> float:
    """Оценивает, насколько живое и ветвистое состояние в цепи."""
    nxts = chain.get(key)
    if not nxts:
        return 0.0
    end_weight = nxts.get(END, 0.0)
    total_weight = sum(nxts.values())
    branch_bonus = len(nxts) * 1.5
    return max(0.1, total_weight + branch_bonus - end_weight * 0.5)


def _score_seed_word(word: str, is_first_word: bool) -> float:
    """Даёт приоритет более содержательным и вопросительным словам."""
    score = 1.0
    if len(word) >= 5:
        score += 2.0
    elif len(word) == 4:
        score += 0.8
    else:
        score -= 0.4

    if is_first_word and word in QUESTION_WORDS:
        score += 2.5
    elif word in QUESTION_WORDS:
        score += 1.0

    return max(score, 0.1)


def find_seed_states(seed: str) -> list[tuple[tuple[str, str], float]]:
    """Ищет в цепи состояния (a, b), где встречается сид-слово."""
    matches: list[tuple[tuple[str, str], float]] = []
    for key in chain:
        if START in key or END in key:
            continue
        parts = key.split(" ", 1)
        if len(parts) != 2:
            continue
        a, b = parts
        if a.lower() == seed or b.lower() == seed:
            score = _state_branch_score(key)
            if score > 0:
                matches.append(((a, b), score))
    return matches


def _filter_states_for_word(
    states: list[tuple[tuple[str, str], float]],
) -> list[tuple[tuple[str, str], float]]:
    common_states = [(pair, sc) for pair, sc in states if sc >= 2.5]
    rare_states = [(pair, sc) for pair, sc in states if sc < 2.5]
    if common_states and rare_states:
        return rare_states if random.random() < RARE_STATE_CHANCE else common_states
    return common_states or rare_states


def pick_seed_words(
    source_text: str,
    count: int = SEED_COUNT,
) -> tuple[list[str], list[tuple[tuple[str, str], float]]]:
    """Выбирает до нескольких сид-слов и собирает их состояния с сохранением максимального веса."""
    cleaned = re.sub(r"<@!?\d+>", "", URL_RE.sub("", source_text)).lower()
    raw_words = [w.strip(".,!?\"'()[]{}:;") for w in cleaned.split()]

    candidates = [w for w in raw_words if len(w) >= 3] or [w for w in raw_words if w]
    if not candidates:
        return [], []

    unique_words = list(dict.fromkeys(candidates))
    weighted_words: list[tuple[str, list[tuple[tuple[str, str], float]], float]] = []

    for w in unique_words:
        states = find_seed_states(w)
        if not states:
            continue
        is_first = (w == candidates[0])
        word_weight = _score_seed_word(w, is_first)
        weighted_words.append((w, states, word_weight))

    if not weighted_words:
        fallback = random.sample(unique_words, k=min(count, len(unique_words)))
        return fallback, []

    chosen_entries = []
    available = list(weighted_words)
    for _ in range(min(count, len(available))):
        picked = random.choices(
            available,
            weights=[item[2] for item in available],
            k=1,
        )[0]
        chosen_entries.append(picked)
        available.remove(picked)

    chosen_words = [item[0] for item in chosen_entries]
    best_scores: dict[tuple[str, str], float] = {}

    for _, states, _ in chosen_entries:
        for pair, sc in _filter_states_for_word(states):
            if pair not in best_scores or sc > best_scores[pair]:
                best_scores[pair] = sc

    combined_states = list(best_scores.items())
    return chosen_words, combined_states


def _count_sentences(words: list[str]) -> int:
    return sum(1 for w in words if SENTENCE_END_RE.search(w))


def _pick_sentence_starter() -> tuple[str, str]:
    """Ищет в базе состояние (a, b), похожее на начало нового предложения."""
    starters = []
    for key in chain:
        if START in key or END in key:
            continue
        parts = key.split(" ", 1)
        if len(parts) == 2 and parts[0][:1].isupper():
            starters.append((parts[0], parts[1]))
    if starters:
        return random.choice(starters)
    return START, START


def _ensure_sentence_break(out: list[str]):
    """Ставит точку в конце последнего слова, если фраза оборвалась без знака конца."""
    if out and not SENTENCE_END_RE.search(out[-1]):
        out[-1] = out[-1].rstrip(",;:-") + "."


def generate(
    target_sentences: int = TARGET_SENTENCES,
    max_words: int = MAX_WORDS,
    seed_text: str | None = None,
):
    """Генерирует компактный связный текст из ~target_sentences предложений."""
    use_seed = bool(seed_text) and random.random() < SEED_CHANCE
    seed_words, seed_states = pick_seed_words(seed_text, SEED_COUNT) if use_seed else ([], [])

    if seed_words:
        print(f"[SEED] words={seed_words}, states={len(seed_states)}")

    state_pairs = [st for st, _ in seed_states]
    state_weights = [sc for _, sc in seed_states]

    for attempt in range(10):
        out: list[str] = []
        path: list[tuple[str, str]] = []

        if state_pairs and attempt < 7:
            a, b = random.choices(state_pairs, weights=state_weights)[0]
            out.extend([a, b])
        else:
            a, b = _pick_sentence_starter()
            if a != START:
                out.extend([a, b])

        while len(out) < max_words:
            key = f"{a} {b}"
            nxts = chain.get(key)
            if not nxts:
                break

            sentences_now = _count_sentences(out)
            candidates = dict(nxts)

            # Не даём оборваться на самом первом предложении, если есть куда пойти дальше
            if sentences_now < max(1, target_sentences - 1) and END in candidates and len(candidates) > 1:
                del candidates[END]

            nxt = random.choices(list(candidates), weights=list(candidates.values()))[0]
            path.append((key, nxt))

            if nxt == END:
                break

            out.append(nxt)
            a, b = b, nxt

            if _count_sentences(out) >= target_sentences and SENTENCE_END_RE.search(nxt):
                break

        min_sentences = max(1, target_sentences - 1)
        if _count_sentences(out) >= min_sentences and len(out) >= 10:
            _ensure_sentence_break(out)
            text = " ".join(out)
            if text:
                text = text[0].upper() + text[1:]
            return text, path

    return None, []


async def _safe_reply(target_message: discord.Message, content: str):
    try:
        return await target_message.reply(
            content[:1950],
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
        print(f"[SEND_ERR] Не удалось отправить ответ: {exc}")
        return None


async def speak(
    target_message: discord.Message,
    force_text: bool = False,
    custom_seed: str | None = None,
    quiet_if_empty: bool = False,
) -> bool:
    if not force_text and gif_pool and random.random() < GIF_CHANCE:
        gif_url = pick_gif(target_message.clean_content)
        if gif_url:
            return await _safe_reply(target_message, gif_url) is not None

    seed = custom_seed if custom_seed is not None else target_message.clean_content
    text, path = generate(target_sentences=TARGET_SENTENCES, max_words=MAX_WORDS, seed_text=seed)
    if not text:
        if not quiet_if_empty:
            await _safe_reply(target_message, "Пока мало данных, я ещё ничего не выучил.")
        return False

    msg = await _safe_reply(target_message, text)
    if msg is not None:
        sent_paths[msg.id] = path
        while len(sent_paths) > 500:
            sent_paths.popitem(last=False)
    return msg is not None


async def reply_to_partner(message: discord.Message):
    global partner_replies, partner_last_message_at
    content = message.clean_content.strip()
    if (
        message.author == bot.user
        or str(message.author.id) != PARTNER_BOT_ID
        or str(message.channel.id) != PARTNER_CHANNEL_ID
        or not content
        or content.startswith(PREFIX)
    ):
        return

    now = monotonic()
    if partner_last_message_at is None or now - partner_last_message_at >= PARTNER_IDLE_SECONDS:
        partner_replies = 0
    partner_last_message_at = now

    if partner_reply_lock.locked() or partner_replies >= PARTNER_REPLY_LIMIT:
        return
    async with partner_reply_lock:
        await asyncio.sleep(PARTNER_REPLY_DELAY)
        if await speak(message, force_text=True, quiet_if_empty=True):
            partner_replies += 1


@bot.event
async def on_ready():
    print(f"Вошёл как {bot.user}, состояний в базе: {len(chain)}, гифок: {len(gif_pool)}")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        if message.author.id == SUPERVISOR_ID and message.content.strip().startswith(
            (
                f"{PREFIX}punish", f"{PREFIX}нак", f"{PREFIX}наказать",
                f"{PREFIX}boost", f"{PREFIX}буст", f"{PREFIX}бустануть",
            )
        ):
            ctx = await bot.get_context(message)
            if ctx.command is not None:
                await bot.invoke(ctx)
        else:
            await reply_to_partner(message)
        return

    await bot.process_commands(message)
    if message.content.startswith(PREFIX):
        return

    gif_urls = extract_gif_urls(message)
    if gif_urls:
        learn_gifs(gif_urls)

    learn(message.clean_content)

    if bot.user in message.mentions or random.random() < REPLY_CHANCE:
        await speak(message)


@bot.command(name="text", aliases=["абзац", "факт"])
async def text_cmd(ctx: commands.Context, *, topic: str | None = None):
    """Генерирует компактный связный текст (можно указать тему/слова)."""
    await speak(ctx.message, force_text=True, custom_seed=topic or "")


@bot.command(name="gif", aliases=["гиф"])
async def gif_cmd(ctx: commands.Context, *, query: str | None = None):
    """Отправляет гифку из пула (можно указать слово для поиска по URL)."""
    gif_url = pick_gif(query)
    if not gif_url:
        return await ctx.reply("В пуле пока нет гифок — кинь в чат пару `.gif` или Tenor/Giphy ссылок.", mention_author=False)
    await _safe_reply(ctx.message, gif_url)


@bot.command(name="punish", aliases=["наказать", "нак"])
async def punish(ctx: commands.Context):
    """Ответь этой командой на сообщение бота, чтобы наказать его."""
    ref = ctx.message.reference
    if not ref or ref.message_id not in sent_paths:
        return await ctx.reply("Ответь этой командой на моё недавнее сообщение.", mention_author=False)
    path = sent_paths.pop(ref.message_id)
    for key, nxt in path:
        nxts = chain.get(key)
        if not nxts or nxt not in nxts:
            continue
        nxts[nxt] *= PUNISH_FACTOR
        if nxts[nxt] < MIN_WEIGHT:
            del nxts[nxt]
        if not nxts:
            del chain[key]
    save()
    await ctx.reply("Понял, больше так не буду 😔", mention_author=False)


@bot.command(name="boost", aliases=["буст", "бустануть"])
async def boost(ctx: commands.Context):
    """Ответь этой командой на удачное сообщение бота, чтобы усилить переходы."""
    ref = ctx.message.reference
    if not ref or ref.message_id not in sent_paths:
        return await ctx.reply("Ответь этой командой на моё недавнее сообщение.", mention_author=False)
    path = sent_paths[ref.message_id]
    updated = 0
    for key, nxt in path:
        nxts = chain.get(key)
        if not nxts or nxt not in nxts:
            continue
        nxts[nxt] = min(MAX_WEIGHT, nxts[nxt] * BOOST_FACTOR)
        updated += 1
    save()
    await ctx.reply(f"Зафиксировал, подкрутил веса ({updated} переходов) 🔥", mention_author=False)


@bot.command(name="learn_history")
@commands.has_permissions(administrator=True)
async def learn_history(ctx: commands.Context, limit: int = 1000):
    """Выучить старые сообщения канала пачками, чтобы формировались длинные цепочки."""
    n = 0
    buffer: list[str] = []

    async for m in ctx.channel.history(limit=limit):
        if m.author.bot or m.content.startswith(PREFIX):
            continue
        found_gifs = extract_gif_urls(m)
        if found_gifs:
            learn_gifs(found_gifs)

        cleaned = _clean_text_for_chain(m.clean_content)
        if cleaned:
            if not SENTENCE_END_RE.search(cleaned):
                cleaned += "."
            buffer.append(cleaned)
            n += 1

        if len(buffer) >= HISTORY_BATCH_SIZE:
            buffer.reverse()
            learn(" ".join(buffer))
            buffer.clear()

    if buffer:
        buffer.reverse()
        learn(" ".join(buffer))

    save()
    await ctx.reply(f"Выучил {n} сообщений (гифок в пуле: {len(gif_pool)}).", mention_author=False)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Задай токен в скрипте или через переменную окружения DISCORD_TOKEN")
    load()
    try:
        bot.run(TOKEN)
    finally:
        save()
