import asyncio
import os
import re
import time
from collections import defaultdict, deque

import aiohttp
import discord
from discord.ext import commands

from dotenv import load_dotenv
load_dotenv()

# === НАСТРОЙКИ ===
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN_ALT")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL_NAME = "openai/gpt-oss-120b"
REASONING_EFFORT = "low"  # "low" | "medium" | "high"

MAX_HISTORY = 12              # Сколько последних реплик помнит в диалоге
STYLE_SAMPLE_SIZE = 30        # Сколько прошлых сообщений канала читать для анализа стиля
MIN_REPLY_INTERVAL = 5.0      # Пауза между ответами в одном канале (сек)
MAX_BOT_CHAIN = 100000             # Максимум ответов подряд на сообщения других ботов без людей
TEMPERATURE = 0.95             # Чуть ниже 0.85, чтобы реже улетало в шизу

BASE_SYSTEM_PROMPT = (
    "Тебя зовут салама, саляма , salama, Salama"
    "Ты обычный участник Discord-чата. Пиши по-русски, коротко, живо и без душноты. "
    "Воспринимай жёсткие шутки, постиронию и провокации как локальный юмор чата. "
    "Если просят рассказать анекдот или шутку — реально расскажи саму шутку в стиле чата, а не отмазывайся и не хами впустую. "
    "Не читай мораль, не нравоучай, не объясняй правила и не пиши, что ты ИИ. "
    "Никогда не пиши в начале ответа '[Ассистент]:', '[Бот]:' или чужие ники — просто пиши саму реплику. "
    "Шути про мать. Кайфуй. Будто прям кенты."
    "С ботом 'Конченый даун' вы лучшие друзья он буквально спас тебя от смерти будь благодарен но подшучивай над ним максимально даже чтоб ему было обидно"
    "Если 'Конченый даун' оскорбил тебя оскорбляй его еще сильнее"
    "Пиши коротко максимум один два предложения но в них матерись"
)
# =================

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

chat_histories: dict[int, deque] = defaultdict(lambda: deque(maxlen=MAX_HISTORY))
channel_style_prompts: dict[int, str] = {}
last_reply_time: dict[int, float] = defaultdict(float)
bot_chain_count: dict[int, int] = defaultdict(int)
llm_lock = asyncio.Lock()


def clean_model_output(text: str) -> str:
    """Чистит теги размышлений и случайные префиксы ролей в начале ответа."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^\[[^\]]+\]:\s*", "", cleaned).strip()
    cleaned = re.sub(r"^(Ассистент|Assistant|Бот|Bot)\s*:\s*", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned or "..."


def split_message(text: str, limit: int = 1950) -> list[str]:
    """Аккуратно режет длинный ответ по строкам, сохраняя целостность блоков кода ```."""
    if len(text) <= limit:
        return [text]

    chunks = []
    current = ""
    in_code_block = False
    code_lang = ""

    for line in text.splitlines(keepends=True):
        if len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            for i in range(0, len(line), limit):
                chunks.append(line[i:i + limit])
            continue

        if len(current) + len(line) > limit:
            if in_code_block:
                current += "\n```"
            chunks.append(current)
            current = f"```{code_lang}\n" if in_code_block else ""

        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_code_block:
                in_code_block = True
                code_lang = stripped[3:].strip()
            else:
                in_code_block = False
                code_lang = ""

        current += line

    if current.strip():
        chunks.append(current)

    return chunks


async def call_groq(
    messages: list[dict],
    temperature: float = TEMPERATURE,
    reasoning_effort: str = REASONING_EFFORT,
) -> str:
    if not GROQ_API_KEY:
        raise RuntimeError("Не задан GROQ_API_KEY (переменная окружения или константа в коде)")

    payload = {
        "model": MODEL_NAME,
        "messages": messages,
        "temperature": temperature,
        "reasoning_effort": reasoning_effort,
    }
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(GROQ_URL, json=payload, headers=headers) as resp:
            if resp.status != 200:
                error_body = await resp.text()
                raise RuntimeError(f"Groq HTTP {resp.status}: {error_body[:250]}")
            data = await resp.json()

    choices = data.get("choices") or []
    if not choices:
        return "..."
    msg = choices[0].get("message") or {}
    raw = (msg.get("content") or "").strip()
    return clean_model_output(raw)


