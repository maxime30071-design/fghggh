import os
import uuid
import shutil
import json
import logging
import re
import asyncio
from io import BytesIO
import img2pdf
import openai
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)
from telegram.constants import ChatAction
from docx2pdf import convert
from fpdf import FPDF
# Токены и ключи (замените на свои)
TELEGRAM_TOKEN = "8558894514:AAG0GSXShELADtDC5eSXItuyawaLaXcduyE"
OPENROUTER_API_KEY = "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"
ADMIN_ID = 8102097457 # Замените на ваш Telegram ID админа
# Папка для временного хранения файлов
TEMP_DIR = "temp_files"
# Файл для хранения пользователей
USERS_DB = "users.json"
# Состояния
STATE_NONE = 0
STATE_IMAGES_AWAITING_PDF_NAME = 1
STATE_IMAGES_AWAITING_REORDER = 2
STATE_TEXT_WAITING_OWN_TEXT = 3
STATE_TEXT_WAITING_AI_PROMPT = 4
STATE_TEXT_WAITING_FILENAME = 5
STATE_ADMIN_BROADCAST = 6 # Новое состояние для рассылки
STATE_DOCX_WAITING_FILENAME = 7 # Новое состояние для имени PDF в режиме DOCX
logging.basicConfig(level=logging.INFO)
async def safe_edit_message(query, text, reply_markup=None):
    try:
        await query.edit_message_text(text=text, reply_markup=reply_markup)
    except Exception as e:
        if 'There is no text in the message to edit' in str(e):
            await query.message.reply_text(text=text, reply_markup=reply_markup)
        else:
            raise
# ---------- Общие функции ----------
def load_users():
    if not os.path.exists(USERS_DB):
        return set()
    with open(USERS_DB, "r") as f:
        data = json.load(f)
    return set(data)
def save_users(users):
    with open(USERS_DB, "w") as f:
        json.dump(list(users), f)
def get_main_menu():
    keyboard = [
        [InlineKeyboardButton("📷 PDF из изображений", callback_data="mode_images")],
        [InlineKeyboardButton("📝 PDF из текста", callback_data="mode_text")],
        [InlineKeyboardButton("📄 DOCX в PDF", callback_data="mode_docx")],
        [InlineKeyboardButton("📊 Статистика пользователей", callback_data="show_stats")],
    ]
    return InlineKeyboardMarkup(keyboard)
def get_images_menu():
    keyboard = [
        [
            InlineKeyboardButton("📷 Просмотреть изображения", callback_data="images_view"),
            InlineKeyboardButton("📝 Задать имя PDF", callback_data="images_set_name"),
        ],
        [
            InlineKeyboardButton("🔄 Изменить порядок", callback_data="images_reorder"),
            InlineKeyboardButton("📄 Конвертировать в PDF", callback_data="images_convert"),
        ],
        [InlineKeyboardButton("↩️ Вернуться в главное меню", callback_data="back_to_main")],
    ]
    return InlineKeyboardMarkup(keyboard)
def get_text_submenu():
    keyboard = [
        [InlineKeyboardButton("Свой текст", callback_data="text_own")],
        [InlineKeyboardButton("Сгенерировать Grok AI", callback_data="text_ai")],
        [InlineKeyboardButton("↩️ Вернуться в главное меню", callback_data="back_to_main")],
    ]
    return InlineKeyboardMarkup(keyboard)
def back_to_main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("↩️ Вернуться в главное меню", callback_data="back_to_main")]
    ])
def get_admin_menu():
    keyboard = [
        [InlineKeyboardButton("📢 Рассылка", callback_data="admin_broadcast")],
        [InlineKeyboardButton("📊 Полная статистика", callback_data="admin_stats")],
        [InlineKeyboardButton("🚫 Бан пользователя", callback_data="admin_ban")],
        [InlineKeyboardButton("↩️ Вернуться", callback_data="back_to_main")],
    ]
    return InlineKeyboardMarkup(keyboard)
# ---------- PDF из текста ----------
def text_to_pdf_bytes(text: str) -> BytesIO:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_auto_page_break(auto=True, margin=15)
    try:
        pdf.add_font("Arial", "", r"C:\Windows\Fonts\arial.ttf", uni=True)
        pdf.set_font("Arial", size=14)
    except Exception:
        pdf.set_font("Helvetica", size=14)
    pdf.multi_cell(0, 9, text)
    buf = BytesIO()
    pdf.output(buf)
    buf.seek(0)
    return buf
