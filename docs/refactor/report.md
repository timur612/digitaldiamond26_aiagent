# Отчёт о рефакторинге Lectra AI

## Структура и переносы

Исходная структура распределяла runtime между `app/`, `app/api/`, `app/tools/`, `app/agent/` и Python-модулями в `data/`. После рефакторинга FastAPI собирается в `app/main.py`, а runtime разделён между `app/agent/`, `app/backend/` и `app/rag/`. Оценка находится в `evaluation/`. Ноутбуки и экспериментальные результаты остаются в `experiments/`. Подробности исходной структуры и проверок приведены в [аудите](audit.md).

| Исходный путь | Новый путь |
| --- | --- |
| `data/pipeline.py` | `app/rag/ingestion/pipeline.py` и `app/rag/cli.py` |
| `data/native.py`, `data/pdf_layout.py`, `data/structure.py` | Те же файлы в `app/rag/ingestion/` |
| `data/embeddings.py`, `data/vector_index.py` | Те же файлы в `app/rag/indexing/` |
| `data/rag.py` | `app/rag/retrieval.py` |
| `app/api/http.py` | `app/backend/api/http.py`, сборка приложения и жизненный цикл в `app/main.py` |
| `app/db.py`, `app/postgres.py` | `app/backend/db/database.py`, `app/backend/db/repositories.py` |
| `data/postgres.py` и класс `PostgresConnection` из `app/db.py` | `app/backend/db/connection.py`. Инициализация LangGraph и создание checkpointer вынесены в `app/agent/checkpoints.py` |
| `app/auth.py`, `app/clock.py`, `app/model.py` | `app/backend/auth.py`, `app/backend/clock.py`, `app/backend/schemas.py` |
| `app/approvals.py`, `app/calendar_export.py`, `app/conversations.py`, `app/exports.py`, `app/lesson_content.py`, `app/material_index.py`, `app/materials.py` | Те же файлы в `app/backend/services/` |
| `app/tools/schedule.py` | `app/backend/services/schedule.py` |
| `app/tools/draft.py`, `app/tools/review.py` | Генерация в `app/agent/draft.py`, `app/agent/review.py`. Запись публикаций и бизнес-операции с отзывами в `app/backend/services/publications.py`, `app/backend/services/reviews.py` |
| `app/tools/retrieval.py` | Планирование в `app/agent/retrieval.py`, доступ к источникам и поиску в `app/backend/services/retrieval.py`, индексирование опубликованного материала в `app/backend/services/publications.py`, сериализация SQLite-вектора в `app/rag/indexing/embeddings.py` |
| `app/agent/conversation_tools.py`, `app/agent/tool_registry.py` | `app/agent/tools/conversation.py`, `app/agent/tools/registry.py` |
| `app/manage.py` | Реализация в `app/backend/manage.py`. `app/manage.py` сохраняет прежнюю команду и передаёт настройку checkpointer |
| `lectra_eval/run_smoke.py`, `lectra_eval/metrics.py` | `evaluation/run_smoke.py`, `evaluation/metrics.py` |
| `lectra_eval/smoke_cases.json`, `lectra_eval/task_suite.json` | Те же файлы в `evaluation/datasets/` |
| `frontend_streamlitlab/fixtures.py` из `f00988c` | `evaluation/fixtures.py`. Восстановлены существующие синтетические данные с актуальными импортами |

## Архитектурные решения

- Одна фабрика открывает PostgreSQL-соединения для API, CLI и checkpointer. Адаптер SQL, настройки таймаута, транзакции чтения, autocommit и setup под advisory-блокировкой сохранены. Операции записи учебных данных остаются в репозиториях и сервисах.
- Сервисы авторизуют запрос к источникам, агент формирует план поиска, RAG выполняет поиск. Сохранены профили SQLite, PostgreSQL и гибридного поиска. Запись новой версии загрузки и публикация из предпросмотра используют общие RAG-примитивы. Их транзакции и создание связанных записей обслуживают разные сценарии, поэтому каждая операция сохранена.
- SQL, документы, индексы, оригиналы, экспорт, модельные кэши и результаты оценки сохраняют свои пути. `data/processed/retrieval_seed.json` остался на месте, поскольку ноутбук читает его по относительному пути. `data/` больше не содержит Python-модулей приложения.
- Маркеры старых пакетов `app/api`, `app/tools` и `data` утратили назначение после переноса. Ссылки на удалённый ранее Streamlit и скрипт моковой базы заменены действующими командами. SQLite и PostgreSQL-поиск без Qdrant востребованы текущими профилями и остаются в приложении.
- Команды `python -m data.pipeline` и `python -m lectra_eval.run_smoke` заменены на `python -m app.rag.cli` и `python -m evaluation.run_smoke`. Флаги и путь к текущим отчётам оценки сохранены.