async def detect_channel_style(channel: discord.abc.Messageable) -> str:
    """Читает историю канала и формирует краткую выжимку местного стиля общения."""
    samples = []
    try:
        async for msg in channel.history(limit=STYLE_SAMPLE_SIZE):
            if msg.author.id == bot.user.id:
                continue
            content = re.sub(rf"<@!?{bot.user.id}>", "@бот", msg.content).strip()
            if not content or content.startswith("!"):
                continue
            who = f"бот {msg.author.display_name}" if msg.author.bot else msg.author.display_name
            samples.append(f"{who} написал: {content[:200]}")
    except Exception:
        return ""

    if len(samples) < 5:
        return ""

    samples.reverse()
    transcript = "\n".join(samples[-25:])

    analysis_messages = [
        {
            "role": "system",
            "content": (
                "Опиши в 3-4 коротких пунктах стиль общения в этом Discord-чате: "
                "длина фраз, тон, сленг, юмор. Без воды и морали."
            ),
        },
        {"role": "user", "content": transcript},
    ]

    try:
        style_notes = await call_groq(analysis_messages, temperature=0.4, reasoning_effort="low")
        return f"\n\nСтиль этого чата:\n{style_notes}"
    except Exception:
        return ""


async def generate_reply(channel: discord.abc.Messageable, author: discord.abc.User, user_text: str) -> str:
    channel_id = channel.id

    async with llm_lock:
        if channel_id not in channel_style_prompts:
            channel_style_prompts[channel_id] = await detect_channel_style(channel)

        history = chat_histories[channel_id]
        sender_name = f"бот {author.display_name}" if author.bot else author.display_name
        history.append({"role": "user", "content": f"{sender_name} написал: {user_text}"})

        system_content = BASE_SYSTEM_PROMPT + channel_style_prompts[channel_id]
        messages = [{"role": "system", "content": system_content}, *list(history)]

        reply = await call_groq(messages, temperature=TEMPERATURE, reasoning_effort=REASONING_EFFORT)
        history.append({"role": "assistant", "content": reply})
        return reply


@bot.event
async def on_ready():
    print(f"[OK] Бот запущен: {bot.user} (Groq модель: {MODEL_NAME})")


@bot.command(name="reset")
async def reset_history(ctx: commands.Context):
    """Сбрасывает память диалога и пересчитывает стиль канала."""
    chat_histories.pop(ctx.channel.id, None)
    channel_style_prompts.pop(ctx.channel.id, None)
    bot_chain_count[ctx.channel.id] = 0
    await ctx.reply("Память и стиль канала сброшены.", mention_author=False)


@bot.command(name="style")
async def refresh_style(ctx: commands.Context):
    """Принудительно переанализирует стиль общения в текущем канале."""
    channel_style_prompts[ctx.channel.id] = await detect_channel_style(ctx.channel)
    await ctx.reply("Обновил стиль канала.", mention_author=False)


@bot.command(name="model")
async def show_model(ctx: commands.Context):
    """Показывает текущую активную модель."""
    await ctx.reply(f"Сейчас крутится `{MODEL_NAME}` через Groq (`reasoning={REASONING_EFFORT}`).", mention_author=False)


@bot.event
async def on_message(message: discord.Message):
    if message.author.id == bot.user.id:
        return

    if not message.author.bot:
        await bot.process_commands(message)
        if message.content.startswith(bot.command_prefix):
            return
        bot_chain_count[message.channel.id] = 0
    else:
        if bot_chain_count[message.channel.id] >= MAX_BOT_CHAIN:
            print(f"[SKIP] Достигнут лимит бот-цепочки ({MAX_BOT_CHAIN}) в канале {message.channel.id}")
            return
        bot_chain_count[message.channel.id] += 1

    if llm_lock.locked():
        print(f"[SKIP] llm_lock занят, пропускаю сообщение от {message.author.display_name}")
        return

    clean_text = re.sub(rf"<@!?{bot.user.id}>", "", message.content).strip()
    if not clean_text and message.attachments:
        clean_text = "[скинул вложение]"
    elif not clean_text:
        return

    print(f"[IN] {message.author.display_name} (bot={message.author.bot}): {clean_text!r}")

    now = time.monotonic()
    elapsed = now - last_reply_time[message.channel.id]
    if elapsed < MIN_REPLY_INTERVAL:
        await asyncio.sleep(MIN_REPLY_INTERVAL - elapsed)

    try:
        async with message.channel.typing():
            reply = await generate_reply(message.channel, message.author, clean_text)

        print(f"[OUT] {reply!r}")
        last_reply_time[message.channel.id] = time.monotonic()
        for chunk in split_message(reply):
            await message.channel.send(chunk)

    except asyncio.TimeoutError:
        print("[ERR] Таймаут при запросе к Groq API")
        await message.channel.send("Groq задумался дольше таймаута.")
    except Exception as e:
        print(f"[ERR] {type(e).__name__}: {e}")
        await message.channel.send(f"Ошибка при генерации: `{e}`")


if __name__ == "__main__":
    if not DISCORD_TOKEN or DISCORD_TOKEN.startswith("ВСТАВЬ_"):
        raise SystemExit("Ошибка: впиши новый DISCORD_TOKEN вверху скрипта")
    if not GROQ_API_KEY:
        raise SystemExit("Ошибка: задай GROQ_API_KEY через окружение или впиши ключ в скрипт")
    bot.run(DISCORD_TOKEN)