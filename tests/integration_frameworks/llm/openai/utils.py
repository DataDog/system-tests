from typing import Any

from utils import irrelevant, context


@irrelevant(
    "openai" not in context.weblog_variant or "openai_agents" in context.weblog_variant,
    reason="OpenAI tests need an openai weblog, which openai_agents is not",
)
class BaseOpenaiTest: ...


TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "extract_student_info",
            "description": "Get the student information from the body of the input text",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Name of the person"},
                    "major": {"type": "string", "description": "Major subject."},
                    "school": {
                        "type": "string",
                        "description": "The university name.",
                    },
                },
            },
        },
    }
]