## Выполненные проверки

| Этап | Результат |
| --- | --- |
| Исходное состояние | Uvicorn запустился на временной SQLite. TypeScript прошёл. В текущем дереве отсутствовали каталог `tests` и fixture runner, поэтому обычный `unittest discover -s tests` и `lectra_eval.run_smoke --help` завершились ошибками. Все 24 теста из `f00988c` прошли на отдельном экземпляре PostgreSQL 17. |
| RAG | После переноса прошли 24 теста. Все 14 запросов из контрольного набора выполнены на прежнем профиле PostgreSQL и на гибридном профиле. В каждом профиле полностью совпали 84 результата, включая порядок, содержимое и оценки. Гибридный прогон использовал отдельный Qdrant, 10 версий документов и 791 точку в каждой тестовой коллекции, локальные Giga Embeddings и BGE и сохранённые планы запросов. |
| Backend и PostgreSQL | На каждом этапе прошли 24 теста. Полная OpenAPI-схема и список 31 маршрута совпали с исходными. Проверены режимы чтения и записи API, autocommit CLI, параметры запросов и доступ к PostgreSQL. |
| LangGraph и HITL | Прошли 24 теста. Совпали структура обоих графов, описания и схемы 8 инструментов и списки инструментов по сценариям. Новая версия продолжила диалоги, сохранённые исходной версией в SQLite и PostgreSQL. Проверены RLS и отзыв прав, устаревшие предпросмотры, повторное подтверждение, отмена и HTTP 409 при попытке подтвердить отменённый предпросмотр. Проверены редактируемый PPTX и iCalendar. |
| Evaluation | Прошёл `evaluation.run_smoke --help`. Оба JSON-набора совпали с исходными побайтно. Для всех 15 кейсов проверены подготовка fixture, вход, профиль и создание диалога. Через `run_case` проверены открытие предпросмотра и повторное подтверждение. |
| Точки входа и frontend | Запустились штатный Uvicorn с `--reload` и Next.js. Через прокси проверены страница приложения, вход, HttpOnly cookie, профиль, расписание, каталог материалов и выход. Прошёл `npm run typecheck`. Выполнены `init-db`, `courses`, `ingest`, `search`, `index`, `watch --help` и `app.manage load-demo`. |
| Финальная проверка | Прошли проверка синтаксиса и импорта 58 модулей, проверка границ и отсутствия циклических зависимостей, повторное сравнение контракта и все 24 теста. |

Исторические тесты запускались из временной копии `f00988c`. При переносах проверочный процесс сопоставлял старые имена модулей с новыми. Тела тестов, их проверки и ожидаемые результаты сохранены. PostgreSQL, Qdrant, временные SQLite и каталоги экспорта были выделены для проверки. Для Uvicorn с `--reload` и Next.js потребовался запуск вне ограничений песочницы Windows на создание дочерних процессов.

## Проверки с внешними моделями

Полный E2E-прогон 15 задач с GigaChat и OpenRouter не запускался из-за стоимости вызовов. Прежние 13/15, Groundedness 100% и Truthfulness 99,2% относятся к историческому прогону. Расширенный набор из 60 сценариев проверен на загрузку и сохранность.

## Команды

Из корня репозитория в активированном окружении Python. Для PostgreSQL и гибридного RAG укажите `LECTRA_DATABASE_URL` и `LECTRA_QDRANT_URL`.

```powershell
python -m app.rag.cli init-db
python -m uvicorn app.main:app --reload
python -m app.rag.cli ingest
python -m app.rag.cli index
python -m evaluation.run_smoke --output data/storage/lectra-smoke-refactor.json
```

Для полного оценочного прогона задайте настройки GigaChat и судьи `JUDGE_BASE_URL`, `JUDGE_MODEL` и `JUDGE_API_KEY`. Для запуска Next.js выполните следующие команды в `frontend/`.

```powershell
npm ci
npm run dev
npm run typecheck
```

Дополнительные команды приведены в [README.md](../../README.md).
