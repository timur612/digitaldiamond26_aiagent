# Lectra AI

ИИ-ассистент преподавателя с диалогом и поиском по материалам дисциплины.

## Что умеет агент

- Показывает расписание и помогает найти конкретное занятие.
- Ищет по материалам курса и даёт ссылки на найденные фрагменты.
- Готовит планы занятий, задания, объявления и презентации с учётом контекста занятия и доступных источников.
- Проверяет текстовые работы по критериям задания и готовит отзыв с предварительной оценкой.

## Ограничения

- Поиск ограничен доступными преподавателю дисциплинами и группами. Для поиска по пройденным темам нужны даты занятий или материалов.
- Публикация материалов и выставление оценок требуют подтверждения преподавателя. Студенческий код не выполняется.
- Генерация и свободный диалог требуют доступа к шлюзу GigaChat. Для удалённого шлюза нужен `API_KEY`.
- Веб-загрузка поддерживает PDF с текстовым слоем, PPTX, DOCX, TXT в UTF-8 и XLSX для календарных планов. OCR сканов требует дополнительных зависимостей вне стандартной Docker-сборки.

## Технологии

Next.js, React и TypeScript для интерфейса. Python, FastAPI, LangGraph и GigaChat для API и агента. PostgreSQL хранит данные и состояние диалогов. RAG объединяет Giga Embeddings и Qdrant с BM25 в PostgreSQL, затем переранжирует результаты через BGE. Метрики и трассировки доступны в Grafana через Prometheus и Tempo.

[Схемы системы, агента и RAG](ARCHITECTURE.md)

## Запуск через Docker Compose

Нужны Docker Compose 2.30+ и видеокарта NVIDIA с драйвером, поддерживающим CUDA 12.8. На Windows включите WSL 2 в Docker Desktop. На Linux настройте NVIDIA Container Toolkit. [Docker Desktop на Windows](https://docs.docker.com/desktop/features/gpu/) · [NVIDIA Container Toolkit на Linux](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html)

1. Создайте `.env` в корне проекта и задайте `API_KEY` для GigaChat. По умолчанию Compose использует `https://contest.ctai.dev/v1`. При необходимости задайте другой адрес через `LLM_BASE_URL`.
2. Соберите и запустите контейнеры. При первом запуске API скачает Giga Embeddings и BGE с Hugging Face и загрузит их на GPU. Фронтенд дождётся готовности API.

   ```sh
   docker compose up -d --build --wait
   docker compose ps
   ```

3. Создайте учётную запись преподавателя и загрузите демонстрационные данные. Первая команда запросит пароль длиной от 12 символов.

   ```sh
   docker compose exec api python -m app.manage create-teacher teacher
   docker compose exec api python -m app.manage load-demo teacher
   ```

4. Войдите под `teacher`. При занятых портах задайте `LECTRA_FRONTEND_PORT`, `LECTRA_API_PORT` или `LECTRA_GRAFANA_PORT` в `.env`. [Интерфейс](http://127.0.0.1:3000) · [Swagger](http://127.0.0.1:8000/docs) · [Grafana](http://127.0.0.1:3001/d/lectra-observability/lectra-ai)

Дата демостенда по умолчанию — 30 ноября 2026 года, 08:00 по Якутску. Чтобы изменить её, задайте `LECTRA_NOW` в ISO 8601 со смещением или оставьте `LECTRA_NOW=` для системного времени. Затем выполните `docker compose up -d --wait` и повторите `load-demo`.

Для файлового импорта положите материалы в `data/raw/<ID курса>/` и выполните команды ниже. Базы, оригиналы, экспорт и кеш моделей сохраняются в именованных томах после `docker compose down`.

```sh
docker compose exec api python -m app.rag.cli ingest
docker compose exec api python -m app.rag.cli index
```

Доступ к импортированной дисциплине можно выдать командой `docker compose exec api python -m app.manage grant-course teacher database is21`, подставив свои ID курса и группы.

Ход загрузки моделей виден в `docker compose logs -f api`.
