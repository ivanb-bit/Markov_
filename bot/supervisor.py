import os
import random
import aiohttp
import discord

from dotenv import load_dotenv
load_dotenv()

SUPERVISOR_TOKEN = os.getenv("SUPERVISOR_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
TARGET_BOT_ID = 1487201342954016939     # ID твоего марковского бота

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "openai/gpt-oss-20b"     # можно поменять на "openai/gpt-oss-120b" или "qwen/qwen3.8-27b"
CHECK_CHANCE = 0.5                    # доля проверяемых ответов (1.0 = каждый, 0.5 = каждый второй)
BOOST_CHANCE = 0.25                   # шанс бустануть удачный ответ (чтобы не спамить в чат)

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


async def is_reply_good(user_text: str, bot_reply: str) -> bool:
    system_prompt = (
        "Ты — строгий модератор, который обучает чат-бота на цепях Маркова. "
        "Оцени, подходит ли ответ бота по смыслу и грамматике к сообщению пользователя. "
        "Допускается лёгкий юмор или абсурд, но бессвязный набор слов, "
        "обрывки фраз или полный мимо кассы ответ нужно браковать. "
        "Ответь строго одним словом: YES или NO."
    )
    user_prompt = f"Сообщение пользователя: «{user_text}»\nОтвет бота: «{bot_reply}»"

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 256,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(GROQ_URL, headers=headers, json=payload, timeout=20) as resp:
                raw_text = await resp.text()
                print(f"[RAW {resp.status}] {raw_text}")
                if resp.status != 200:
                    return True

                data = await resp.json()
                msg = data["choices"][0]["message"]
                content = (msg.get("content") or "").strip().upper()

                if "NO" in content:
                    return False
                if "YES" in content:
                    return True

                print(f"[WARN] Непонятный ответ модели: {content!r}")
                return True
    except Exception as e:
        print(f"[ERR] Запрос упал: {type(e).__name__}: {e}")
        return True


@client.event
async def on_ready():
    print(f"Надзиратель {client.user} (Groq) заступил на смену.")


@client.event
async def on_message(message: discord.Message):
    if message.author.id != TARGET_BOT_ID:
        return

    if message.content.startswith((
        "Понял, больше так не буду",
        "Зафиксировал, подкрутил веса",
        "Пока мало данных",
        "Выучил ",
        "Ответь этой командой",
    )):
        return

    if not message.reference or not message.reference.message_id:
        return

    if random.random() > CHECK_CHANCE:
        return

    try:
        original_msg = await message.channel.fetch_message(message.reference.message_id)
    except discord.NotFound:
        return

    good = await is_reply_good(original_msg.clean_content, message.clean_content)

    if not good:
        await message.reply("!нак", mention_author=False)
    elif random.random() < BOOST_CHANCE:
        await message.reply("!буст", mention_author=False)


if __name__ == "__main__":
    client.run(SUPERVISOR_TOKEN)