# ---------- Grok AI ----------
async def generate_with_grok(prompt: str) -> str:
    client = openai.AsyncOpenAI(
        api_key=OPENROUTER_API_KEY,
        base_url="https://openrouter.ai/api/v1"
    )
    try:
        resp = await client.chat.completions.create(
            model="x-ai/grok-4.1-fast",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=3000
        )
        return resp.choices[0].message.content.strip()
    except Exception as e:
        return f"Ошибка Grok: {e}"
# ---------- Обработчик /start ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = str(update.message.from_user.id)
    users = load_users()
    if user_id not in users:
        users.add(user_id)
        save_users(users)
    context.user_data.clear()
    context.user_data['state'] = STATE_NONE
    context.user_data['mode'] = None
    await update.message.reply_text(
        "Привет! Я универсальный бот для работы с PDF.\nВыберите режим:",
        reply_markup=get_main_menu()
    )
# ---------- Обработчик кнопок ----------
async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if query.data == "mode_images":
        context.user_data['mode'] = "images"
        context.user_data['state'] = STATE_NONE
        context.user_data['image_files'] = []
        context.user_data['pdf_filename'] = None
        user_dir = os.path.join(TEMP_DIR, str(user_id))
        os.makedirs(user_dir, exist_ok=True)
        await safe_edit_message(query,
            "Режим: PDF из изображений.\nОтправляйте JPG/PNG изображения.",
            reply_markup=get_images_menu()
        )
        return
    if query.data == "mode_text":
        context.user_data['mode'] = "text"
        context.user_data['state'] = STATE_NONE
        await safe_edit_message(query,
            "Режим: PDF из текста.\nВыберите источник:",
            reply_markup=get_text_submenu()
        )
        return
    if query.data == "mode_docx":
        context.user_data['mode'] = "docx"
        context.user_data['state'] = STATE_NONE
        await safe_edit_message(query,
            "Режим: DOCX в PDF.\nОтправьте файл .docx.",
            reply_markup=back_to_main_keyboard()
        )
        return
    if query.data == "back_to_main":
        context.user_data.clear()
        context.user_data['state'] = STATE_NONE
        await safe_edit_message(query, "Выберите режим:", reply_markup=get_main_menu())
        return
    # Режим изображений
    if context.user_data.get('mode') == "images":
        if query.data == "images_view":
            await images_view(update, context)
        elif query.data == "images_set_name":
            await images_prompt_set_name(update, context)
        elif query.data == "images_reorder":
            await images_prompt_reorder(update, context)
        elif query.data == "images_convert":
            await images_convert_to_pdf(update, context)
    # Режим текста
    if context.user_data.get('mode') == "text":
        if query.data == "text_own":
            context.user_data['state'] = STATE_TEXT_WAITING_OWN_TEXT
            await safe_edit_message(query, "Пришлите текст для PDF:", reply_markup=back_to_main_keyboard())
            return
        if query.data == "text_ai":
            context.user_data['state'] = STATE_TEXT_WAITING_AI_PROMPT
            await safe_edit_message(query, "Пришлите промпт для Grok:", reply_markup=back_to_main_keyboard())
            return
    # Режим DOCX
    if context.user_data.get('mode') == "docx":
        if query.data == "docx_keep_original":
            original = context.user_data.get('original_filename', "converted.docx")
            base_name = original.rsplit('.', 1)[0]
            safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", base_name)
            filename = safe_base + ".pdf"
            user_dir = context.user_data.get('user_dir')
            if user_dir:
                output_path = os.path.join(user_dir, filename)
                context.user_data['output_path'] = output_path
            await docx_convert(query.message, context, filename)
            return
        if query.data == "docx_set_new_name":
            context.user_data['state'] = STATE_DOCX_WAITING_FILENAME
            await safe_edit_message(query, "Введите новое имя для PDF :", reply_markup=back_to_main_keyboard())
            return
    if query.data == "show_stats":
        await show_stats(update, context)
    if query.data == "images_cancel":
        await images_cancel(update, context)
    # Админ функции
    if user_id == ADMIN_ID:
        if query.data == "admin_panel":
            await safe_edit_message(query, "Админ панель:", reply_markup=get_admin_menu())
        elif query.data == "admin_broadcast":
            context.user_data['state'] = STATE_ADMIN_BROADCAST
            await query.message.reply_text("Введите сообщение для рассылки:")
        elif query.data == "admin_stats":
            users = load_users()
            await query.message.reply_text(f"Всего пользователей: {len(users)}\nСписок: {', '.join(users)}")
        elif query.data == "admin_ban":
            await query.message.reply_text("Введите ID пользователя для бана:")
