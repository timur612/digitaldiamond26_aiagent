# Архитектура Lectra AI

Lectra AI — модульный монолит с отдельным веб-интерфейсом. FastAPI объединяет графы агента, сервисы преподавателя, RAG и фоновые задачи. Точка сборки приложения — [app/main.py](app/main.py).

## Система целиком

```mermaid
flowchart TB
    accTitle: Сервисы Lectra AI в Docker Compose
    accDescr: Браузер работает с API через Next.js. FastAPI объединяет агента, прикладные сервисы, RAG и фоновые задачи. Grafana показывает метрики из Prometheus и трассировки из Tempo.

    Teacher(["Преподаватель"]) --> UI["Next.js<br/>Интерфейс и серверный прокси"]

    subgraph Backend["Python-контейнер"]
        direction TB
        API["FastAPI<br/>Маршруты и аутентификация"]
        Agent["LangGraph<br/>Диалог и отдельные действия"]
        Services["Сервисы преподавателя<br/>Расписание · материалы · подтверждение"]
        RAG["RAG<br/>Импорт · индексация · поиск"]
        Workers["Фоновые задачи<br/>Индексация · экспорт PPTX"]

        API --> Agent & Services
        Agent --> Services
        Services --> RAG
        Workers --> RAG
    end

    UI -->|"HTTP / SSE"| API
    Agent -->|"Запросы к моделям"| LLM["Шлюз GigaChat"]

    subgraph Storage["Хранилища"]
        PG[("PostgreSQL<br/>Данные и состояние диалогов")]
        QD[("Qdrant<br/>Векторный индекс")]
        Files[("Тома Docker<br/>Оригиналы и файлы экспорта")]
    end

    Agent -.->|"Контрольные точки диалога"| PG
    Services --> PG
    RAG --> PG & QD & Files
    Workers --> Files

    subgraph Observability["Наблюдаемость"]
        Prom["Prometheus"]
        Tempo["Tempo"]
        Grafana["Grafana"]
        Grafana --> Prom & Tempo
    end

    Prom -.->|"Опрашивает /metrics"| API
    API -.->|"Трассировки OpenTelemetry"| Tempo

    classDef entry fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef compute fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef storage fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef metrics fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    class Teacher,UI,API entry
    class Agent,Services,RAG,Workers,LLM compute
    class PG,QD,Files storage
    class Prom,Tempo,Grafana metrics
```

Серверный прокси Next.js хранит токен сессии в cookie и передаёт его в FastAPI. API проверяет преподавателя, а сервисы проверяют права на выбранные дисциплину и группу. Фоновые задачи работают в процессе FastAPI. [Прокси Next.js](frontend/app/api/lectra/%5B...path%5D/route.ts) · [Маршруты API](app/backend/api/http.py)

## Агент

```mermaid
flowchart TB
    accTitle: Два входа в агент LangGraph
    accDescr: Диалог выбирает сценарий по намерению и при необходимости вызывает инструменты. Запрос с явным действием идёт по короткому графу. Черновики и отзывы возвращаются на подтверждение преподавателю.

    subgraph Conversation["Диалог · POST /conversations/…/turns"]
        direction TB
        Message["Реплика и контекст диалога"] --> Router["GigaChat<br/>Классификация намерения"]
        Router -->|"Свободный диалог"| Model["GigaChat<br/>Ответ или вызов инструментов"]
        Router -->|"Готовый план или ответ"| Execute["Выполнение плана<br/>или готовый ответ"]
        Model --> Validate{"Вызовы и цитаты<br/>прошли проверку?"}
        Validate -->|"Корректный вызов"| Tools["Инструменты сценария"]
        Tools --> Context["Обновление контекста"]
        Context -->|"Нужен следующий шаг"| Model
        Context -->|"Запрос на черновик готов"| Finalize["Сборка результата"]
        Validate -->|"Корректный ответ"| Finalize
        Validate -->|"Ошибка"| Retry{"Осталась попытка<br/>исправления?"}
        Retry -->|"Да, одна"| Model
        Retry -->|"Нет"| Finalize
        Execute --> Reply["Ответ · уточнение · результат"]
        Finalize --> Reply
    end

    subgraph Actions["Отдельное действие · POST /agent"]
        direction TB
        Request["Типизированный запрос"] --> Access["Проверка прав"]
        Access --> Dispatch["Расписание · поиск<br/>черновик · проверка работы"]
    end

    Tools --> Services["Прикладные сервисы и RAG"]
    Dispatch --> Services
    Execute & Finalize & Dispatch -->|"Черновик или отзыв"| Preview["Сохранённый предпросмотр"]
    Preview --> Review{"Решение преподавателя"}
    Review -->|"Подтвердить"| Publish["Публикация или сохранение оценки"]
    Review -->|"Отменить"| Cancel["Закрытие предпросмотра"]
    Reply -.-> Checkpoint[("PostgreSQL<br/>Состояние по thread_id")]
    Checkpoint -.-> Message

    classDef entry fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef compute fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef decision fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef result fill:#dcfce7,stroke:#16a34a,color:#14532d
    class Message,Request,Reply entry
    class Router,Model,Tools,Context,Execute,Finalize,Access,Dispatch,Services compute
    class Validate,Retry,Review decision
    class Checkpoint,Preview,Publish,Cancel result
```

