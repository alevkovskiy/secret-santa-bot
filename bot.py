import os
import logging
import random
from typing import List, Tuple, Set, Optional
from dataclasses import dataclass, field

from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import Command, StateFilter
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest

from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN must be set in .env file")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Маршрутизатор и FSM-хранилище
router = Router()
storage = MemoryStorage()
dp = Dispatcher(storage=storage)


@dataclass
class Player:
    user_id: int
    display_name: str
    username: Optional[str] = None

    def __eq__(self, other):
        if isinstance(other, Player):
            return self.user_id == other.user_id
        return False

    def __hash__(self):
        return hash(self.user_id)


@dataclass
class GameSession:
    players: List[Player] = field(default_factory=list)
    excludes: Set[Tuple[int, int]] = field(default_factory=set)

    def reset(self):
        self.players.clear()
        self.excludes.clear()

    def add_player(self, user_id: int, display_name: str, username: Optional[str] = None):
        player = Player(user_id=user_id, display_name=display_name, username=username)
        # Обновляем, если уже есть
        self.players = [p for p in self.players if p.user_id != user_id]
        self.players.append(player)

    def get_player_by_id(self, user_id: int) -> Optional[Player]:
        return next((p for p in self.players if p.user_id == user_id), None)

    def get_player_by_name(self, name: str) -> Optional[Player]:
        name_clean = name.lstrip("@").strip().lower()
        for p in self.players:
            if p.username and p.username.lower() == name_clean:
                return p
            if p.display_name.lower() == name_clean:
                return p
        return None

    def add_exclude(self, giver_id: int, receiver_id: int):
        if giver_id != receiver_id:
            self.excludes.add((giver_id, receiver_id))

    def draw(self) -> Optional[List[Tuple[Player, Player]]]:
        if len(self.players) < 2:
            return None

        player_ids = [p.user_id for p in self.players]
        attempts = 0
        max_attempts = 1000

        while attempts < max_attempts:
            random.shuffle(player_ids)
            receivers = player_ids[1:] + [player_ids[0]]
            pairs = list(zip(player_ids, receivers))

            if all((g, r) not in self.excludes for g, r in pairs):
                id_map = {p.user_id: p for p in self.players}
                return [(id_map[g], id_map[r]) for g, r in pairs]
            attempts += 1
        return None


# Глобальная сессия — одна игра на бота (можно расширить до per-chat позже)
session = GameSession()


# FSM состояния
class Form(StatesGroup):
    waiting_for_name = State()           # после "Я участвую"
    waiting_for_exclude_target = State() # после "Добавить исключение"


# Клавиатура
def get_main_keyboard() -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton(text="🎅 Я участвую")],
        [KeyboardButton(text="🚫 Добавить исключение")],
        [KeyboardButton(text="👥 Список участников"), KeyboardButton(text="📋 Мои исключения")],
        [KeyboardButton(text="🎁 Провести жеребьёвку"), KeyboardButton(text="🔄 Сбросить")],
    ]
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


@router.message(Command("start"))
async def cmd_start(message: Message):
    me = await message.bot.get_me()
    bot_name = me.first_name or "Тайный Санта"
    await message.answer(
        f"Привет! 👋 Я — *{bot_name}*\n\n"
        "Жми на кнопки ниже, чтобы участвовать и настраивать игру.",
        reply_markup=get_main_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )


# === "Я участвую" ===
@router.message(F.text == "🎅 Я участвую")
async def btn_register(message: Message, state: FSMContext):
    await message.answer("✏️ Введите своё имя (например, *Алёна* или *Иван Петров*):", parse_mode=ParseMode.MARKDOWN)
    await state.set_state(Form.waiting_for_name)


@router.message(Form.waiting_for_name)
async def process_name(message: Message, state: FSMContext):
    name = message.text.strip()
    if not name:
        await message.answer("❌ Имя не может быть пустым. Попробуй ещё раз:")
        return
    session.add_player(
        user_id=message.from_user.id,
        display_name=name,
        username=message.from_user.username
    )
    await message.answer(f"✅ Отлично! Ты участвуешь как *{name}*", parse_mode=ParseMode.MARKDOWN, reply_markup=get_main_keyboard())
    await state.clear()