# ---------- Админ команды ----------
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.from_user.id != ADMIN_ID:
        await update.message.reply_text("Доступ запрещён.")
        return
    await update.message.reply_text("Админ панель:", reply_markup=get_admin_menu())
async def handle_admin_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.from_user.id != ADMIN_ID:
        return
    try:
        ban_id = update.message.text.strip()
        users = load_users()
        if ban_id in users:
            users.remove(ban_id)
            save_users(users)
            await update.message.reply_text(f"Пользователь {ban_id} забанен.")
        else:
            await update.message.reply_text("Пользователь не найден.")
    except:
        await update.message.reply_text("Ошибка. Введите ID.")
# ---------- Обработчик изображений ----------
async def handle_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get('mode') != "images":
        return
    user_id = update.message.from_user.id
    user_dir = os.path.join(TEMP_DIR, str(user_id))
    os.makedirs(user_dir, exist_ok=True)
    if 'image_files' not in context.user_data:
        context.user_data['image_files'] = []
    photo = update.message.photo[-1]
    file = await photo.get_file()
    file_extension = file.file_path.split('.')[-1].lower()
    if file_extension not in ['jpg', 'jpeg', 'png']:
        await update.message.reply_text("Только JPG или PNG.")
        return
    file_name = f"{uuid.uuid4()}.{file_extension}"
    file_path = os.path.join(user_dir, file_name)
    await file.download_to_drive(file_path)
    context.user_data['image_files'].append(file_path)
    await update.message.reply_text(
        f"Изображение №{len(context.user_data['image_files'])} получено!",
        reply_markup=get_images_menu()
    )
# ---------- Функции для режима изображений ----------
async def images_view(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    image_files = context.user_data.get('image_files', [])
    if not image_files:
        await query.message.reply_text("Нет изображений!", reply_markup=get_images_menu())
        return
    message = "Изображения:\n" + "\n".join(f"{i+1}. {os.path.basename(f)}" for i, f in enumerate(image_files))
    await query.message.reply_text(message, reply_markup=get_images_menu())
async def images_prompt_set_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    context.user_data['state'] = STATE_IMAGES_AWAITING_PDF_NAME
    await query.message.reply_text(
        "Введите имя для PDF:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Отмена", callback_data="images_cancel")]])
    )
async def images_prompt_reorder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    image_files = context.user_data.get('image_files', [])
    if not image_files:
        await query.message.reply_text("Нет изображений!", reply_markup=get_images_menu())
        return
    message = "Текущий порядок:\n" + "\n".join(f"{i+1}. {os.path.basename(f)}" for i, f in enumerate(image_files))
    message += "\nВведите индексы через пробел для нового порядка, например: 2 1 3"
    context.user_data['state'] = STATE_IMAGES_AWAITING_REORDER
    await query.message.reply_text(
        message,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Отмена", callback_data="images_cancel")]])
    )
async def images_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    context.user_data['state'] = STATE_NONE
    await query.message.reply_text("Операция отменена.", reply_markup=get_images_menu())
