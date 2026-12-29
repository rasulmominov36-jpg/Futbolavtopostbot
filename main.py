import asyncio
import os
import re
import json
import time
import random
from datetime import datetime, timedelta
import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton
)
from telethon import TelegramClient, events
from telethon.tl.functions.messages import ImportChatInviteRequest
from telethon.tl.types import MessageEntityCustomEmoji

# ================= SOZLAMALAR =================
BOT_TOKEN = "9298002719:AAEshCrGLZq-H2YB3uzUL74v6lgqiOnSMU4"
BOT_USERNAME = "FutbolAvtoPostAgent"
API_ID = 35763655
API_HASH = "a5f9e077bc0efeb943cbcc9e7a47c5ce"

ADMIN_ID = 7751663775
CARD_NUMBER = "5614 6835 8788 6177"
CARD_OWNER = "RASULJON MOMINOV"
CARD_BOT_USERNAME = "CardXabarBot"

# Yangilangan obuna tariflari: kalit -> (nomi, kunlar, narx)
SUB_PLANS = {
    "sub_2":  ("2 kunlik tarif", 2, 10000),
    "sub_6":  ("6 kunlik tarif", 6, 25000),
    "sub_7":  ("1 haftalik tarif", 7, 30000),
    "sub_10": ("10 kunlik tarif", 10, 40000),
    "sub_30": ("1 oylik tarif", 30, 100000),
}

EXTRA_CHANNEL_PRICE = 1000     # 6-kanaldan boshlab har bir qo'shimcha kanal narxi
FREE_CHANNELS_LIMIT = 5        # Har bir obunachiga 5 ta tekin kanal
TRIAL_DAYS = 5                 # Yangi kirganlarga 5 kun bepul obuna
MAX_POSTS = 10
MAX_SEND_COUNT = 30

DB_NAME = "futbol_bot.db"

# ================= PREMIUM EMOJI ID LAR =================
EMOJI_CHANNEL   = "5972335630644943766"  # megafon / kanal
EMOJI_ADMIN     = "5974411495713294659"  # shesterenka / admin
EMOJI_STAR      = "5974236196623098000"  # yulduz / obuna
EMOJI_POST      = "5974361382034874415"  # hujjat / post
EMOJI_STATS     = "5974263637169152381"  # statistika
EMOJI_INFO      = "5974037906572974922"  # info (i) / yordam
EMOJI_TRASH     = "5974547070650948587"  # axlat qutisi
EMOJI_CANCEL    = "5971815857997750999"  # qizil X
EMOJI_CHECK     = "5974572161849892294"  # yashil galochka
EMOJI_PLUS      = "5974499104456187940"  # plus (+)
EMOJI_SEND      = "5971961886885813704"  # telegram samolyot

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# Bitta userbot: ham @CardXabarBot o'qiydi, ham Premium emojili post va pechat tashlaydi
userbot = TelegramClient("card_session", API_ID, API_HASH)


# ================= HOLATLAR (FSM) =================
class BotStates(StatesGroup):
    add_channel = State()
    add_post = State()
    set_interval = State()
    set_count = State()
    set_start_time = State()
    set_auto_delete = State()
    set_pechat_text = State()
    admin_give_sub_id = State()
    admin_give_sub_days = State()
    admin_give_ch = State()
    admin_broadcast = State()


