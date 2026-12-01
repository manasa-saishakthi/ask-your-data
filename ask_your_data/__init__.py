"""Ask Your Data: plain-English questions -> safe SQL -> answers."""

from .assistant import Answer, AssistantError, DataAssistant
from .database import FabricSQLDatabase, QueryError, SQLiteDatabase, connect_from_env
from .safety import UnsafeSQLError, validate_sql
from .semantic import SemanticLayer

__all__ = [
    "Answer", "AssistantError", "DataAssistant", "FabricSQLDatabase", "QueryError",
    "SQLiteDatabase", "SemanticLayer", "UnsafeSQLError", "connect_from_env", "validate_sql",
]
__version__ = "0.1.0"
