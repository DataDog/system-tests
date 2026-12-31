from typing import Any

from utils import irrelevant, context


# The framework of the weblog, without its version and language: openai-py@2.0.0 -> openai, and
# openai_agents-py@0.24.0 -> openai_agents. An exact match, as the manifests can only name a weblog at one version.
@irrelevant(
    context.weblog_variant.split("@")[0].rsplit("-", 1)[0] != "openai",
    reason="the OpenAI tests need an openai weblog, at any version",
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
