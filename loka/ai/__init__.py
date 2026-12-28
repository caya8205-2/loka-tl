"""Stage 2 AI/LLM post-editing and glossary injection."""

from loka.ai.glossary import format_glossary_prompt, match_glossary_for_batch
from loka.ai.glossary_extractor import extract_glossary_offline, extract_glossary_with_llm
from loka.ai.post_editor import AiPostEditor, build_post_edit_prompts
from loka.ai.providers import PROVIDER_PRESETS, LlmClient, LlmConfig

__all__ = [
    "AiPostEditor",
    "LlmClient",
    "LlmConfig",
    "PROVIDER_PRESETS",
    "build_post_edit_prompts",
    "extract_glossary_offline",
    "extract_glossary_with_llm",
    "format_glossary_prompt",
    "match_glossary_for_batch",
]
