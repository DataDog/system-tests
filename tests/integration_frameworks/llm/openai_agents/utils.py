from utils import irrelevant, context


@irrelevant("openai_agents" not in context.weblog_variant, reason="openai-agents tests need the openai_agents weblog")
class BaseOpenaiAgentsTest: ...