# === "Добавить исключение" ===
@router.message(F.text == "🚫 Добавить исключение")
async def btn_exclude(message: Message, state: FSMContext):
    giver = session.get_player_by_id(message.from_user.id)
    if not giver:
        await message.answer("❗ Сначала нажми «Я участвую» и введи своё имя.", reply_markup=get_main_keyboard())
        return

    if not session.players:
        await message.answer("❗ Пока нет участников. Подожди, пока кто-то зарегистрируется.")
        return

    # Формируем подсказку
    others = [p for p in session.players if p.user_id != giver.user_id]
    if not others:
        await message.answer("❗ Некому запрещать — нужно минимум 2 участника.")
        return

    names = []
    for p in others:
        if p.username:
            names.append(f"@{p.username} ({p.display_name})")
        else:
            names.append(p.display_name)
    hint = "\n".join(f"• {n}" for n in names)

    await message.answer(
        f"✏️ Введите имя или @username человека, которому *ты не хочешь дарить подарок*:\n\n"
        f"Доступные участники:\n{hint}\n\n"
        "Например: `Иван` или `@ivan`",
        parse_mode=ParseMode.MARKDOWN
    )
    await state.set_state(Form.waiting_for_exclude_target)


@router.message(Form.waiting_for_exclude_target)
async def process_exclude(message: Message, state: FSMContext):
    giver = session.get_player_by_id(message.from_user.id)
    if not giver:
        await message.answer("❗ Ты не зарегистрирован. Нажми «Я участвую».", reply_markup=get_main_keyboard())
        await state.clear()
        return

    target_name = message.text.strip()
    receiver = session.get_player_by_name(target_name)

    if not receiver:
        await message.answer("❌ Участник не найден. Проверь имя и попробуй снова:")
        return

    if giver.user_id == receiver.user_id:
        await message.answer("❌ Нельзя выбрать самого себя. Введи другое имя:")
        return

    session.add_exclude(giver.user_id, receiver.user_id)
    await message.answer(
        f"✅ Запрещено: *ты* → *{receiver.display_name}*",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=get_main_keyboard()
    )
    await state.clear()


# === "Список участников" ===
@router.message(F.text == "👥 Список участников")
async def btn_list(message: Message):
    if not session.players:
        await message.answer("📭 Пока никто не зарегистрировался.")
        return

    lines = []
    for p in session.players:
        s = f"• {p.display_name}"
        if p.username:
            s += f" (@{p.username})"
        lines.append(s)

    await message.answer(f"👥 Участники ({len(session.players)}):\n" + "\n".join(lines))


# === "Мои исключения" ===
@router.message(F.text == "📋 Мои исключения")
async def btn_my_excludes(message: Message):
    user_id = message.from_user.id
    excludes = [
        session.get_player_by_id(receiver_id).display_name
        for giver_id, receiver_id in session.excludes
        if giver_id == user_id
    ]

    if not excludes:
        await message.answer("📭 У тебя нет исключений.")
    else:
        lines = [f"• {name}" for name in excludes]
        await message.answer("🚫 Ты не можешь дарить этим людям:\n" + "\n".join(lines))


# === "Провести жеребьёвку" ===
@router.message(F.text == "🎁 Провести жеребьёвку")
async def btn_draw(message: Message):
    if len(session.players) < 2:
        await message.answer("❗ Нужно минимум 2 участника.")
        return

    pairs = session.draw()
    if not pairs:
        await message.answer(
            "❌ Не удалось распределить пары. Возможно, слишком много исключений.\n"
            "Попросите участников пересмотреть ограничения."
        )
        return

    success = 0
    errors = []

    for giver, receiver in pairs:
        try:
            await message.bot.send_message(
                chat_id=giver.user_id,
                text=(
                    f"🎅 *Тайный Санта*\n\n"
                    f"✨ Ты даришь подарок: *{receiver.display_name}*!\n\n"
                    f"Срок вручения — до новогоднего утра 🎄\n"
                    f"Держи в секрете! 🤫"
                ),
                parse_mode=ParseMode.MARKDOWN
            )
            success += 1
        except TelegramForbiddenError:
            errors.append(f"{giver.display_name} не начал диалог с ботом")
        except Exception as e:
            errors.append(f"{giver.display_name}: {str(e)[:50]}")

    report = f"✅ Жеребьёвка завершена! Успешно отправлено: {success}/{len(pairs)}"
    if errors:
        report += "\n\n⚠️ Не отправлено:\n• " + "\n• ".join(errors)

    await message.answer(report)


# === "Сбросить" ===
@router.message(F.text == "🔄 Сбросить")
async def btn_reset(message: Message):
    session.reset()
    await message.answer("🔄 Игра полностью сброшена. Можно начинать заново!")


# Любое другое сообщение
@router.message()
async def fallback(message: Message):
    await message.answer(
        "❓ Неизвестная команда. Используй кнопки ниже 👇",
        reply_markup=get_main_keyboard()
    )


# Запуск
async def main():
    bot = Bot(token=BOT_TOKEN)
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    logger.info("✅ Бот запущен. Отправь /start или нажми на любую кнопку.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    import asyncio
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("🛑 Бот остановлен.")