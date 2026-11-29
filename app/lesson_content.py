def draft_markdown(payload: dict) -> str:
    if plan := payload.get("lesson_plan"):
        stages = plan["stages"]
        minutes = sum(stage["minutes"] for stage in stages)
        blocks = [f"Занятие рассчитано на {minutes} мин.", f"### Учебные цели\n\n{plan['goals']}"]
        blocks.extend(f"### {stage['title']} ({stage['minutes']} мин.)\n\n{stage['body']}" for stage in stages)
        if plan.get("homework"):
            blocks.append(f"### Домашнее задание\n\n{plan['homework']}")
    elif slides := payload.get("slides"):
        blocks = [f"### {slide['title']}\n\n{slide['body']}" for slide in slides]
    else:
        return payload["body"]
    if sources := payload.get("sources"):
        blocks.append("### Материалы\n\n" + "\n".join(
            f"- {source['title']} (`{source['citation_id']}`)" for source in sources
        ))
    return "\n\n".join(blocks)
