Workflow

Что делает

information

Расписание, дисциплины, поиск, открытие источника

lesson_preparation

План, учебные цели, упражнения, домашнее задание

presentation

Структура слайдов и экспорт

submission_review

Получение задания, анализ работы, проект оценки

draft_management

Создание, открытие, изменение черновика

publication

Подготовка предпросмотра и подтверждение

analytics

Агрегированные ошибки и адаптация занятий
class AgentState(MessagesState):
    conversation_id: str
    current_intent: str | None

    active_course_id: str | None
    active_group_id: str | None
    active_lesson_id: str | None
    active_assignment_id: str | None

    active_draft_id: str | None
    active_draft_version: int | None
    active_submission_id: str | None

    pending_task: dict | None
    evidence_ids: list[str]

    tool_rounds: int
    repair_attempts: int

    response: dict | None
Полный Tool Registry
Инструмент	Назначение	Тип операции
get_schedule	Получение расписания	Read
get_courses	Доступные дисциплины и группы	Read
get_lesson	Конкретное занятие	Read
search_course	Гибридный поиск материалов	Read
get_source	Точный фрагмент источника	Read
get_assignment	Задание, требования, критерии и срок	Read
list_drafts	Поиск черновиков	Read
get_draft	Получение черновика	Read
save_draft	Создание черновика	Draft write
update_draft	Создание новой версии	Draft write
export_presentation	Генерация PPTX	Artifact
list_submissions	Получение списка работ	Read
get_submission	Получение конкретной работы	Read
analyze_submission	Статический анализ файла	Analysis
save_review	Сохранение проекта отзыва	Draft write
get_review	Открытие отзыва	Read
preview_publication	Подготовка предпросмотра	Preview
preview_grade	Предпросмотр оценки	Preview
list_publications	Журнал публикаций	Read
get_learning_analytics	Статистика ошибок	Read

Интерфейс проверки
Преподаватель должен иметь возможность редактировать баллы по каждому критерию, менять комментарии, просматривать конкретные фрагменты работы и только потом утверждать результат.

Основные меры защиты:
Угроза	Защита
Prompt injection	Недоверенные документы + ограниченные полномочия
Утечка чужих материалов	Scope filtering до поиска + RLS
IDOR	Проверка владельца и прав на каждую сущность
Подмена роли	Identity только из серверной сессии
Повтор публикации	Идемпотентность и уникальные ограничения БД
Исполнение вредоносного файла	Статический анализ, изолированный парсинг
Переполнение контекста	Ограничение размеров входных данных
Бесконечный агентный цикл	Tool budget, timeout, loop guard
Утечка API-ключей	Серверное хранение, отсутствие ключей в prompt
Произвольная отправка данных	Отсутствие универсального HTTP-инструмента
Подмена оценки	Версии rubric, проверка баллов, HITL

Конструктор занятий: план занятия, домашнее задание, презентация и объявления
На мой взгляд, именно этот интерфейс будет выделять проект среди обычных чат-ботов.
В отличие от чатового интерфейса здесь результат работы агента представлен как полноценный редактируемый объект. Можно переставлять этапы, изменять длительность, редактировать задания и создавать слайды без повторной отправки всего плана в LLM. Это также экономит токены.