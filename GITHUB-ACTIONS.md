# Бесплатный запуск CHAT DPT без вашего ПК — GitHub Actions

## Как это работает

- Для **публичных** репозиториев GitHub бесплатно даёт неограниченные минуты
  стандартных Linux-раннеров (0 ₽, банковская карта не нужна).
- Workflow `.github/workflows/chat-dpt-bot.yml` запускается каждые 5 минут, но
  одновременно работает только один экземпляр. Запуск расшифровывает `state.enc`,
  запускает бота на ~5 ч 45 мин (`BOT_MAX_RUNTIME_SECONDS=20700`), штатно
  останавливает его и сохраняет данные обратно в зашифрованный `state.enc`.
- Пока компьютер выключен, бот живёт на серверах GitHub. VPN не нужен: GitHub,
  Telegram и Pollinations доступны с раннеров напрямую.
- Данные (`users.json`, `coupons.json`, `reminders.json`, `feedback.json`,
  `web_token.txt`) лежат в `state.enc`, зашифрованном паролем `STATE_PASS`.
- Веб-панель в этом режиме недоступна (она слушает `127.0.0.1` внутри раннера).
  Управление — командами в Telegram: `/stats`, `/coupon`, `/coupons`, `/grant`,
  `/broadcast`.

## Ограничения

- Это не полноценный VPS: запуски по расписанию могут задерживаться, между
  запусками бывают паузы в несколько минут. Telegram досылает накопившиеся
  сообщения, когда бот снова выходит на связь.
- GitHub может менять лимиты; длительная нетипичная нагрузка на бесплатных
  раннерах — на ваш риск.
- Pollinations бесплатный: бывают ответы 503 и лимит «1 запрос в 45 секунд».
- Нельзя запускать одновременно локального бота и облачного с одним токеном —
  Telegram вернёт `409 Conflict`.
- Репозиторий публичный: код виден всем. Токены хранятся только в GitHub
  Secrets, данные — в зашифрованном `state.enc`. Пароль `STATE_PASS` должен быть
  длинным; файл `state_pass.local.txt` в репозиторий не загружайте.

## Что нужно

- Бесплатный аккаунт GitHub (регистрация по email).
- Файлы из папки `neuro-bot`:
  - `bot.py`, `requirements.txt`, `state_crypt.py`, `watchdog.py`;
  - `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `DEPLOY.md`, `GITHUB-ACTIONS.md`;
  - `.gitignore`, `.env.example`;
  - `.github/workflows/chat-dpt-bot.yml`;
  - `state.enc` — зашифрованные текущие данные (можно не загружать, тогда бот
    начнёт с чистыми данными);
  - `state_pass.local.txt` — пароль от `state.enc` (НЕ загружать в репозиторий).

## Настройка (через сайт GitHub, без Git)

1. Зарегистрируйтесь на github.com.
2. Создайте **публичный** репозиторий `chat-dpt-bot` (Public, без README,
   `.gitignore` и лицензии).
3. Загрузите файлы в репозиторий:
   - `Add file` → `Upload files` — перетащите файлы проекта, включая `state.enc`.
   - Для файлов с точкой и вложенных путей: `Add file` → `Create new file`, в
     поле имени вставьте путь целиком и вставьте содержимое:
     - `.gitignore`;
     - `.github/workflows/chat-dpt-bot.yml`;
     - `.env.example` (необязательно).
   - **Не загружайте**: `.env`, `state_pass.local.txt`, `data/`, `users.json`,
     `coupons.json`, `reminders.json`, `feedback.json`, `web_token.txt`,
     `*.log`, `__pycache__/`.
4. `Settings` → `Secrets and variables` → `Actions`:
   - **Secrets:**
     - `TELEGRAM_BOT_TOKEN` — токен бота (из `.env`);
     - `STATE_PASS` — пароль из файла `state_pass.local.txt`;
     - `ADMIN_IDS` — ваш Telegram ID (например, `6077341472`);
     - `LLM_API_KEY` — необязательно; если пусто, не добавляйте.
   - **Variables** (можно не задавать — в workflow есть значения по умолчанию):
     - `LLM_BASE_URL` = `https://text.pollinations.ai/openai`;
     - `LLM_MODEL` = `openai-fast`;
     - `LLM_MODELS` = `openai-fast,openai`.
5. Откройте вкладку `Actions`; если предложат включить — нажмите `Enable`.
   Выберите workflow **CHAT DPT bot** → `Run workflow` (или подождите до 5 минут,
   cron запустит сам).
6. В логе запуска должно быть:
   - `Доступные у провайдера модели: openai-fast, openai`;
   - `Run polling for bot @DPTchat_bot id=9266487508 - 'CHAT DPT'`.
7. Остановите локального бота, чтобы не было `409 Conflict`:

   ```powershell
   Stop-ScheduledTask -TaskName "CHAT DPT Bot" -TaskPath "\MultiTool\"
   Unregister-ScheduledTask -TaskName "CHAT DPT Bot" -TaskPath "\MultiTool\" -Confirm:$false
   ```

   После этого локальный компьютер больше не нужен.

## Проверка

- Напишите боту `/start`, `/profile`, `/stats`.
- Админ-команды работают: `/coupons`, `/coupon pro`, `/stats`, `/grant`, `/broadcast`.

## Если Actions не запускаются

- Репозиторий должен быть **Public** (в Private бесплатные минуты ограничены).
- `Settings` → `Actions` → `General` → `Allow all actions and reusable workflows`.
- Workflow должен лежать на ветке по умолчанию (`main`).
- Запуск по расписанию может задерживаться на 10–30 минут при нагрузке GitHub.

## Обновление данных

Если после создания `state.enc` вы ещё общались с локальным ботом, данные
изменились. Чтобы перенести свежие данные: остановите локального бота, затем в
папке `neuro-bot` выполните (пароль — из `state_pass.local.txt`):

```powershell
$env:STATE_PASS = "пароль из state_pass.local.txt"
mkdir data -Force
Copy-Item users.json,coupons.json,reminders.json,feedback.json,web_token.txt data -ErrorAction SilentlyContinue
python state_crypt.py encrypt data state.enc
```

и загрузите обновлённый `state.enc` в репозиторий (Add file → Upload files →
заменить файл).

## Альтернативы, если GitHub не подходит

- **Amvera** — от 170 ₽/мес, при регистрации стартовый баланс 111 ₽ (≈19 дней
  бесплатно); трафик к API Telegram автоматически идёт через иностранный IP —
  VPN не нужен. См. `DEPLOY.md`.
- **Oracle Cloud Always Free / Google Cloud e2-micro** — VPS бесплатно навсегда,
  но при регистрации нужна банковская карта.
- **Старый Android-телефон + Termux** — бесплатно, но телефон должен быть включён.