async def images_convert_to_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    user_dir = os.path.join(TEMP_DIR, str(user_id))
    image_files = context.user_data.get('image_files', [])
    if not image_files:
        await query.message.reply_text("Нет изображений!", reply_markup=get_images_menu())
        return
    valid_files = [f for f in image_files if os.path.exists(f) and f.lower().endswith(('jpg', 'jpeg', 'png'))]
    if not valid_files:
        await query.message.reply_text("Нет валидных изображений!", reply_markup=get_images_menu())
        return
    custom_filename = context.user_data.get('pdf_filename', f"output_{user_id}")
    pdf_filename = f"{custom_filename}.pdf"
    pdf_path = os.path.join(user_dir, pdf_filename)
    try:
        await query.message.reply_text("Конвертирую изображения в PDF...")
        with open(pdf_path, "wb") as f:
            f.write(img2pdf.convert(valid_files))
        await query.message.reply_text("PDF готов! Отправляю...")
        with open(pdf_path, 'rb') as pdf_file:
            await query.message.reply_document(document=InputFile(pdf_file), filename=pdf_filename)
    except Exception as e:
        await query.message.reply_text(f"Ошибка: {str(e)}", reply_markup=get_images_menu())
    finally:
        shutil.rmtree(user_dir, ignore_errors=True)
    context.user_data.pop('image_files', None)
    context.user_data.pop('pdf_filename', None)
    context.user_data['state'] = STATE_NONE
    await query.message.reply_text("PDF отправлен! Вернитесь в главное меню.", reply_markup=get_main_menu())
    context.user_data['mode'] = None
# ---------- Обработчик текста ----------
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    state = context.user_data.get('state', STATE_NONE)
    mode = context.user_data.get('mode')
    user_id = update.message.from_user.id
    # Админ рассылка
    if state == STATE_ADMIN_BROADCAST and user_id == ADMIN_ID:
        users = load_users()
        for uid in list(users):
            try:
                await context.bot.send_message(chat_id=uid, text=text)
            except:
                pass
        await update.message.reply_text("Рассылка завершена.")
        context.user_data['state'] = STATE_NONE
        return
    # Режим изображений
    if mode == "images":
        if state == STATE_IMAGES_AWAITING_PDF_NAME:
            if not text:
                await update.message.reply_text("Имя не может быть пустым.")
                return
            filename = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", text)
            context.user_data['pdf_filename'] = filename
            context.user_data['state'] = STATE_NONE
            await update.message.reply_text(f"Имя: {filename}.pdf", reply_markup=get_images_menu())
        elif state == STATE_IMAGES_AWAITING_REORDER:
            image_files = context.user_data.get('image_files', [])
            try:
                new_order = [int(i) - 1 for i in text.split()]
                if len(new_order) != len(image_files) or any(i < 0 or i >= len(image_files) for i in new_order) or len(set(new_order)) != len(image_files):
                    raise ValueError("Неверный порядок.")
                context.user_data['image_files'] = [image_files[i] for i in new_order]
                message = "Новый порядок:\n" + "\n".join(f"{i+1}. {os.path.basename(f)}" for i, f in enumerate(context.user_data['image_files']))
                context.user_data['state'] = STATE_NONE
                await update.message.reply_text(message, reply_markup=get_images_menu())
            except Exception as e:
                await update.message.reply_text(f"Ошибка: {str(e)}")
    # Режим текста
    if mode == "text":
        if state == STATE_TEXT_WAITING_OWN_TEXT:
            context.user_data["text"] = text
            context.user_data["state"] = STATE_TEXT_WAITING_FILENAME
            await update.message.reply_text("Введите имя PDF :", reply_markup=back_to_main_keyboard())
            return
        if state == STATE_TEXT_WAITING_AI_PROMPT:
            await update.message.reply_text("Grok думает...")
            gen = await generate_with_grok(text)
            context.user_data["text"] = gen
            context.user_data["state"] = STATE_TEXT_WAITING_FILENAME
            await update.message.reply_text(f"Текст от Grok:\n{gen}\n\nВведите имя PDF :", reply_markup=back_to_main_keyboard())
            return
        if state == STATE_TEXT_WAITING_FILENAME:
            filename = text if text.lower() not in ["skip", "пропустить", ""] else "file"
            filename = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", filename) + ".pdf"
            pdf_text = context.user_data.get("text", "")
            if not pdf_text:
                await update.message.reply_text("Текст пустой, невозможно создать PDF.", reply_markup=get_main_menu())
                context.user_data.clear()
                context.user_data['state'] = STATE_NONE
                return
            await update.message.reply_text("Конвертирую текст в PDF...")
            pdf_buf = text_to_pdf_bytes(pdf_text)
            user_dir = os.path.join(TEMP_DIR, str(user_id))
            os.makedirs(user_dir, exist_ok=True)
            pdf_path = os.path.join(user_dir, filename)
            with open(pdf_path, 'wb') as f:
                f.write(pdf_buf.getvalue())
            await update.message.reply_text("PDF готов! Отправляю...")
            with open(pdf_path, 'rb') as pdf_file:
                await update.message.reply_document(
                    document=InputFile(pdf_file), filename=filename, caption="Готово!", reply_markup=get_main_menu()
                )
            os.remove(pdf_path)
            shutil.rmtree(user_dir, ignore_errors=True)
            context.user_data.clear()
            context.user_data['state'] = STATE_NONE
            return
    # Режим DOCX (обработка имени)
    if mode == "docx" and state == STATE_DOCX_WAITING_FILENAME:
        if not text:
            await update.message.reply_text("Имя не может быть пустым.")
            return
        safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", text)
        filename = safe_base + ".pdf"
        user_dir = context.user_data.get('user_dir')
        if user_dir:
            output_path = os.path.join(user_dir, filename)
            context.user_data['output_path'] = output_path
        await docx_convert(update.message, context, filename)
