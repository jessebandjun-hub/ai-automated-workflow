"""只读工具清单（一期）。写入、沙箱与交付类工具属于 P4–P6。"""

from services.tool_gateway.registry import ToolSpec
from services.tool_gateway.tools import git_tools, project_tools, search_tools

TOOL_SPECS: tuple[ToolSpec, ...] = (
    project_tools.PROJECT_LIST,
    project_tools.PROJECT_INFO,
    git_tools.GIT_LOG,
    git_tools.GIT_DIFF,
    search_tools.CODE_SEARCH,
    search_tools.DOCUMENT_SEARCH,
    search_tools.SYMBOL_SEARCH,
)

__all__ = ["TOOL_SPECS"]
