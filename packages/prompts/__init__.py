"""Agent Prompt 资产与加载器（docs/02 第 3 节）。"""

from packages.prompts.loader import (
    COMMON_PROMPT_FILE,
    PROMPTS_DIR,
    PromptDocument,
    build_system_prompt,
    load_common_clauses,
    load_prompt,
)

__all__ = [
    "COMMON_PROMPT_FILE",
    "PROMPTS_DIR",
    "PromptDocument",
    "build_system_prompt",
    "load_common_clauses",
    "load_prompt",
]
