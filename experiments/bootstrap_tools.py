"""Подбор и оценка few-shot для реальных tool_calls на локальном шлюзе."""
import argparse
import random
from pathlib import Path
from urllib.parse import urlsplit

from app.agent.gateway import LLM, ModelError
from app.agent.intent import BASELINE, DESCRIPTIONS, Example, Examples, choose_action

TRAIN = (
    ("Какая аудитория у второй пары завтра?", "schedule"),
    ("Какие у меня занятия на следующей неделе?", "schedule"),
    ("Открой опубликованную лекцию про транзакции", "retrieval"),
    ("Есть ли готовые упражнения на LEFT JOIN?", "retrieval"),
    ("Оцени работу Иванова по критериям", "review"),
    ("Дай обратную связь по уже сданному решению студента", "review"),
    ("Придумай новую практику по индексам", "draft"),
    ("Напиши черновик лекции про нормальные формы", "draft"),
    ("Нужна помощь с этой задачей", "clarify"),
    ("Сколько студентов в университете?", "clarify"),
    ("Проверь работу группы, а потом составь новую контрольную", "clarify"),
    ("Посмотри расписание и найди прошлогоднее задание", "clarify"),
)
VALIDATION = (
    ("Когда закончится занятие у ЭК-11 в четверг?", "schedule"),
    ("Подбери из моих материалов примеры SQL-подзапросов", "retrieval"),
    ("Поставь предварительный балл за приложенный ответ", "review"),
    ("Составь домашнюю работу по коррелированным подзапросам", "draft"),
    ("Найди лекцию и составь новое задание по ней", "clarify"),
)
HOLDOUT = (
    ("Где будет следующая лабораторная у ПИ-22?", "schedule"),
    ("Покажи прошлогоднее опубликованное задание про JOIN", "retrieval"),
    ("Прокомментируй сданный отчёт и оцени его по рубрике", "review"),
    ("Сделай новый конспект по уровням изоляции", "draft"),
    ("Что делать с базами данных?", "clarify"),
)
TEACHER_DEMOS = BASELINE + (
    Example(text="Узнай аудиторию занятия и проверь сданную работу", action="clarify"),
)


def evaluate(model, demos, dataset):
    predictions = [choose_action(model, text, demos) for text, _ in dataset]
    correct = sum(guess == expected for guess, (_, expected) in zip(predictions, dataset))
    missing = predictions.count(None)
    return correct, missing


def bootstrap(model, seed: int, candidates: int):
    accepted = {action: [] for action in DESCRIPTIONS}
    for text, action in TRAIN:
        prediction = choose_action(model, text, TEACHER_DEMOS)
        if prediction == action:
            accepted[action].append(Example(text=text, action=prediction))
    print(f"Bootstrap: {sum(map(len, accepted.values()))}/{len(TRAIN)} верных вызовов", flush=True)

    rng = random.Random(seed)
    zero_shot_score = evaluate(model, (), VALIDATION)
    print(f"Без примеров, validation: {zero_shot_score[0]}/{len(VALIDATION)}, без вызова: {zero_shot_score[1]}", flush=True)
    baseline_score = evaluate(model, BASELINE, VALIDATION)
    print(f"Базовый промпт, validation: {baseline_score[0]}/{len(VALIDATION)}, без вызова: {baseline_score[1]}", flush=True)
    best = BASELINE
    best_score = baseline_score
    seen = {tuple(example.text for example in BASELINE)}
    for _ in range(candidates):
        demos = tuple(rng.choice(accepted[item.action]) if accepted[item.action] else item for item in BASELINE)
        key = tuple(example.text for example in demos)
        if key in seen:
            continue
        seen.add(key)
        score = evaluate(model, demos, VALIDATION)
        print(f"Кандидат {len(seen) - 1}, validation: {score[0]}/{len(VALIDATION)}, без вызова: {score[1]}", flush=True)
        if (score[0], -score[1]) > (best_score[0], -best_score[1]):
            best, best_score = demos, score

    baseline_holdout = evaluate(model, BASELINE, HOLDOUT)
    best_holdout = baseline_holdout if best is BASELINE else evaluate(model, best, HOLDOUT)
    print(f"Holdout, базовый: {baseline_holdout[0]}/{len(HOLDOUT)}, выбранный: {best_holdout[0]}/{len(HOLDOUT)}")
    return best


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8080/v1")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--candidates", type=int, choices=range(1, 9), default=3)
    args = parser.parse_args()
    url = urlsplit(args.base_url)
    if url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("--base-url должен быть локальным HTTP-адресом")
    try:
        demos = bootstrap(LLM(base_url=args.base_url), args.seed, args.candidates)
    except ModelError as exc:
        raise SystemExit(str(exc)) from exc
    args.output.write_bytes(Examples.dump_json(list(demos), indent=2))
    print(f"Примеры сохранены в {args.output}")


if __name__ == "__main__":
    main()
