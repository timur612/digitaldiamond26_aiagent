# Аудит Lectra AI

Аудит проведён на версии `433fca9`. Локальные изменения в `.gitignore` сохранены. Инструкции репозитория найдены в `AGENT.md` с заголовком AGENTS.md.

## Карта точек входа и зависимостей

| Точка входа | Зависимости и назначение |
| --- | --- |
| `uvicorn app.main:app` | `app.main` реэкспортирует экземпляр и фабрику из `app.api.http`. FastAPI поднимает граф действий, граф диалога с PostgreSQL или SQLite checkpointer и фоновые задачи PPTX и Qdrant. |
| `POST /agent`, `POST /agent/intent`, `POST /conversations/{thread_id}/turns` | Явный LangGraph действий, определение намерения и LangGraph диалога. Свободный диалог регистрирует инструменты в `app/agent/conversation_tools.py` и ограничивает их через `tool_registry.py`. |
| Остальные HTTP-маршруты | Сессии `/auth/*`, `/me`, материалы и календарь, цитаты, создание диалога, расписание, версии черновиков, подтверждение и отмена, экспорт. Маршруты зарегистрированы в одном модуле, Next.js обращается к ним через собственный прокси. |
| `python -m app.manage` | `create-teacher`, `load-demo`, `grant-course`. Использует backend Database, пароль из терминала и запись демоматериала. |
| `python -m data.pipeline`, `python data/pipeline.py` | `init-db`, `courses`, `ingest`, `watch`, `index`, `search`. При гибридном CLI-поиске вызывает планировщик агента. |
| `python -m lectra_eval.run_smoke` | 15 E2E-кейсов, временная SQLite на кейс, FastAPI TestClient, OpenRouter judge и опциональный LangSmith. Файл из 60 сценариев описывает расширенный набор. |
| `python -m experiments.bootstrap_tools` | Локальный эксперимент few-shot. Его JSON-результат опционально читает агент по переменной `LECTRA_TOOL_DEMOS_PATH`. |
| `npm run dev` в `frontend` | Next.js вызывает контракт API по HTTP. Python-импорты из frontend отсутствуют. |

## Классификация файлов

| Категория | Файлы и наблюдения |
| --- | --- |
| Active runtime | `app/main.py`, `app/api/http.py`, все модули `app/agent/`, `app/model.py`, `app/auth.py`, `app/clock.py`, `app/conversations.py`, `app/approvals.py`, `app/lesson_content.py`, `app/calendar_export.py`, `app/exports.py`. |
| Active runtime | `app/materials.py` валидирует и сохраняет загрузку с ACL, вызывает общую обработку файлов. `app/material_index.py` обслуживает очередь векторизации. `data/native.py`, `data/pdf_layout.py`, `data/structure.py`, `data/embeddings.py`, `data/rag.py`, `data/vector_index.py` обслуживают парсинг, индексацию и выдачу. |
| Active runtime / CLI | `data/pipeline.py` содержит CLI и разделяемую обработку документов. `app/tools/schedule.py` обслуживает API и агента. `app/tools/draft.py`, `app/tools/review.py` совмещают генерацию и сохранение. `app/tools/retrieval.py` содержит планирование запроса, доступ к выдаче с ACL и индексирование публикаций. |
| Active runtime / CLI / duplicate candidate | `app/db.py` управляет SQLite и PostgreSQL API с адаптацией SQL-параметров и режимами чтения и записи. `data/postgres.py` управляет подключением CLI и инициализацией схемы. LangGraph открывает своё подключение из HTTP-фабрики. `app/postgres.py` содержит SQL для черновиков, сдач, отзывов, прав и индексации публикаций. |
| CLI / maintenance | `app/manage.py`, точка входа `data/pipeline.py`. |
| Evaluation | `lectra_eval/run_smoke.py`, `metrics.py`, `smoke_cases.json` (15 кейсов), `task_suite.json` (60 сценариев), `data/processed/retrieval_seed.json` (14 контрольных запросов). |
| Experimental | `experiments/bootstrap_tools.py`, `experiments/rag.ipynb`, `experiments/gigachat_exp.ipynb` и JSON-результаты экспериментов. |
| Data / generated artifact | `data/raw/`, `data/processed/`, `data/storage/`, индексы и кэши, `data/schema.sql` как вход инициализации PostgreSQL. |
| Dead code candidate | Пустые маркеры старых Python-пакетов при переносе. Документированные ссылки на удалённые `scripts.seed_mock_db` и Streamlit устарели. Удаление прежних веток SQLite и PostgreSQL legacy search не предлагается, обе включаются настройками. |

До рефакторинга основные связи выглядят как `Next.js → HTTP → графы и сервисы → DB и data.*`. В обратном направлении `data.pipeline` вызывает агентский планировщик в CLI, а `data.postgres` запускает миграции LangGraph. Бизнес-сервисы импортируют смешанные модули `app.tools`. Разница между тремя PostgreSQL-подключениями охватывает фабрику курсоров, режим транзакций, таймаут и подготовку выражений. Их вызовы требуется свести к одному месту с сохранением этих режимов.

Поиск ссылок охватил документацию, файлы конфигурации, frontend, SQL и notebooks. В текущем дереве отсутствуют shell-скрипты запуска. `experiments/rag.ipynb` читает контрольную выборку по относительному пути `../data/processed/retrieval_seed.json`. SQL содержит имена таблиц, представлений, ролей и настройки RLS. Перенос Python-модулей этих имён не затрагивает.

## Исходное состояние проверок

- CLI `data.pipeline --help` и `app.manage --help` запускаются. TypeScript `npm run typecheck` проходит.
- `python -m unittest discover -s tests` завершается ошибкой отсутствия каталога `tests`. Последний коммит удалил три тестовых файла, стенд Streamlit и скрипты моковой базы. Тесты доступны в предыдущем коммите `f00988c`.
- `python -m lectra_eval.run_smoke --help` завершается ошибкой импорта `frontend_streamlitlab.fixtures`. Синтетическая fixture доступна в `f00988c`.
- До начала переноса Uvicorn запустился на временной SQLite. Зафиксированы OpenAPI, 31 маршрут FastAPI, 8 инструментов с описаниями и схемами, списки инструментов по сценариям и оба графа.
- Все 24 теста из `f00988c` прошли на отдельном экземпляре PostgreSQL. В той же изолированной среде зафиксированы результаты 14 контрольных запросов на курсе из `data/raw/cifra_gorod`. Для гибридного сравнения исходная версия загружена из `433fca9` во временный каталог.
