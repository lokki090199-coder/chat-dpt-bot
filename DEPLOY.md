# Перенос CHAT DPT на внешний сервер (чтобы работал при выключенном ПК)

> Бесплатный вариант без VPS и карты — GitHub Actions: см. `GITHUB-ACTIONS.md`.

Бот работает 24/7 на VPS в Docker. VPN на сервере не нужен: он сам обращается
к `api.telegram.org` по исходящему соединению.

## Что нужно

- VPS с Linux (Ubuntu 22.04/24.04), минимум 1 vCPU, 1 ГБ ОЗУ, 10 ГБ SSD.
- Подойдёт любой провайдер с оплатой из РФ: Timeweb Cloud, Selectel, Beget,
  Aeza, REG.RU и т.п. (ориентир — от ~200–400 ₽/мес).
- Доступ по SSH (IP, пользователь, ключ или пароль).

## Что уже подготовлено

- `Dockerfile` — образ с ботом и веб-панелью;
- `docker-compose.yml` — контейнер с автоперезапуском (`restart: unless-stopped`), панель слушает только `127.0.0.1:8080`;
- данные хранятся в `./data` и переживают перезапуск/пересоздание контейнера;
- `bot.py` читает папку данных из `DATA_DIR` (в контейнере — `/data`).

## Установка на сервере

1. Подключитесь к серверу:

   ```bash
   ssh root@IP_СЕРВЕРА
   ```

2. Установите Docker и compose:

   ```bash
   apt update
   apt install -y docker.io docker-compose-v2
   systemctl enable --now docker
   ```

3. Скопируйте папку проекта на сервер (с вашего ПК):

   ```bash
   scp -r "C:\Users\semen\Documents\MultiTool\HomeChats\Chat-73\neuro-bot" root@IP_СЕРВЕРА:/opt/chat-dpt
   ```

4. На сервере перенесите данные в `data/` (файлы должны лежать там):

   ```bash
   cd /opt/chat-dpt
   mkdir -p data
   cp -n users.json coupons.json reminders.json feedback.json web_token.txt data/ 2>/dev/null || true
   ```

   Файл `.env` должен лежать рядом с `docker-compose.yml` — он передаёт токен бота и настройки.

5. Соберите и запустите:

   ```bash
   docker compose up -d --build
   ```

6. Проверьте:

   ```bash
   docker compose logs -f bot
   curl http://127.0.0.1:8080/healthz
   ```

   В логе должно быть `Run polling for bot @DPTchat_bot ...`.

7. Панель администратора — через SSH-туннель с вашего ПК:

   ```bash
   ssh -L 8080:127.0.0.1:8080 root@IP_СЕРВЕРА
   ```

   затем откройте `http://127.0.0.1:8080/?token=ТОКЕН` (токен — в `data/web_token.txt`).

## После переноса

- **Остановите локального бота на ПК**, иначе два экземпляра с одним токеном
  конфликтуют (`409 Conflict`). Удалить задачу Windows:

  ```powershell
  Stop-ScheduledTask -TaskName "CHAT DPT Bot" -TaskPath "\MultiTool\"
  Unregister-ScheduledTask -TaskName "CHAT DPT Bot" -TaskPath "\MultiTool\" -Confirm:$false
  ```

- Обновление: заменяете файлы и выполняете `docker compose up -d --build`.
- Бэкап: копируйте папку `data/` (там пользователи, купоны, напоминания).

## Настройки

- `DATA_DIR` — папка с данными (по умолчанию — папка скрипта, в Docker — `/data`).
- `WEB_HOST` / `WEB_PORT` — адрес веб-панели.
- Модели: бесплатный Pollinations отдаёт только `openai-fast` и `openai`;
  для других моделей нужен ключ провайдера (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODELS`).