# ---------- Функция конвертации DOCX ----------
async def docx_convert(message, context: ContextTypes.DEFAULT_TYPE, filename: str):
    input_path = context.user_data.get('input_path')
    output_path = context.user_data.get('output_path')
    try:
        await message.reply_text("Конвертирую DOCX в PDF...")
        convert(input_path, output_path)
        await message.reply_text("PDF готов! Отправляю...")
        with open(output_path, 'rb') as pdf_file:
            await message.reply_document(
                document=InputFile(pdf_file),
                filename=filename
            )
        await message.reply_text("✅ Готово!")
    except Exception as e:
        await message.reply_text(f"❌ Ошибка: {str(e)}")
    finally:
        user_dir = context.user_data.get('user_dir')
        if user_dir:
            shutil.rmtree(user_dir, ignore_errors=True)
        context.user_data.pop('user_dir', None)
        context.user_data.pop('input_path', None)
        context.user_data.pop('output_path', None)
        context.user_data.pop('original_filename', None)
    await message.reply_text("Выберите режим:", reply_markup=get_main_menu())
    context.user_data['state'] = STATE_NONE
    context.user_data['mode'] = None
# ---------- Обработчик документов (DOCX) ----------
async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get('mode') != "docx":
        return
    document = update.message.document
    if not document.file_name.lower().endswith('.docx'):
        await update.message.reply_text("Только .docx файлы.")
        return
    user_id = update.message.from_user.id
    user_dir = os.path.join(TEMP_DIR, str(user_id))
    os.makedirs(user_dir, exist_ok=True)
    context.user_data['user_dir'] = user_dir
    original_filename = document.file_name
    base_name = original_filename.rsplit('.', 1)[0]
    safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", base_name)
    input_path = os.path.join(user_dir, safe_base + ".docx")
    output_path = os.path.join(user_dir, safe_base + ".pdf")  # initial
    context.user_data['input_path'] = input_path
    context.user_data['output_path'] = output_path
    context.user_data['original_filename'] = original_filename
    try:
        await update.message.reply_text("Скачиваю файл...")
        file = await document.get_file()
        await file.download_to_drive(input_path)
        keyboard = [
            [InlineKeyboardButton("Оставить прежнее имя", callback_data="docx_keep_original")],
            [InlineKeyboardButton("Задать новое имя", callback_data="docx_set_new_name")],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.message.reply_text("Что делать с именем PDF?", reply_markup=reply_markup)
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {str(e)}")
        shutil.rmtree(user_dir, ignore_errors=True)
        context.user_data.pop('user_dir', None)
# ---------- Статистика ----------
async def show_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    await update.callback_query.message.reply_text(f"📊 Пользователей: {len(users)}", reply_markup=get_main_menu())
# ---------- MAIN ----------
def main():
    os.makedirs(TEMP_DIR, exist_ok=True)
    application = Application.builder().token(TELEGRAM_TOKEN).concurrent_updates(True).build() # Ускорение: concurrent_updates
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("admin", admin_panel))
    application.add_handler(MessageHandler(filters.PHOTO, handle_image))
    application.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    application.add_handler(CallbackQueryHandler(handle_button))
    print("Бот запущен...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)
if __name__ == "__main__":
    main()