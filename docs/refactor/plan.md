# План структурного рефакторинга

| Шаг | Перенос | Проверка |
| --- | --- | --- |
| 1. RAG | `data/pipeline.py` → `app/rag/ingestion/pipeline.py`, команда → `app/rag/cli.py`. `native.py`, `pdf_layout.py`, `structure.py` → `app/rag/ingestion/`. `embeddings.py`, `vector_index.py` → `app/rag/indexing/`. `data/rag.py` → `app/rag/retrieval.py`. | Синтаксис, CLI, сравнение OpenAPI, тесты импорта и поиска. |
| 2. Backend | `app/api/http.py` → `app/backend/api/http.py`. `db.py`, `postgres.py` → `app/backend/db/` как подключение и запросы предметной области. `model.py` → `app/backend/schemas.py`, `auth.py` и `clock.py` → `app/backend/`. Сервисы из корня `app/` → `app/backend/services/`. Сборка FastAPI, графов и фоновых задач → `app/main.py`. Реализация администрирования → `app/backend/manage.py`, команда остаётся в `app/manage.py`. | Запуск через существующий Uvicorn entrypoint, HTTP/OpenAPI, SQLite и ACL. |
| 3. PostgreSQL | `data/postgres.py` → `app/backend/db/connection.py` вместе с низкоуровневым подключением API. `app/agent/checkpoints.py` получает PostgreSQL-подключение от этой фабрики. Инициализация запускает setup checkpointer под действующей advisory-блокировкой через callback. | Проверка сохранения режимов соединений и транзакций, интеграционные тесты на одноразовой базе. |
| 4. Агент | `conversation_tools.py` и `tool_registry.py` → `app/agent/tools/`. Расписание, запись публикаций и бизнес-часть оценки из `app/tools/` → backend services. Генерация черновиков и оценок, планирование поиска → `app/agent/`. Сервис поиска вызывает RAG и соблюдает ACL. | Сравнение схем и списка инструментов и графов, тесты диалога, поиска, устаревших предпросмотров, публикации и PPTX. |
| 5. Оценка | `lectra_eval/` → `evaluation/`. JSON-наборы → `evaluation/datasets/`, существующая синтетическая fixture из `f00988c` → `evaluation/fixtures.py`. Эксперименты уже выделены. | CLI и загрузка прежних наборов, smoke с синтетической fixture и без платного судьи. |
| 6–7. Точки входа и документация | Обновление README, ARCHITECTURE, карты путей и итогового отчёта. Команды Uvicorn и `app.manage` сохраняются. | Пути, схема OpenAPI, запуск frontend, сравнение файлов данных и результатов. |

Низкоуровневый поисковый модуль сохраняет вместе связанные SQL-проекции, запись дочерних фрагментов, выборку активных версий и чтение родительского контекста. Планировщик остаётся на уровне агента. CLI вызывает планировщик и RAG напрямую. RAG не импортирует графы, HTTP и сервисы.

Материалы, локальные индексы, оригиналы, экспорт, модельные кэши и отчёты сохраняют текущие пути. SQL-схема остаётся в `data/schema.sql`. Контрольные 14 запросов остаются по пути, который использует ноутбук. Пакет `data` перестаёт содержать Python-реализацию. Команды `data.pipeline` и `lectra_eval.run_smoke` получают новые документированные пути.

Тесты из предыдущего коммита запускаются из временной копии. Для них достаточно перенаправить старые имена модулей к перенесённым определениям. Сценарии, проверки, gold-наборы и ожидаемые значения сохраняются.