# ================= MA'LUMOTLAR BAZASI =================
async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                sub_until INTEGER DEFAULT 0,
                extra_channels INTEGER DEFAULT 0,
                trial_used INTEGER DEFAULT 0,
                sub_plan TEXT DEFAULT ''
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                channel_id INTEGER,
                title TEXT,
                pechat_text TEXT DEFAULT '',
                pechat_entities TEXT DEFAULT '',
                pechat_enabled INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                from_chat_id INTEGER,
                message_id INTEGER,
                msg_type TEXT,
                text_content TEXT,
                entities_json TEXT,
                file_id TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS sent_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                channel_id INTEGER,
                message_id INTEGER,
                sent_at INTEGER
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                amount INTEGER UNIQUE,
                pay_type TEXT,
                created_at INTEGER,
                status TEXT DEFAULT 'pending'
            )
        """)
        await db.commit()

        for col_def in [
            "ALTER TABLE users ADD COLUMN trial_used INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN sub_plan TEXT DEFAULT ''",
            "ALTER TABLE channels ADD COLUMN pechat_text TEXT DEFAULT ''",
            "ALTER TABLE channels ADD COLUMN pechat_entities TEXT DEFAULT ''",
            "ALTER TABLE channels ADD COLUMN pechat_enabled INTEGER DEFAULT 0",
            "ALTER TABLE posts ADD COLUMN msg_type TEXT",
            "ALTER TABLE posts ADD COLUMN text_content TEXT",
            "ALTER TABLE posts ADD COLUMN entities_json TEXT",
            "ALTER TABLE posts ADD COLUMN file_id TEXT",
        ]:
            try:
                await db.execute(col_def)
                await db.commit()
            except Exception:
                pass


async def create_unique_payment(user_id: int, base_amount: int, pay_type: str) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        expire = int(time.time()) - 1200
        await db.execute("DELETE FROM payments WHERE status = 'pending' AND created_at < ?", (expire,))
        while True:
            amount = base_amount + random.randint(1, 99)
            cur = await db.execute("SELECT 1 FROM payments WHERE amount = ? AND status = 'pending'", (amount,))
            if not await cur.fetchone():
                await db.execute(
                    "INSERT INTO payments (user_id, amount, pay_type, created_at, status) VALUES (?, ?, ?, ?, 'pending')",
                    (user_id, amount, pay_type, int(time.time()))
                )
                await db.commit()
                return amount


# ================= RANGLI VA PREMIUM EMOJILI MENYULAR =================
def main_menu(user_id: int = 0):
    keyboard = [
        [
            KeyboardButton(text="Kanal qo‘shish", style="success", icon_custom_emoji_id=EMOJI_PLUS),
            KeyboardButton(text="Kanallarim", style="primary", icon_custom_emoji_id=EMOJI_CHANNEL),
        ],
        [
            KeyboardButton(text="Post qo‘shish (10 tagacha)", style="primary", icon_custom_emoji_id=EMOJI_POST),
            KeyboardButton(text="Postlarni tozalash", style="danger", icon_custom_emoji_id=EMOJI_TRASH),
        ],
        [
            KeyboardButton(text="Avto-postni boshlash", style="success", icon_custom_emoji_id=EMOJI_SEND),
            KeyboardButton(text="Yuborilganlarni o‘chirish", style="danger", icon_custom_emoji_id=EMOJI_TRASH),
        ],
        [
            KeyboardButton(text="Avto-Imzo (Pechat)", style="primary", icon_custom_emoji_id=EMOJI_CHECK),
            KeyboardButton(text="Obuna / To‘lov", style="success", icon_custom_emoji_id=EMOJI_STAR),
        ],
        [
            KeyboardButton(text="Qanday ishlaydi?", style="primary", icon_custom_emoji_id=EMOJI_INFO),
        ]
    ]
    if user_id == ADMIN_ID:
        keyboard.append([
            KeyboardButton(text="Admin panel", style="danger", icon_custom_emoji_id=EMOJI_ADMIN)
        ])
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def cancel_menu():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="Bekor qilish", style="danger", icon_custom_emoji_id=EMOJI_CANCEL)]],
        resize_keyboard=True
    )


def admin_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="Statistika", callback_data="adm_stats", style="primary", icon_custom_emoji_id=EMOJI_STATS),
            InlineKeyboardButton(text="Oxirgi to‘lovlar", callback_data="adm_payments", style="success", icon_custom_emoji_id=EMOJI_CHECK),
        ],
        [
            InlineKeyboardButton(text="Obuna berish (kun bilan)", callback_data="adm_give_sub", style="success", icon_custom_emoji_id=EMOJI_STAR),
            InlineKeyboardButton(text="+1 kanal berish", callback_data="adm_give_ch", style="primary", icon_custom_emoji_id=EMOJI_PLUS),
        ],
        [
            InlineKeyboardButton(text="Rassilka (E'lon yuborish)", callback_data="adm_broadcast", style="danger", icon_custom_emoji_id=EMOJI_CHANNEL),
        ]
    ])


# ================= BEKOR QILISH =================
@dp.message(F.text == "Bekor qilish")
async def cancel_action(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Amal bekor qilindi. Asosiy menyu:", reply_markup=main_menu(message.from_user.id))


# ================= START, YORDAM VA OBUNA =================
@dp.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    now = int(time.time())
    gift_text = ""

    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute("SELECT sub_until, trial_used FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        trial_until = now + (TRIAL_DAYS * 24 * 60 * 60)

        if not row:
            await db.execute(
                "INSERT INTO users (user_id, sub_until, extra_channels, trial_used, sub_plan) VALUES (?, ?, 0, 1, ?)",
                (user_id, trial_until, f"Bepul sinov ({TRIAL_DAYS} kun)")
            )
            await db.commit()
            left_dt = datetime.fromtimestamp(trial_until).strftime("%d.%m.%Y %H:%M")
            gift_text = (
                f"🎁 <b>Tabriklaymiz!</b> Sizga <b>{TRIAL_DAYS} kunlik BEPUL</b> avto-post obunasi berildi "
                f"(<b>{left_dt}</b> gacha)!\n\n"
            )
        elif (row[1] or 0) == 0:
            current_until = row[0] or 0
            new_until = max(current_until, trial_until)
            await db.execute(
                "UPDATE users SET sub_until = ?, trial_used = 1, sub_plan = ? WHERE user_id = ?",
                (new_until, f"Bepul sinov ({TRIAL_DAYS} kun)", user_id)
            )
            await db.commit()
            left_dt = datetime.fromtimestamp(new_until).strftime("%d.%m.%Y %H:%M")
            gift_text = (
                f"🎁 <b>Tabriklaymiz!</b> Sizga <b>{TRIAL_DAYS} kunlik BEPUL</b> avto-post obunasi berildi "
                f"(<b>{left_dt}</b> gacha)!\n\n"
            )

    await message.answer(
        f"⚽️ <b>Futbol kanallar uchun avto-post va avto-imzo botga xush kelibsiz!</b>\n\n"
        f"{gift_text}"
        f"💎 <b>Yangi arzonlashtirilgan tariflar ({FREE_CHANNELS_LIMIT} tagacha kanal bepul):</b>\n"
        f"• 2 kunlik tarif: <b>10 000 so‘m</b>\n"
        f"• 6 kunlik tarif: <b>25 000 so‘m</b>\n"
        f"• 1 haftalik tarif (7 kun): <b>30 000 so‘m</b>\n"
        f"• 10 kunlik tarif: <b>40 000 so‘m</b>\n"
        f"• 1 oylik tarif (30 kun): <b>100 000 so‘m</b>\n\n"
        f"• 6-kanaldan boshlab har biri: <b>{EXTRA_CHANNEL_PRICE:,} so‘m</b>\n"
        f"• <b>Avto-Imzo (Pechat)</b> funksiyasi — <b>butunlay BEPUL!</b> (har bir kanalga alohida + Premium emoji)\n"
        f"• 10 xil post (Premium emojilar saqlanadi)\n"
        f"• Yuborilgan postlarni bitta tugma bilan o‘chirish\n\n"
        f"Kerakli bo‘limni tanlang:",
        reply_markup=main_menu(user_id),
        parse_mode="HTML"
    )


@dp.message(Command("yordam"))
@dp.message(F.text == "Qanday ishlaydi?")
async def cmd_help(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "📖 <b>Botdan foydalanish qo‘llanmasi</b>\n\n"
        "<b>1-qadam: Kanalni ulash («Kanal qo‘shish»)</b>\n"
        "• Botni kanalingizga <b>admin</b> qiling va quyidagi huquqlarni yoqing:\n"
        "   ✅ <b>Xabar yuborish</b>\n"
        "   ✅ <b>Xabarlarni tahrirlash</b> (Avto-Imzo qo‘shish uchun)\n"
        "   ✅ <b>Xabarlarni o‘chirish</b> (faqat bot yuborgan postlarni tozalash uchun)\n"
        "   ✅ <b>Yangi adminlar qo‘shish</b> (Premium texnik profil uchun)\n"
        "   ✅ <b>Taklif havolalari</b> (yopiq kanallar uchun)\n"
        "• «Kanal qo‘shish» tugmasini bosib kanallaringizdan xabar uzating.\n\n"
        "<b>2-qadam: Avto-Imzo / Pechat (butunlay BEPUL)</b>\n"
        "• Asosiy menyudan <b>«Avto-Imzo (Pechat)»</b> bo‘limiga kiring va kerakli kanalni tanlang.\n"
        "• Har bir kanalga o‘zining alohida imzosini (Premium emojilar bilan) qo‘ying.\n"
        "• Agar post ichida begona havola (reklama) bo‘lsa, unga tegmaydi!\n\n"
        "<b>3-qadam: Avto-post</b>\n"
        "• «Post qo‘shish» orqali 10 tagacha post saqlang va «Avto-postni boshlash» ni bosing.\n\n"
        "<b>4-qadam: Obuna va narxlar (Avto-Post uchun)</b>\n"
        "• Yangi kirganlarga <b>5 kun bepul</b> sinov beriladi.\n"
        "• 2 kun: <b>10 000</b> | 6 kun: <b>25 000</b> | 7 kun: <b>30 000</b> | 10 kun: <b>40 000</b> | 30 kun: <b>100 000</b> so‘m.",
        reply_markup=main_menu(message.from_user.id),
        parse_mode="HTML"
    )


# ================= YORDAMCHI: ENTITYLARNI SAQLASH =================
def entities_to_json(entities) -> str:
    if not entities:
        return ""
    return json.dumps([e.model_dump(mode="json") for e in entities])


# ================= AVTO-IMZO (PECHAT) MENYUSI =================
def pechat_channel_menu(ch_db_id: int, is_enabled: bool):
    toggle_text = "Pauza qilish" if is_enabled else "Yoqish"
    toggle_style = "danger" if is_enabled else "success"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="Imzo (pechat) qo‘shish / tahrirlash",
                callback_data=f"pch_edit_{ch_db_id}",
                style="primary",
                icon_custom_emoji_id=EMOJI_POST
            )
        ],
        [
            InlineKeyboardButton(
                text=toggle_text,
                callback_data=f"pch_toggle_{ch_db_id}",
                style=toggle_style,
                icon_custom_emoji_id=EMOJI_CHECK if not is_enabled else EMOJI_CANCEL
            ),
            InlineKeyboardButton(
                text="Imzoni o‘chirish",
                callback_data=f"pch_clear_{ch_db_id}",
                style="danger",
                icon_custom_emoji_id=EMOJI_TRASH
            ),
        ],
        [
            InlineKeyboardButton(
                text="⬅️ Kanallar ro‘yxatiga qaytish",
                callback_data="pch_back",
                style="primary"
            )
        ]
    ])


async def send_pechat_channels_list(target, user_id: int, edit: bool = False):
    async with aiosqlite.connect(DB_NAME) as db:
        rows = await (await db.execute(
            "SELECT id, title, pechat_enabled, pechat_text FROM channels WHERE user_id = ?",
            (user_id,)
        )).fetchall()

    if not rows:
        text = (
            "🔖 <b>Avto-Imzo (Pechat) nima?</b>\n"
            "Kanalingizga qanday post tashlasangiz ham, bot uning eng tagiga kanalingiz nomi va havolasini o‘zi avtomatik qo‘shib qo‘yadi (butunlay BEPUL).\n\n"
            "❗️ Ishlatish uchun avval <b>«Kanal qo‘shish»</b> orqali kamida 1 ta kanal ulang."
        )
        if edit:
            return await target.edit_text(text, parse_mode="HTML")
        return await target.answer(text, reply_markup=main_menu(user_id), parse_mode="HTML")

    buttons = []
    for db_id, title, enabled, ptext in rows:
        status_icon = "🟢" if (enabled and ptext) else "⚪️"
        buttons.append([
            InlineKeyboardButton(
                text=f"{status_icon} {title}",
                callback_data=f"pch_select_{db_id}",
                style="primary"
            )
        ])

    text = (
        "🔖 <b>Avto-Imzo (Pechat) — Kanal tanlang</b>\n\n"
        "💡 <b>Bu nima?</b>\n"
        "Kanalingizga chiqqan har bir yangi post (rasm, video, matn) tagiga o‘zingiz kiritgan imzo/havolani avtomatik qo‘shadi.\n"
        "<i>Masalan: «👉 @JonimFutbolim — tezkor yangiliklar!»</i>\n\n"
        "• Tarif: <b>🎁 Butunlay BEPUL</b>\n"
        "• <b>Premium emojilar</b> bilan ham ishlaydi\n"
        "• Begona havolali reklamalarga tegmaydi\n\n"
        "Sozlash uchun kanalni tanlang:"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    if edit:
        await target.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.message(F.text.in_(["Avto-Imzo (Pechat)", "Avto-Pechat"]))
async def show_pechat_menu(message: Message, state: FSMContext):
    await state.clear()
    await send_pechat_channels_list(message, message.from_user.id, edit=False)


@dp.callback_query(F.data == "pch_back")
async def pechat_back_to_list(call: CallbackQuery):
    await send_pechat_channels_list(call.message, call.from_user.id, edit=True)


@dp.callback_query(F.data.startswith("pch_select_"))
async def pechat_select_channel(call: CallbackQuery):
    ch_db_id = int(call.data.replace("pch_select_", ""))
    user_id = call.from_user.id

    async with aiosqlite.connect(DB_NAME) as db:
        row = await (await db.execute(
            "SELECT title, pechat_text, pechat_enabled FROM channels WHERE id = ? AND user_id = ?",
            (ch_db_id, user_id)
        )).fetchone()

    if not row:
        return await call.answer("Kanal topilmadi.", show_alert=True)

    title, ptext, penabled = row
    is_enabled = bool(penabled)
    status_line = "🟢 <b>Yoqilgan</b>" if is_enabled else "🔴 <b>Pauzada (o‘chiq)</b>"
    preview = ptext if ptext else "<i>Hali imzo (pechat) kiritilmagan</i>"

    await call.message.edit_text(
        f"🔖 <b>Kanal: {title}</b>\n\n"
        f"• Holati: {status_line}\n\n"
        f"📝 <b>Hozirgi imzo (pechat) matni:</b>\n{preview}\n\n"
        f"ℹ️ <i>Begona havola (<code>http</code>, <code>t.me</code>, <code>@</code>) bor postlarga imzo qo‘yilmaydi.</i>",
        reply_markup=pechat_channel_menu(ch_db_id, is_enabled),
        parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("pch_edit_"))
async def pechat_edit_start(call: CallbackQuery, state: FSMContext):
    ch_db_id = int(call.data.replace("pch_edit_", ""))
    await state.set_state(BotStates.set_pechat_text)
    await state.update_data(pechat_ch_db_id=ch_db_id)
    await call.message.answer(
        "✍️ Ushbu kanal postlari tagiga qo‘shiladigan <b>imzo (pechat) matnini</b> yuboring.\n"
        "<i>(Premium emojilar ham qo‘llab-quvvatlanadi!)</i>",
        reply_markup=cancel_menu(),
        parse_mode="HTML"
    )


@dp.message(BotStates.set_pechat_text)
async def pechat_edit_save(message: Message, state: FSMContext):
    if not message.text:
        return await message.answer("❌ Iltimos, faqat matn (yoki Premium emojili matn) yuboring.")

    data = await state.get_data()
    ch_db_id = data.get("pechat_ch_db_id")
    user_id = message.from_user.id

    pechat_html = message.html_text.strip()
    entities_raw = entities_to_json(message.entities)

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE channels SET pechat_text = ?, pechat_entities = ?, pechat_enabled = 1 WHERE id = ? AND user_id = ?",
            (pechat_html, entities_raw, ch_db_id, user_id)
        )
        await db.commit()

    await state.clear()
    await message.answer(
        f"✅ <b>Avto-Imzo (Pechat) saqlandi va yoqildi!</b>\n\n{pechat_html}",
        reply_markup=main_menu(user_id),
        parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("pch_toggle_"))
async def pechat_toggle(call: CallbackQuery):
    ch_db_id = int(call.data.replace("pch_toggle_", ""))
    user_id = call.from_user.id

    async with aiosqlite.connect(DB_NAME) as db:
        row = await (await db.execute(
            "SELECT pechat_text, pechat_enabled FROM channels WHERE id = ? AND user_id = ?",
            (ch_db_id, user_id)
        )).fetchone()
        if not row or not row[0]:
            return await call.answer("Avval imzo matnini qo‘shing!", show_alert=True)
        new_state = 0 if row[1] else 1
        await db.execute(
            "UPDATE channels SET pechat_enabled = ? WHERE id = ? AND user_id = ?",
            (new_state, ch_db_id, user_id)
        )
        await db.commit()

    state_word = "yoqildi 🟢" if new_state else "pauzaga qo‘yildi 🔴"
    await call.answer(f"Avto-Imzo {state_word}", show_alert=True)
    await call.message.edit_reply_markup(reply_markup=pechat_channel_menu(ch_db_id, bool(new_state)))


@dp.callback_query(F.data.startswith("pch_clear_"))
async def pechat_clear(call: CallbackQuery):
    ch_db_id = int(call.data.replace("pch_clear_", ""))
    user_id = call.from_user.id

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE channels SET pechat_text = '', pechat_entities = '', pechat_enabled = 0 WHERE id = ? AND user_id = ?",
            (ch_db_id, user_id)
        )
        await db.commit()

    await call.answer("Ushbu kanal imzosi o‘chirildi!", show_alert=True)
    await send_pechat_channels_list(call.message, user_id, edit=True)


# ================= OBUNA VA AVTO-TO‘LOV =================
@dp.message(F.text == "Obuna / To‘lov")
async def show_sub(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    if user_id == ADMIN_ID:
        return await message.answer(
            "👑 <b>Siz admin (VIP) siz!</b>\n\n"
            "• Obuna muddati: <b>Cheksiz</b>\n"
            "• Kanal limiti: <b>Cheksiz</b>\n"
            "• Avto-Imzo (Pechat): <b>Cheksiz (bepul)</b>",
            reply_markup=main_menu(user_id),
            parse_mode="HTML"
        )

    async with aiosqlite.connect(DB_NAME) as db:
        cur = await db.execute(
            "SELECT sub_until, extra_channels, sub_plan FROM users WHERE user_id = ?",
            (user_id,)
        )
        row = await cur.fetchone()

    now = int(time.time())
    if row and row[0] > now:
        left = datetime.fromtimestamp(row[0]).strftime("%d.%m.%Y %H:%M")
        plan_name = row[2] if row[2] else "Faol obuna"
        status_text = (
            f"✅ <b>Siz hozirda «{plan_name}» dasiz!</b>\n"
            f"📅 Tugash sanasi: <b>{left}</b>"
        )
    else:
        status_text = "❌ <b>Sizda hozircha faol obuna yo‘q.</b>"

    extra = row[1] if row else 0
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="2 kun — 10 000 so‘m", callback_data="pay_sub_2", style="success", icon_custom_emoji_id=EMOJI_STAR),
            InlineKeyboardButton(text="6 kun — 25 000 so‘m", callback_data="pay_sub_6", style="success", icon_custom_emoji_id=EMOJI_STAR),
        ],
        [
            InlineKeyboardButton(text="1 hafta — 30 000 so‘m", callback_data="pay_sub_7", style="primary", icon_custom_emoji_id=EMOJI_STAR),
            InlineKeyboardButton(text="10 kun — 40 000 so‘m", callback_data="pay_sub_10", style="primary", icon_custom_emoji_id=EMOJI_STAR),
        ],
        [
            InlineKeyboardButton(text="1 oy (30 kun) — 100 000 so‘m", callback_data="pay_sub_30", style="danger", icon_custom_emoji_id=EMOJI_STAR),
        ],
        [
            InlineKeyboardButton(
                text=f"Qo‘shimcha kanal sotib olish ({EXTRA_CHANNEL_PRICE:,} so‘m/dona)",
                callback_data="choose_ch_count",
                style="primary",
                icon_custom_emoji_id=EMOJI_PLUS
            )
        ]
    ])
    await message.answer(
        f"{status_text}\n"
        f"Jami kanal limiti: <b>{FREE_CHANNELS_LIMIT + extra} ta</b> ({FREE_CHANNELS_LIMIT} tekin + {extra} qo‘shimcha)\n\n"
        f"Obuna (avto-post) uzaytirish uchun pastdan tanlang <i>(Avto-Imzo barcha uchun bepul)</i>:",
        reply_markup=kb,
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "choose_ch_count")
async def choose_ch_count(call: CallbackQuery):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=f"1 ta ({EXTRA_CHANNEL_PRICE * 1:,} so‘m)", callback_data="pay_ch_1", style="primary"),
            InlineKeyboardButton(text=f"3 ta ({EXTRA_CHANNEL_PRICE * 3:,} so‘m)", callback_data="pay_ch_3", style="primary"),
        ],
        [
            InlineKeyboardButton(text=f"5 ta ({EXTRA_CHANNEL_PRICE * 5:,} so‘m)", callback_data="pay_ch_5", style="success"),
            InlineKeyboardButton(text=f"10 ta ({EXTRA_CHANNEL_PRICE * 10:,} so‘m)", callback_data="pay_ch_10", style="success"),
        ],
        [
            InlineKeyboardButton(text=f"20 ta ({EXTRA_CHANNEL_PRICE * 20:,} so‘m)", callback_data="pay_ch_20", style="danger"),
        ]
    ])
    await call.message.edit_text(
        "➕ <b>Nechta qo‘shimcha kanal sotib olmoqchisiz?</b>\n\nKerakli miqdorni tanlang:",
        reply_markup=kb,
        parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("pay_sub_"))
@dp.callback_query(F.data.startswith("pay_ch_"))
async def process_payment(call: CallbackQuery):
    if call.data.startswith("pay_sub_"):
        plan_key = call.data.replace("pay_", "")
        plan_name, _, base = SUB_PLANS[plan_key]
        pay_type = plan_key
        title = plan_name
    else:
        ch_qty = int(call.data.replace("pay_ch_", ""))
        pay_type = f"channel_{ch_qty}"
        base = EXTRA_CHANNEL_PRICE * ch_qty
        title = f"+{ch_qty} ta qo‘shimcha kanal"

    amount = await create_unique_payment(call.from_user.id, base, pay_type)

    await call.message.edit_text(
        f"💳 <b>Avto-to‘lov ({title})</b>\n\n"
        f"Quyidagi kartaga <b>AYNAN</b> ko‘rsatilgan summani o‘tkazing:\n\n"
        f"Karta: <code>{CARD_NUMBER}</code>\n"
        f"Egasi: <b>{CARD_OWNER}</b>\n"
        f"Summa: <code>{amount}</code> so‘m\n\n"
        f"⚠️ <i>Summani tiyinigacha aniq tashlang. @CardXabarBot ga tushishi bilan bot avtomatik faollashtiradi!</i>",
        parse_mode="HTML"
    )


# ================= YORDAMCHI: USERBOTNI KANALGA AVTO-ADMIN QILISH =================
async def auto_promote_userbot(ch_id: int) -> tuple[bool, str]:
    ub_me = await userbot.get_me()
    ub_id = ub_me.id

    try:
        member = await bot.get_chat_member(ch_id, ub_id)
        if member.status in ["administrator", "creator"]:
            return True, "✅ Texnik (Premium) profil kanalda allaqachon ulangan."
    except Exception:
        pass

    try:
        invite = await bot.create_chat_invite_link(chat_id=ch_id, member_limit=1)
        invite_hash = invite.invite_link.split("+")[-1].split("/")[-1]
        await userbot(ImportChatInviteRequest(invite_hash))
        await asyncio.sleep(1)
    except Exception as e:
        if "USER_ALREADY_PARTICIPANT" not in str(e):
            print(f"[AUTO-JOIN] Xato ({ch_id}): {e}")

    try:
        await bot.promote_chat_member(
            chat_id=ch_id,
            user_id=ub_id,
            can_manage_chat=False,
            can_post_messages=True,
            can_edit_messages=True,  # Premium emojili Avto-Imzo (Pechat) uchun kerak!
            can_delete_messages=True,
            can_manage_video_chats=False,
            can_restrict_members=False,
            can_promote_members=False,
            can_change_info=False,
            can_invite_users=False,
            can_post_stories=False,
            can_edit_stories=False,
            can_delete_stories=False,
        )
        return True, "✅ Premium emojilar uchun texnik profil avtomatik ulandi."
    except Exception as e:
        print(f"[AUTO-PROMOTE] Xato ({ch_id}): {e}")
        return False, (
            "⚠️ Texnik profilni avtomatik ulab bo‘lmadi.\n"
            "Botga <b>«Xabar yuborish»</b>, <b>«Xabarlarni tahrirlash»</b>, <b>«Xabarlarni o‘chirish»</b> va <b>«Yangi adminlar qo‘shish»</b> huquqlarini yoqing."
        )


# ================= KANAL QO‘SHISH VA O‘CHIRISH =================
@dp.message(F.text == "Kanal qo‘shish")
async def add_channel_start(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    if user_id != ADMIN_ID:
        async with aiosqlite.connect(DB_NAME) as db:
            u_row = await (await db.execute("SELECT sub_until, extra_channels FROM users WHERE user_id = ?", (user_id,))).fetchone()
            c_count = (await (await db.execute("SELECT COUNT(*) FROM channels WHERE user_id = ?", (user_id,))).fetchone())[0]

        has_sub = u_row and u_row[0] >= int(time.time())
        has_extra = u_row and u_row[1] > 0
        if not has_sub and not has_extra:
            return await message.answer("❌ Avval obuna sotib oling! («Obuna / To‘lov»)", reply_markup=main_menu(user_id))

        allowed = FREE_CHANNELS_LIMIT + (u_row[1] if u_row else 0)
        if c_count >= allowed:
            return await message.answer(
                f"⚠️ Sizda <b>{allowed} ta</b> kanal limiti to‘ldi.\n"
                f"«Obuna / To‘lov» bo‘limidan qo‘shimcha kanal sotib olishingiz mumkin.",
                reply_markup=main_menu(user_id),
                parse_mode="HTML"
            )

    await state.set_state(BotStates.add_channel)
    await message.answer(
        "1. Botni kanalingizga <b>admin</b> qiling va quyidagi huquqlarni yoqing:\n"
        "   • ✅ <b>Xabar yuborish</b>\n"
        "   • ✅ <b>Xabarlarni tahrirlash</b> (Avto-Imzo uchun)\n"
        "   • ✅ <b>Xabarlarni o‘chirish</b>\n"
        "   • ✅ <b>Yangi adminlar qo‘shish</b>\n"
        "   • ✅ <b>Taklif havolalari</b>\n\n"
        "2. Kanallaringizdan istalgan xabarlarni shu yerga <b>ketma-ket uzating (forward)</b>.\n"
        "3. Tugatgach pastdan <b>«Bekor qilish»</b> ni bosing.",
        reply_markup=cancel_menu(),
        parse_mode="HTML"
    )


@dp.message(BotStates.add_channel)
async def add_channel_finish(message: Message, state: FSMContext):
    user_id = message.from_user.id

    if not message.forward_from_chat or message.forward_from_chat.type != "channel":
        return await message.answer("❌ Iltimos, aynan kanaldan xabar uzating! (Tugatgach «Bekor qilish» ni bosing)")

    ch_id = message.forward_from_chat.id
    title = message.forward_from_chat.title

    async with aiosqlite.connect(DB_NAME) as db:
        exists = await (await db.execute(
            "SELECT 1 FROM channels WHERE user_id = ? AND channel_id = ?",
            (user_id, ch_id)
        )).fetchone()
        if exists:
            return await message.answer(f"⚠️ <b>{title}</b> kanali allaqachon qo‘shilgan!", parse_mode="HTML")

        if user_id != ADMIN_ID:
            u_row = await (await db.execute("SELECT sub_until, extra_channels FROM users WHERE user_id = ?", (user_id,))).fetchone()
            c_count = (await (await db.execute("SELECT COUNT(*) FROM channels WHERE user_id = ?", (user_id,))).fetchone())[0]
            allowed = FREE_CHANNELS_LIMIT + (u_row[1] if u_row else 0)
            if c_count >= allowed:
                await state.clear()
                return await message.answer(f"⚠️ Sizda <b>{allowed} ta</b> kanal limiti to‘ldi!", reply_markup=main_menu(user_id), parse_mode="HTML")

    try:
        member = await bot.get_chat_member(ch_id, (await bot.get_me()).id)
        if member.status not in ["administrator", "creator"]:
            return await message.answer(f"❌ Bot <b>{title}</b> kanalida admin emas!", parse_mode="HTML")
    except Exception:
        return await message.answer(f"❌ Botni avval <b>{title}</b> kanaliga admin qilib qo‘shing!", parse_mode="HTML")

    _, promo_status = await auto_promote_userbot(ch_id)

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT INTO channels (user_id, channel_id, title) VALUES (?, ?, ?)", (user_id, ch_id, title))
        await db.commit()
        total_now = (await (await db.execute("SELECT COUNT(*) FROM channels WHERE user_id = ?", (user_id,))).fetchone())[0]

    await message.answer(
        f"✅ <b>{title}</b> qo‘shildi! (Jami: {total_now} ta)\n{promo_status}\n\n"
        f"➡️ Yana kanal qo‘shing yoki <b>«Bekor qilish»</b> ni bosing.",
        parse_mode="HTML"
    )


@dp.message(F.text == "Kanallarim")
async def list_channels(message: Message, state: FSMContext):
    await state.clear()
    async with aiosqlite.connect(DB_NAME) as db:
        rows = await (await db.execute("SELECT id, title FROM channels WHERE user_id = ?", (message.from_user.id,))).fetchall()

    if not rows:
        return await message.answer("Sizda hozircha ulangan kanallar yo‘q.", reply_markup=main_menu(message.from_user.id))

    buttons = [
        [InlineKeyboardButton(text=f"O‘chirish: {title}", callback_data=f"del_ch_{db_id}", style="danger", icon_custom_emoji_id=EMOJI_TRASH)]
        for db_id, title in rows
    ]
    await message.answer(
        "📋 <b>Ulangan kanallaringiz:</b>\n\nO‘chirmoqchi bo‘lgan kanalingizni tanlang:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("del_ch_"))
async def delete_channel(call: CallbackQuery):
    ch_db_id = int(call.data.replace("del_ch_", ""))
    user_id = call.from_user.id

    async with aiosqlite.connect(DB_NAME) as db:
        row = await (await db.execute("SELECT title FROM channels WHERE id = ? AND user_id = ?", (ch_db_id, user_id))).fetchone()
        if not row:
            return await call.answer("Kanal topilmadi.", show_alert=True)
        await db.execute("DELETE FROM channels WHERE id = ? AND user_id = ?", (ch_db_id, user_id))
        await db.commit()

    await call.answer(f"«{row[0]}» o‘chirildi!", show_alert=True)

    async with aiosqlite.connect(DB_NAME) as db:
        rows = await (await db.execute("SELECT id, title FROM channels WHERE user_id = ?", (user_id,))).fetchall()

    if not rows:
        return await call.message.edit_text("Sizda hozircha ulangan kanallar yo‘q.")

    buttons = [
        [InlineKeyboardButton(text=f"O‘chirish: {t}", callback_data=f"del_ch_{did}", style="danger", icon_custom_emoji_id=EMOJI_TRASH)]
        for did, t in rows
    ]
    await call.message.edit_text(
        "📋 <b>Ulangan kanallaringiz:</b>\n\nO‘chirmoqchi bo‘lgan kanalingizni tanlang:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML"
    )


# ================= KANAL POSTLARIGA AVTO-IMZO (PECHAT) QO‘YISH (PREMIUM EMOJI BILAN) =================
def has_foreign_link(text: str) -> bool:
    if not text:
        return False
    return bool(re.search(r'(https?://|t\.me/|@\w+)', text, re.IGNORECASE))


@dp.channel_post()
async def auto_add_pechat(message: Message):
    ch_id = message.chat.id

    async with aiosqlite.connect(DB_NAME) as db:
        row = await (await db.execute(
            "SELECT pechat_text, pechat_entities, pechat_enabled FROM channels WHERE channel_id = ? LIMIT 1",
            (ch_id,)
        )).fetchone()

    if not row:
        return

    pechat_raw, pechat_entities_json, pechat_enabled = row
    if not pechat_enabled or not pechat_raw:
        return

    plain_orig = message.text or message.caption or ""
    if has_foreign_link(plain_orig):
        return

    # HTML teglaridan toza matnni ajratib olamiz
    clean_pechat = re.sub(r"<[^>]+>", "", pechat_raw)
    if clean_pechat in plain_orig:
        return

    # Asosiy post matni + 2 ta enter + pechat matni
    prefix = f"{plain_orig}\n\n" if plain_orig else ""
    new_text = prefix + clean_pechat
    offset_shift = len(prefix.encode("utf-16-le")) // 2

    # Telethon uchun Premium emoji entitylarini yig'amiz
    tl_entities = []
    if pechat_entities_json:
        try:
            for e in json.loads(pechat_entities_json):
                if e.get("type") == "custom_emoji" and e.get("custom_emoji_id"):
                    tl_entities.append(
                        MessageEntityCustomEmoji(
                            offset=int(e["offset"]) + offset_shift,
                            length=int(e["length"]),
                            document_id=int(e["custom_emoji_id"]),
                        )
                    )
        except Exception as err:
            print(f"[ENTITY-PARSE] Xato: {err}")

    try:
        await userbot.edit_message(
            ch_id,
            message.message_id,
            new_text,
            formatting_entities=tl_entities if tl_entities else None,
            link_preview=False,
        )
    except Exception as e:
        print(f"[AVTO-IMZO USERBOT] Xato ({ch_id}, {message.message_id}): {e}")


# ================= POST QO‘SHISH VA TOZALASH =================
@dp.message(F.text == "Post qo‘shish (10 tagacha)")
async def add_post_start(message: Message, state: FSMContext):
    await state.clear()
    async with aiosqlite.connect(DB_NAME) as db:
        count = (await (await db.execute("SELECT COUNT(*) FROM posts WHERE user_id = ?", (message.from_user.id,))).fetchone())[0]
    if count >= MAX_POSTS:
        return await message.answer("⚠️ Siz allaqachon 10 ta post qo‘shgansiz! Eskilarini tozalang.", reply_markup=main_menu(message.from_user.id))

    await state.set_state(BotStates.add_post)
    await message.answer(
        f"Hozirda <b>{count}/{MAX_POSTS}</b> ta post saqlangan.\n\n"
        f"Postlarni (matn, rasm, video, premium emojilar bilan) shu yerga <b>ketma-ket</b> tashlang.\n"
        f"Tugatgach pastdan <b>«Bekor qilish»</b> ni bosing!",
        reply_markup=cancel_menu(),
        parse_mode="HTML"
    )


@dp.message(BotStates.add_post)
async def add_post_finish(message: Message, state: FSMContext):
    user_id = message.from_user.id

    async with aiosqlite.connect(DB_NAME) as db:
        count = (await (await db.execute("SELECT COUNT(*) FROM posts WHERE user_id = ?", (user_id,))).fetchone())[0]
        if count >= MAX_POSTS:
            await state.clear()
            return await message.answer(f"⚠️ Maksimal <b>{MAX_POSTS}/{MAX_POSTS}</b> ta post to‘ldi!", reply_markup=main_menu(user_id), parse_mode="HTML")

    msg_type = "raw_copy"
    text_content = None
    entities_json = ""
    file_id = None

    if message.photo:
        msg_type = "photo"
        file_id = message.photo[-1].file_id
        text_content = message.caption or ""
        entities_json = entities_to_json(message.caption_entities)
    elif message.video:
        msg_type = "video"
        file_id = message.video.file_id
        text_content = message.caption or ""
        entities_json = entities_to_json(message.caption_entities)
    elif message.text:
        msg_type = "text"
        text_content = message.text
        entities_json = entities_to_json(message.entities)

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT INTO posts
               (user_id, from_chat_id, message_id, msg_type, text_content, entities_json, file_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (user_id, message.chat.id, message.message_id, msg_type, text_content, entities_json, file_id)
        )
        await db.commit()
        new_count = (await (await db.execute("SELECT COUNT(*) FROM posts WHERE user_id = ?", (user_id,))).fetchone())[0]

    check_entities = message.caption_entities or message.entities
    has_custom_emoji = bool(check_entities and any(e.type == "custom_emoji" for e in check_entities))
    emoji_note = " (Premium emoji aniqlandi 🎉)" if has_custom_emoji else ""

    if new_count >= MAX_POSTS:
        await state.clear()
        await message.answer(f"✅ Post saqlandi{emoji_note}! Jami: <b>{new_count}/{MAX_POSTS}</b> ta.", reply_markup=main_menu(user_id), parse_mode="HTML")
    else:
        await message.answer(f"✅ Post saqlandi{emoji_note}! (<b>{new_count}/{MAX_POSTS}</b>)\n➡️ Yana post tashlang yoki <b>«Bekor qilish»</b> ni bosing.", parse_mode="HTML")


@dp.message(F.text == "Postlarni tozalash")
async def clear_posts(message: Message, state: FSMContext):
    await state.clear()
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM posts WHERE user_id = ?", (message.from_user.id,))
        await db.commit()
    await message.answer("🗑 Barcha saqlangan postlar o‘chirildi.", reply_markup=main_menu(message.from_user.id))


# ================= YUBORILGAN POSTLARNI O‘CHIRISH =================
@dp.message(F.text == "Yuborilganlarni o‘chirish")
async def delete_sent_posts(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id

    async with aiosqlite.connect(DB_NAME) as db:
        rows = await (await db.execute("SELECT id, channel_id, message_id FROM sent_messages WHERE user_id = ?", (user_id,))).fetchall()

    if not rows:
        return await message.answer("ℹ️ Hozircha o‘chirish uchun saqlangan yuborilgan postlar yo‘q.", reply_markup=main_menu(user_id))

    status_msg = await message.answer(f"⏳ <b>{len(rows)} ta</b> yuborilgan post kanallardan o‘chirilmoqda...", parse_mode="HTML")
    deleted_count = 0
    for row_id, ch_id, msg_id in rows:
        try:
            await userbot.delete_messages(ch_id, msg_id)
            deleted_count += 1
        except Exception:
            try:
                await bot.delete_message(chat_id=ch_id, message_id=msg_id)
                deleted_count += 1
            except Exception as e:
                print(f"[DEL-SENT] Xato ({ch_id}, {msg_id}): {e}")
        await asyncio.sleep(0.15)

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM sent_messages WHERE user_id = ?", (user_id,))
        await db.commit()

    await status_msg.edit_text(f"✅ Tozalash yakunlandi!\n🗑 O‘chirildi: <b>{deleted_count} / {len(rows)} ta</b> post.", parse_mode="HTML")


# ================= AVTO-POSTNI BOSHLASH (TUSHUNTIRISH BILAN) =================
@dp.message(F.text == "Avto-postni boshlash")
async def start_broadcast_menu(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    async with aiosqlite.connect(DB_NAME) as db:
        u_row = await (await db.execute("SELECT sub_until FROM users WHERE user_id = ?", (user_id,))).fetchone()
        p_count = (await (await db.execute("SELECT COUNT(*) FROM posts WHERE user_id = ?", (user_id,))).fetchone())[0]
        c_count = (await (await db.execute("SELECT COUNT(*) FROM channels WHERE user_id = ?", (user_id,))).fetchone())[0]

    info_header = (
        "🚀 <b>Avto-Post nima?</b>\n"
        "Siz saqlagan postlarni (10 tagacha) belgilangan vaqt oralig‘ida barcha kanallaringizga <b>o‘zi avtomatik tashlab turadi</b>.\n"
        "<i>• Premium emojilar asl holicha saqlanadi.\n"
        "• Xohlasangiz yangisi tushganda eskisi o‘chib boradi.</i>\n\n"
    )

    if user_id != ADMIN_ID and (not u_row or u_row[0] < int(time.time())):
        return await message.answer(
            info_header + "❌ Obunangiz tugagan! «Obuna / To‘lov» bo‘limidan uzaytiring.",
            reply_markup=main_menu(user_id),
            parse_mode="HTML"
        )
    if c_count == 0 or p_count == 0:
        return await message.answer(
            info_header + "❌ Boshlash uchun avval kamida <b>1 ta kanal</b> va <b>1 ta post</b> qo‘shing!",
            reply_markup=main_menu(user_id),
            parse_mode="HTML"
        )

    await state.set_state(BotStates.set_interval)
    await message.answer(
        info_header + "⏱ Postlar necha <b>daqiqa</b> oralig‘ida tashlansin? (masalan: <code>5</code>)",
        reply_markup=cancel_menu(),
        parse_mode="HTML"
    )


@dp.message(BotStates.set_interval)
async def get_interval(message: Message, state: FSMContext):
    if not message.text or not message.text.isdigit() or int(message.text) < 1:
        return await message.answer("Iltimos, butun son yozing (kamida 1 daqiqa).")
    await state.update_data(interval=int(message.text))
    await state.set_state(BotStates.set_count)
    await message.answer(f"🔢 Jami nechta xabar tashlansin? (maksimal {MAX_SEND_COUNT} ta):")


@dp.message(BotStates.set_count)
async def get_count(message: Message, state: FSMContext):
    if not message.text or not message.text.isdigit() or not (1 <= int(message.text) <= MAX_SEND_COUNT):
        return await message.answer(f"1 dan {MAX_SEND_COUNT} gacha son yozing.")
    await state.update_data(count=int(message.text))
    await state.set_state(BotStates.set_start_time)
    await message.answer(
        "🕒 Qaysi vaqtdan boshlansin?\nHozir boshlash uchun <code>0</code> yoki <code>HH:MM</code> formatda yozing (masalan: <code>23:45</code>).",
        parse_mode="HTML"
    )


@dp.message(BotStates.set_start_time)
async def get_start_time(message: Message, state: FSMContext):
    delay_seconds = 0
    if message.text and message.text.strip() != "0":
        try:
            now = datetime.now()
            target = datetime.strptime(message.text.strip(), "%H:%M").replace(year=now.year, month=now.month, day=now.day)
            if target < now:
                target += timedelta(days=1)
            delay_seconds = (target - now).total_seconds()
        except ValueError:
            return await message.answer("❌ Format xato! <code>0</code> yoki <code>23:45</code> yozing.", parse_mode="HTML")

    await state.update_data(delay_seconds=delay_seconds)
    await state.set_state(BotStates.set_auto_delete)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Ha, yangisi tushganda eskisi o‘chsin", callback_data="autodel_yes", style="danger")],
        [InlineKeyboardButton(text="📌 Yo‘q, barcha postlar qolsin", callback_data="autodel_no", style="success")],
    ])
    await message.answer("♻️ <b>Avto-o‘chirish rejimi:</b>\n\nHar safar yangi post tashlanganda eskisi o‘chib borsinmi?", reply_markup=kb, parse_mode="HTML")


@dp.callback_query(BotStates.set_auto_delete, F.data.in_(["autodel_yes", "autodel_no"]))
async def finish_autopost_setup(call: CallbackQuery, state: FSMContext):
    auto_delete = (call.data == "autodel_yes")
    data = await state.get_data()
    interval_min = data["interval"]
    send_count = data["count"]
    delay_seconds = data["delay_seconds"]
    user_id = call.from_user.id

    await state.clear()
    mode_text = "🗑 Eskisi avto-o‘chadi" if auto_delete else "📌 Barcha postlar qoladi"
    await call.message.edit_text(
        f"✅ <b>Avto-post rejalashtirildi!</b>\n"
        f"• Oraliq: {interval_min} daqiqa\n"
        f"• Xabarlar soni: {send_count} ta\n"
        f"• Rejim: <b>{mode_text}</b>\n"
        f"• Boshlanishiga: {int(delay_seconds // 60)} daqiqa qoldi.",
        parse_mode="HTML"
    )
    await call.message.answer("Asosiy menyu:", reply_markup=main_menu(user_id))

    asyncio.create_task(run_autopost(user_id, interval_min, send_count, delay_seconds, auto_delete))


async def run_autopost(user_id: int, interval_min: int, send_count: int, delay_seconds: float, auto_delete: bool = False):
    if delay_seconds > 0:
        await asyncio.sleep(delay_seconds)

    async with aiosqlite.connect(DB_NAME) as db:
        channels = [r[0] for r in await (await db.execute("SELECT channel_id FROM channels WHERE user_id = ?", (user_id,))).fetchall()]
        posts = await (await db.execute("SELECT from_chat_id, message_id FROM posts WHERE user_id = ?", (user_id,))).fetchall()

    if not channels or not posts:
        return

    ub_me = await userbot.get_me()
    bot_info = await bot.get_me()
    prev_sent = []

    for i in range(send_count):
        async with aiosqlite.connect(DB_NAME) as db:
            u_row = await (await db.execute("SELECT sub_until FROM users WHERE user_id = ?", (user_id,))).fetchone()
        if user_id != ADMIN_ID and (not u_row or u_row[0] < int(time.time())):
            await bot.send_message(user_id, "⚠️ Obuna muddatingiz tugagani sababli avto-post to‘xtatildi.")
            break

        if auto_delete and prev_sent:
            for old_ch, old_mid in prev_sent:
                try:
                    await userbot.delete_messages(old_ch, old_mid)
                except Exception:
                    try:
                        await bot.delete_message(chat_id=old_ch, message_id=old_mid)
                    except Exception:
                        pass
            prev_sent = []

        from_chat, msg_id = posts[i % len(posts)]

        try:
            await bot.copy_message(chat_id=ub_me.id, from_chat_id=from_chat, message_id=msg_id)
            await asyncio.sleep(1.0)
            msgs = await userbot.get_messages(bot_info.username, limit=1)
            ub_msg = msgs[0] if msgs else None
        except Exception as e:
            print(f"[XATO] Postni userbotga olishda xato: {e}")
            ub_msg = None

        if ub_msg:
            now_ts = int(time.time())
            for ch_id in channels:
                try:
                    sent = await userbot.send_message(ch_id, ub_msg)
                    if sent and sent.id:
                        prev_sent.append((ch_id, sent.id))
                        async with aiosqlite.connect(DB_NAME) as db:
                            await db.execute(
                                "INSERT INTO sent_messages (user_id, channel_id, message_id, sent_at) VALUES (?, ?, ?, ?)",
                                (user_id, ch_id, sent.id, now_ts)
                            )
                            await db.commit()
                    await asyncio.sleep(1.5)
                except Exception as e:
                    print(f"[XATO] Userbot kanalga tashlashda xato ({ch_id}): {e}")

        if i < send_count - 1:
            await asyncio.sleep(interval_min * 60)

    await bot.send_message(user_id, f"🏁 Avto-post yakunlandi! Jami {send_count} ta sikl bajarildi.")


# ================= ADMIN PANEL =================
@dp.message(Command("admin"))
@dp.message(F.text == "Admin panel")
async def cmd_admin(message: Message, state: FSMContext):
    await state.clear()
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer("🛠 <b>Admin panel</b>\nKerakli bo‘limni tanlang:", reply_markup=admin_menu(), parse_mode="HTML")


@dp.callback_query(F.data == "adm_stats")
async def adm_stats(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    now = int(time.time())
    async with aiosqlite.connect(DB_NAME) as db:
        total_users = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
        active_subs = (await (await db.execute("SELECT COUNT(*) FROM users WHERE sub_until > ?", (now,))).fetchone())[0]
        total_channels = (await (await db.execute("SELECT COUNT(*) FROM channels")).fetchone())[0]
        total_sum = (await (await db.execute("SELECT SUM(amount) FROM payments WHERE status = 'paid'")).fetchone())[0] or 0

    await call.message.edit_text(
        f"📊 <b>Bot statistikasi:</b>\n\n"
        f"• Jami foydalanuvchilar: <b>{total_users} ta</b>\n"
        f"• Faol obunachilar: <b>{active_subs} ta</b>\n"
        f"• Ulangan kanallar: <b>{total_channels} ta</b>\n"
        f"• Jami tushum: <b>{total_sum:,} so‘m</b>",
        reply_markup=admin_menu(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "adm_payments")
async def adm_payments(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    async with aiosqlite.connect(DB_NAME) as db:
        rows = await (await db.execute(
            "SELECT user_id, amount, pay_type, created_at FROM payments WHERE status = 'paid' ORDER BY id DESC LIMIT 10"
        )).fetchall()

    if not rows:
        text = "💰 Hozircha muvaffaqiyatli to‘lovlar yo‘q."
    else:
        lines = []
        for uid, amt, ptype, ts in rows:
            dt = datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")
            if ptype in SUB_PLANS:
                label = SUB_PLANS[ptype][0]
            elif ptype.startswith("channel_"):
                qty = ptype.replace("channel_", "")
                label = f"+{qty} kanal"
            else:
                label = "Obuna"
            lines.append(f"• <code>{uid}</code> | <b>{amt}</b> so‘m ({label}) | {dt}")
        text = "💰 <b>Oxirgi 10 ta to‘lov:</b>\n\n" + "\n".join(lines)

    await call.message.edit_text(text, reply_markup=admin_menu(), parse_mode="HTML")


@dp.callback_query(F.data == "adm_give_sub")
async def adm_give_sub_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.set_state(BotStates.admin_give_sub_id)
    await call.message.answer("🎁 Obuna bermoqchi bo‘lgan foydalanuvchining <b>Telegram ID</b> sini yuboring:", reply_markup=cancel_menu(), parse_mode="HTML")


@dp.message(BotStates.admin_give_sub_id)
async def adm_give_sub_get_id(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID or not message.text or not message.text.isdigit():
        return await message.answer("❌ Faqat raqamlardan iborat ID yuboring.")
    await state.update_data(target_id=int(message.text))
    await state.set_state(BotStates.admin_give_sub_days)
    await message.answer("📅 Necha <b>kunlik</b> obuna bermoqchisiz?", parse_mode="HTML")


@dp.message(BotStates.admin_give_sub_days)
async def adm_give_sub_finish(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID or not message.text or not message.text.isdigit() or int(message.text) < 1:
        return await message.answer("❌ 1 dan katta butun son yozing.")
    data = await state.get_data()
    target_id = data["target_id"]
    days = int(message.text)
    now = int(time.time())
    plan_label = f"Admin sovg‘asi ({days} kun)"

    async with aiosqlite.connect(DB_NAME) as db:
        u_row = await (await db.execute("SELECT sub_until FROM users WHERE user_id = ?", (target_id,))).fetchone()
        base_time = u_row[0] if u_row and u_row[0] > now else now
        new_until = base_time + (days * 24 * 60 * 60)
        await db.execute(
            "INSERT INTO users (user_id, sub_until, trial_used, sub_plan) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET sub_until = ?, sub_plan = ?",
            (target_id, new_until, plan_label, new_until, plan_label)
        )
        await db.commit()

    left_dt = datetime.fromtimestamp(new_until).strftime("%d.%m.%Y %H:%M")
    await state.clear()
    await message.answer(f"✅ <code>{target_id}</code> ga <b>{days} kunlik</b> obuna berildi! ({left_dt} gacha)", reply_markup=main_menu(message.from_user.id), parse_mode="HTML")
    try:
        await bot.send_message(target_id, f"🎁 Admin sizga <b>{days} kunlik avto-post obunasi</b> faollashtirdi! ({left_dt} gacha)", parse_mode="HTML")
    except Exception:
        pass


@dp.callback_query(F.data == "adm_give_ch")
async def adm_give_ch_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.set_state(BotStates.admin_give_ch)
    await call.message.answer("➕ +1 ta kanal limiti bermoqchi bo‘lgan foydalanuvchining <b>Telegram ID</b> sini yuboring:", reply_markup=cancel_menu(), parse_mode="HTML")


@dp.message(BotStates.admin_give_ch)
async def adm_give_ch_finish(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID or not message.text or not message.text.isdigit():
        return await message.answer("❌ Faqat raqamlardan iborat ID yuboring.")
    target_id = int(message.text)
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (target_id,))
        await db.execute("UPDATE users SET extra_channels = extra_channels + 1 WHERE user_id = ?", (target_id,))
        await db.commit()
    await state.clear()
    await message.answer(f"✅ <code>{target_id}</code> ga +1 ta kanal limiti qo‘shildi!", reply_markup=main_menu(message.from_user.id), parse_mode="HTML")


@dp.callback_query(F.data == "adm_broadcast")
async def adm_broadcast_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.set_state(BotStates.admin_broadcast)
    await call.message.answer("📢 Barcha foydalanuvchilarga yuboriladigan xabarni tashlang:", reply_markup=cancel_menu())


@dp.message(BotStates.admin_broadcast)
async def adm_broadcast_finish(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    async with aiosqlite.connect(DB_NAME) as db:
        users = await (await db.execute("SELECT user_id FROM users")).fetchall()

    sent = 0
    for (uid,) in users:
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await message.answer(f"✅ Rassilka yakunlandi! Jami <b>{sent}</b> kishiga yetib bordi.", reply_markup=main_menu(message.from_user.id), parse_mode="HTML")


# ================= USERBOT (@CardXabarBot O‘QUVCHI) =================
@userbot.on(events.NewMessage(chats=CARD_BOT_USERNAME))
async def card_message_handler(event):
    text = event.raw_text
    print(f"[@CardXabarBot] {text}")

    if not any(w in text for w in ["+", "➕", "Perevod", "Kirim", "Popolnenie", "Пополнение"]):
        return

    matches = re.findall(r'(?:\+|➕)\s*(\d[\d\s\.,]*)\s*(?:UZS|so\'m|сум)', text, re.IGNORECASE)
    if not matches:
        return

    raw_num = matches[0].replace(" ", "").replace(",", ".")
    try:
        paid_amount = int(float(raw_num))
    except ValueError:
        return

    async with aiosqlite.connect(DB_NAME) as db:
        row = await (await db.execute(
            "SELECT id, user_id, pay_type FROM payments WHERE amount = ? AND status = 'pending'",
            (paid_amount,)
        )).fetchone()
        if not row:
            return

        pay_id, user_id, pay_type = row
        await db.execute("UPDATE payments SET status = 'paid' WHERE id = ?", (pay_id,))

        if pay_type in SUB_PLANS:
            plan_name, days, _ = SUB_PLANS[pay_type]
            now = int(time.time())
            u_row = await (await db.execute("SELECT sub_until FROM users WHERE user_id = ?", (user_id,))).fetchone()
            base_time = u_row[0] if u_row and u_row[0] > now else now
            new_until = base_time + (days * 24 * 60 * 60)
            await db.execute(
                "INSERT INTO users (user_id, sub_until, trial_used, sub_plan) VALUES (?, ?, 1, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET sub_until = ?, sub_plan = ?",
                (user_id, new_until, plan_name, new_until, plan_name)
            )
            left_dt = datetime.fromtimestamp(new_until).strftime("%d.%m.%Y %H:%M")
            msg = (
                f"✅ <b>To‘lovingiz ({paid_amount} so‘m) qabul qilindi!</b>\n"
                f"Sizga <b>{plan_name}</b> (Avto-Post) faollashtirildi (<b>{left_dt}</b> gacha)."
            )
            adm_note = f"💰 Yangi to‘lov: <code>{user_id}</code> — <b>{paid_amount} so‘m</b> ({plan_name})"
        else:
            ch_qty = int(pay_type.replace("channel_", "")) if pay_type.startswith("channel_") else 1
            await db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
            await db.execute("UPDATE users SET extra_channels = extra_channels + ? WHERE user_id = ?", (ch_qty, user_id))
            msg = (
                f"✅ <b>To‘lovingiz ({paid_amount} so‘m) qabul qilindi!</b>\n"
                f"Kanal limitingizga <b>+{ch_qty} ta qo‘shimcha kanal</b> qo‘shildi."
            )
            adm_note = f"💰 Yangi to‘lov: <code>{user_id}</code> — <b>{paid_amount} so‘m</b> (+{ch_qty} kanal)"

        await db.commit()
        await bot.send_message(user_id, msg, parse_mode="HTML")
        await bot.send_message(ADMIN_ID, adm_note, parse_mode="HTML")


# ================= RENDER UCHUN WEB SERVER =================
async def handle(request):
    return web.Response(text="Futbol Avto Post Bot ishlayapti!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


# ================= ISHGA TUSHIRISH =================
async def main():
    await init_db()
    await start_web_server()
    await userbot.start()
    ub_me = await userbot.get_me()
    print(f"✅ Userbot ulangan: {ub_me.first_name} (ID: {ub_me.id}, bot={ub_me.bot}, premium={getattr(ub_me, 'premium', False)})")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
