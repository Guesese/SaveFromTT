# Сводка по исследованию: Inline Telegram-бот для скачивания TikTok-видео

> Дата: 2026-11-30

> Обновление: это исходное исследование, оно описывает состояние на дату выше. Текущая реализация уже поддерживает фото-карусели в личном чате через `gallery-dl`; актуальные команды и ограничения см. в [README.md](README.md).

---

## 1. Скачивание видео из TikTok

### Инструмент: `yt-dlp`

**yt-dlp** — форк youtube-dl, де-факто стандарт для скачивания видео с TikTok и 1800+ других сайтов.

**Ключевые факты:**
- По умолчанию скачивает видео **без водяного знака** TikTok (берёт поток `download_addr` из CDN)
- Поддерживает как полные ссылки (`tiktok.com/@user/video/...`), так и короткие (`vm.tiktok.com/...`)
- Имеет полноценный **Python API** — можно использовать как библиотеку без вызова CLI
- **Критически важно** держать в актуальной версии — TikTok часто меняет API
- Фото-карусели (slideshows) обрабатываются иначе и могут вызывать ошибки

**Python API — извлечение метаданных без скачивания:**
```python
import yt_dlp

with yt_dlp.YoutubeDL({}) as ydl:
    info = ydl.extract_info(url, download=False)
    # info['url']       — прямая ссылка на видео
    # info['title']     — описание
    # info['uploader']  — автор
    # info['duration']  — длительность в секундах
    # info['thumbnail'] — URL превью
```

**Скачивание в файл:**
```python
ydl_opts = {
    'outtmpl': 'downloads/%(id)s.%(ext)s',
    'format': 'best',
}
with yt_dlp.YoutubeDL(ydl_opts) as ydl:
    info = ydl.extract_info(url, download=True)
```

---

## 2. Telegram Bot API — Inline Mode

### Как работает inline-режим
1. Пользователь набирает в любом чате: `@botname <ссылка на TikTok>`
2. Telegram отправляет боту `InlineQuery` с текстом запроса
3. Бот отвечает через `answerInlineQuery` с массивом результатов
4. Пользователь кликает на результат — он отправляется **в текущий чат**

### Настройка у BotFather
- `/setinline` — включить inline-режим (обязательно!)
- `/setinlinefeedback` — включить получение `chosen_inline_result` (нужно для подхода с отложенной отправкой)

### Два способа отправки видео inline

#### Способ A: `InlineQueryResultVideo` (по URL)
```python
InlineQueryResultVideo(
    id="vid_1",
    video_url="https://direct-link-to-video.mp4",
    mime_type="video/mp4",
    thumbnail_url="https://link-to-thumbnail.jpg",
    title="Название видео",
    caption="Описание"
)
```
- Telegram сам скачает видео по URL
- **Лимит: 20 МБ** (Telegram скачивает по URL)
- Нужен прямой URL на .mp4 и URL на превью (JPEG)

#### Способ B: `InlineQueryResultCachedVideo` (по file_id) ✅ Рекомендуемый
```python
InlineQueryResultCachedVideo(
    id="vid_1",
    video_file_id="BAACAgIAAxkBA...",
    title="Название видео",
    caption="Описание"
)
```
- Видео уже загружено на серверы Telegram
- **Нет ограничения по размеру** — мгновенная доставка
- Требуется предварительная загрузка через `send_video` (до 50 МБ)

### Лимиты Telegram Bot API
| Операция | Лимит |
|---|---|
| Загрузка файла через `send_video` (multipart) | **50 МБ** |
| Загрузка по URL | **20 МБ** |
| Скачивание через `getFile` | **20 МБ** |
| Отправка через `file_id` (кеш) | **Без ограничений** |
| Local Bot API Server | **2 ГБ** |

### Подход с `chosen_inline_result` + `edit_message_media`
Позволяет показать placeholder (например «⏳ Загрузка...»), а затем заменить его на готовое видео:

1. При `InlineQuery` → отправить заглушку (текст/фото) с inline-клавиатурой
2. При `ChosenInlineResult` → получить `inline_message_id`
3. Скачать видео, загрузить в канал-хранилище → получить `file_id`
4. Вызвать `edit_message_media(inline_message_id=..., media=InputMediaVideo(file_id))`

**Важно:** 
- `inline_message_id` появляется только если у исходного результата есть inline-клавиатура
- При редактировании нельзя загружать локальные файлы — только `file_id` или URL

---

## 3. Фреймворк: aiogram 3

**aiogram** — самый популярный асинхронный Telegram-фреймворк для Python.

**Почему aiogram 3:**
- Полностью асинхронный (asyncio) — идеально для I/O-bound задач (скачивание + загрузка)
- Нативная поддержка inline-режима
- Роутеры, мидлвари, фильтры
- Активно поддерживается
- Отличная документация на русском

**Основные компоненты для проекта:**
- `InlineQuery` — обработка inline-запроса
- `ChosenInlineResult` — реакция на выбор результата пользователем
- `InlineQueryResultCachedVideo` — отправка кешированного видео
- `InlineQueryResultArticle` — отправка заглушки-плейсхолдера
- `bot.send_video()` — загрузка видео в канал-хранилище
- `bot.edit_message_media()` — замена заглушки на видео

---

## 4. Архитектурные решения

### Рекомендуемый поток работы

```
Пользователь: @bot https://tiktok.com/...
     │
     ▼
[InlineQuery handler]
  ├─ Валидация URL (regex TikTok)
  ├─ extract_info (yt-dlp, download=False) — получить метаданные
  └─ answerInlineQuery → InlineQueryResultArticle (заглушка "⏳ Загрузка...")
                          с InlineKeyboardMarkup (пустая кнопка)
     │
     ▼  (пользователь кликает результат)
[ChosenInlineResult handler]
  ├─ Получить inline_message_id
  ├─ Скачать видео (yt-dlp, download=True) → tmp файл
  ├─ send_video в канал-хранилище → получить file_id
  ├─ edit_message_media(inline_message_id, InputMediaVideo(file_id))
  └─ Удалить tmp файл
```

### Альтернативный (простой) поток
```
Пользователь: @bot https://tiktok.com/...
     │
     ▼
[InlineQuery handler]
  ├─ Валидация URL
  ├─ Скачать видео (yt-dlp) → tmp
  ├─ send_video в канал-хранилище → file_id
  ├─ answerInlineQuery → InlineQueryResultCachedVideo(file_id)
  └─ Удалить tmp
```
⚠️ Этот подход проще, но медленнее — пользователь ждёт, пока inline-результат появится.

---

## 5. Зависимости

```
aiogram>=3.0
yt-dlp>=2024.0
aiohttp  (входит в зависимости aiogram)
python-dotenv  (для конфигурации)
```

---

## 6. Переменные окружения

```env
BOT_TOKEN=...             # Токен бота от @BotFather
STORAGE_CHAT_ID=...       # ID канала-хранилища для кеширования видео
```

---

## 7. Потенциальные проблемы и решения

| Проблема | Решение |
|---|---|
| TikTok меняет API → yt-dlp ломается | Автообновление yt-dlp, обработка ошибок |
| Видео > 50 МБ | Ограничить размер + сообщение пользователю, или Local Bot API |
| Inline timeout (< 10 сек на ответ) | Подход с заглушкой + edit_message_media |
| Одновременные запросы одного URL | Кеширование file_id по URL (dict / Redis) |
| TikTok-карусели (фото) | На момент исследования не поддерживались. Сейчас отправляются альбомом в личном чате; inline-сценарий ограничен возможностями Bot API. |
| Telegram кеширует inline-результаты | `cache_time=1` + `is_personal=True` |
