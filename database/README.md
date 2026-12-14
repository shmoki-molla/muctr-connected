# База данных

Основной запуск выполняется из корня проекта через [docker-compose.yml](../docker-compose.yml). Отдельный database/docker-compose.yml относится к исходной инфраструктуре и не заменяет запуск всего приложения.

PostgreSQL хранит метаданные и версии, MinIO — исходные файлы. Именованные тома сохраняют данные между перезапусками. `docker compose down -v` удаляет тома.

## Миграции

- init-db.sql: исходная схема; 02-auth.sql и 04-portfolio-upload.sql: авторизация и портфолио.
- 03-dev-auth-seed.sql: демонстрационные аккаунты при SEED_DEV_ACCOUNTS=true.
- 05-recommendations.sql: документы, достижения, профили, конкурсы, очередь, аудит и таблицы будущих рекомендаций.
- 06-achievement-imports.sql: предложения распознавания достижений.
- 07-achievement-workflow.sql: версии и проверка достижений.
- 08-academic-profiles.sql: учебные сведения, проверка и источники.
- 09-competition-documents.sql: документы и редакции конкурсов.
- 10-competition-requirements.sql: предложения критериев и проверенные редакции.
- 11-achievement-document-deletions.sql и 12-entity-deletions.sql: удаление загрузок, конкурсов и подтверждённых достижений с сохранением истории.
- 13-llm-extraction.sql: нумерованные пункты требований в результатах разбора и версиях конкурсов, перенос незавершённых заданий на разбор через LLM.
- 14-achievement-manual-retry.sql: перевод заданий по достижениям на ручной повтор, включая ранее запланированные попытки.

Сервис migrate автоматически применяет миграции к существующей базе. Изменение POSTGRES_PASSWORD в .env не меняет пароль уже созданного пользователя PostgreSQL.

## Основные сущности

| Таблицы | Назначение |
| --- | --- |
| portfolio_entries | Исходный архив учебных работ |
| recommendation_documents, document_extractions | Исходные файлы, извлечённый текст и локаторы |
| achievements, achievement_versions, publication_details, achievement_evidence | Достижения, реквизиты, версии и подтверждения |
| achievement_imports | Предложения распознавания |
| academic_profile_versions, academic_profile_evidence | Учебные сведения, периоды и документы |
| competitions, competition_versions, competition_documents | Конкурсы, редакции и файлы |
| competition_extractions, competition_rule_reviews | Предложения LLM и проверка требований |
| processing_jobs, recommendation_audit_events | Очередь и история действий |
| recommendation_runs, recommendation_results | Подготовленная схема будущего отбора; расчёт пока не реализован |

Требования хранятся деревом И/ИЛИ с типизированными критериями и ссылками на источники. Средний балл имеет шкалу, количество достижений — селектор вида. Автоматическое извлечение не публикует условия и не подтверждает достижения. При удалении проверенных сущностей сохраняется история, пользовательские списки и ссылки скрываются.

Тесты используют отдельные БД/схемы и bucket. Команды — в [корневом README](../README.md).