Диалог делегирует типизированные запросы графу действий. Свободный диалог ограничен четырьмя раундами инструментов и пятью вызовами за раунд. При повторной ошибке валидации граф возвращает проверенные данные или уточнение. Для обоих входов API может вернуть JSON или поток SSE с событиями `search`, `preview` и итоговым `result` либо `error`. [Граф диалога](app/agent/conversation.py) · [Граф действий](app/agent/actions.py) · [Поток событий](app/backend/api/agent_stream.py)

Подтверждение — отдельный запрос к API. Сервис повторно проверяет права и состояние предпросмотра в транзакции. Повторное подтверждение возвращает уже сохранённый результат. [Сервис предпросмотров](app/backend/services/approvals.py)

## RAG

```mermaid
flowchart TB
    accTitle: Индексация и гибридный поиск по материалам
    accDescr: Импорт сохраняет версии, фрагменты и векторы. При поиске права и дата определяют доступные версии для BM25 и Qdrant. RRF объединяет кандидатов, BGE переранжирует их, а ответ содержит цитаты и родительский контекст.

    subgraph Ingest["Подготовка индекса"]
        direction TB
        Input["Веб-загрузка или файловый импорт"] --> Parse["Извлечение структуры<br/>Текст · таблицы · списки"]
        Input --> Originals[("Архив оригиналов")]
        Parse --> Chunks["Родительские блоки и дочерние фрагменты<br/>Разделы · страницы · слайды"]
        Chunks --> PG[("PostgreSQL<br/>Версии · текст · связи фрагментов")]
        PG --> Embed["Giga Embeddings<br/>Векторы фрагментов"]
        Embed --> QD[("Qdrant<br/>Векторы и ID версий")]
    end

    subgraph Retrieve["Гибридный поиск"]
        direction TB
        Query["Запрос и контекст занятия"] --> Plan["Планировщик GigaChat<br/>Прямой поиск · переформулировка · подзапросы"]
        Plan --> Filter["Доступные активные версии<br/>Курс · группа · тип · граница по дате"]
        Filter --> BM25["BM25<br/>Поиск по словам в PostgreSQL"]
        Filter --> Dense["Giga Embeddings + Qdrant<br/>Поиск по смыслу"]
        BM25 & Dense --> Fusion["RRF<br/>Объединение выдач"]
        Fusion --> BGE["BGE<br/>Переранжирование кандидатов"]
        BGE --> Parent["Добавление родительского контекста"]
        Parent --> Evidence["Фрагмент и citation_id<br/>Версия · раздел · страница или слайд"]
    end

    PG -.-> BM25
    PG -.-> Parent
    QD -.-> Dense

    classDef entry fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef indexing fill:#ccfbf1,stroke:#0d9488,color:#134e4a
    classDef search fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef output fill:#dcfce7,stroke:#16a34a,color:#14532d
    class Input,Query entry
    class Parse,Chunks,Embed,Originals,PG,QD indexing
    class Plan,Filter,BM25,Dense,Fusion,BGE,Parent search
    class Evidence output
```

Планировщик агента составляет подзапросы и определяет, нужно ли ограничить поиск пройденными темами. PostgreSQL применяет RLS с ролью `lectra_rag_reader`. Обе ветки получают один набор доступных версий. Подзапросы выполняются пакетно в BM25 и Qdrant, затем BGE оценивает пары «запрос — фрагмент». [Планировщик](app/agent/query_planner.py) · [Сервис доступа](app/backend/services/retrieval.py) · [Гибридный поиск](app/rag/retrieval.py)

Ссылка `citation_id` ведёт к дочернему фрагменту конкретной версии. При открытии источника API заново проверяет права и статус материала. Qdrant синхронизируется при загрузке, фоновым обработчиком, командой `index` или при поиске по версии, которой ещё нет в индексе. [Импорт](app/rag/ingestion/pipeline.py) · [Обработчик индексации](app/backend/services/material_index.py)

[Запуск через Docker Compose](README.md#запуск-через-docker-compose)
