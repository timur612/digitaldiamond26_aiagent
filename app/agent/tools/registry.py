from langchain_core.tools import BaseTool
from pydantic import ValidationError

from ..intent import Route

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
        expected = {name for names in ROUTE_TOOLS.values() for name in names}
        if self.tools.keys() != expected:
            raise ValueError("Conversation tool handlers must match the workflow allowlists")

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
