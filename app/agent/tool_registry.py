from langchain_core.tools import BaseTool
from pydantic import ValidationError

from .intent import Route

TOOL_OPERATIONS = {
    "get_schedule": "read", "get_courses": "read", "get_lesson": "read",
    "search_course": "read", "get_source": "read", "get_assignment": "read",
    "list_drafts": "read", "get_draft": "read", "save_draft": "draft_write", "update_draft": "draft_write",
    "export_presentation": "artifact", "list_submissions": "read", "get_submission": "read",
    "analyze_submission": "analysis", "save_review": "draft_write", "get_review": "read",
    "preview_publication": "preview", "preview_grade": "preview", "list_publications": "read",
    "get_learning_analytics": "read", "prepare_draft": "draft_write",
}
SCHEDULE_TOOLS = ("get_schedule", "get_courses", "get_lesson")
INFORMATION_TOOLS = (*SCHEDULE_TOOLS, "search_course", "get_source", "get_assignment")
PREPARATION_TOOLS = (*INFORMATION_TOOLS, "save_draft", "prepare_draft")
ROUTE_TOOLS = {
    "schedule": SCHEDULE_TOOLS,
    "information": INFORMATION_TOOLS,
    "lesson_preparation": PREPARATION_TOOLS,
    "presentation": PREPARATION_TOOLS,
}


class ToolRegistry:
    def __init__(self, tools: list[BaseTool]):
        self.tools = {tool.name: tool for tool in tools}
        if self.tools.keys() - TOOL_OPERATIONS.keys():
            raise ValueError("Conversation tools must belong to the registry")

    def for_route(self, route: Route):
        return [self.tools[name] for name in ROUTE_TOOLS.get(route, ())]


def valid_arguments(tool: BaseTool, arguments: dict):
    schema = tool.tool_call_schema
    if arguments.keys() - schema.model_fields.keys():
        return False
    try:
        schema.model_validate(arguments)
    except ValidationError:
        return False
    return True
