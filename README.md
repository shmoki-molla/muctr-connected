# РХТУ — портфолио и подготовка конкурсного отбора

React/TypeScript, Go API, PostgreSQL, MinIO и Python-обработчик документов. Разработано для локального запуска через Docker Desktop; сервисы моделей работают отдельно на Windows с GPU.

## Функциональность


- Авторизация студента и администратора, сессии, разграничение доступа, загрузка, поиск и скачивание учебных работ.
- Достижения: загрузка подтверждений, извлечение сведений, редактирование черновиков, отправка и проверка администратором, версии, история решений, отзыв и обработка дублей.
- Учебный профиль: курс, уровень и направление образования, статус обучения, средний балл со шкалой, периоды, подтверждающие документы и ручная проверка.
- Конкурсы: каталог, положения и приложения, редакции, извлечение критериев, редактор И/ИЛИ, проверка и публикация условий.
- Удаление неудачных загрузок; администратор может удалить конкурс и подтверждённое достижение. Проверенная история сохраняется, связанные записи скрываются.
- PDF/DOCX читаются локально; изображения и сканированные страницы PDF проходят OCR Tesseract. Публикации разбирает дообученная GLiNER, конкурсы — Qwen3.5-2B и LFM3-1.7B через llama.cpp.

Извлечённые сведения необходимо проверять по оригиналу; модели не подтверждают документы автоматически.

## Запуск на текущем компьютере

В PowerShell из корня проекта, при наличии локального Python-окружения, моделей и llama.cpp:

```powershell
.\Start-PublicationModel.ps1 -Background
.\Start-CompetitionModel.ps1 -Background
docker compose up -d --build
docker compose ps -a
```

Интерфейс: http://localhost:5173. API: http://localhost:8080/api/health. MinIO: http://localhost:9001. Сервисы моделей слушают порты 8091 и 8092; Docker обращается к ним через host.docker.internal. Только Docker не запускает модели Windows.

При первом запуске параметры берутся из `.env.example`; скрипты моделей создают `.env` и ключи доступа, если их ещё нет. `.env` не публикуется. При изменении кода сервиса конкурсов: `.\Start-CompetitionModel.ps1 -Background -Restart`.

Миграции `02`, `04`–`12` выполняет сервис migrate. Успешный статус Exited (0) у migrate и minio-init нормален. Обновлять проект можно той же командой Compose; `docker compose down -v` удаляет данные томов.

Если порт 9000 занят, остановите использующий его сервис либо измените внешний порт MinIO в Compose. Обычная остановка проекта: `docker compose down` без `-v`.

Локальные тестовые аккаунты при `SEED_DEV_ACCOUNTS=true`:

| Роль | Email | Пароль |
| --- | --- | --- |
| Администратор | admin@muctr.local | Admin123!dev |
| Студент | i.petrov@university.local | Student123!dev |
| Студент | m.sidorova@university.local | Student123!dev |

Перед внешним размещением замените демонстрационные пароли и ключи, отключите seed и настройте HTTPS/cookie/origins. Подтверждение email и восстановление пароля не реализованы.

## Модели и данные после клонирования

Модели и датасеты в Git не входят. Файлы `models/put_model_here.txt` и `datasets/put_dataset_here.txt` указывают места для локальных файлов.

- Конкурсы: `models/Qwen3.5-2B-Q4_K_M.gguf` и `models/LFM3-1.7B-Q4_K_M.gguf`.
- Публикации: полный комплект INT8 checkpoint в `processor/experiments/.venv/article-int8-v2/`, включая model_int8.pt, конфигурации и токенизатор.
- Python: `processor/experiments/.venv/Scripts/python.exe`; окружение нужно создать локально, оно не переносится через Git.
- llama.cpp b12329: локальная установка `.tools/llama.cpp/` и installation.json. Установщик: `.\Install-LlamaCpp.ps1`; рабочий сервис конкурсов требует доступный GPU, CPU fallback отключён.

Подробности: [обработчик и модели](processor/README.md), [обучение и INT8](processor/experiments/README.md), [база данных](database/README.md), [интерфейс](frontend/README.md).

## Проверки

Интеграционные проверки используют отдельные тестовые PostgreSQL/MinIO:

```powershell
docker compose -p muctr-check -f compose.test.yml run --build --rm tools
docker compose -p muctr-check -f compose.test.yml run --rm node-tools
docker compose -p muctr-check -f compose.test.yml run --build --rm processor-tools
docker compose -p muctr-check -f compose.test.yml down
```

