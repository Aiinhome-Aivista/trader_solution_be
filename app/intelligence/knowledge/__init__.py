"""Public interface for the TradientX Financial Knowledge Base."""
from app.intelligence.knowledge.loader import KnowledgeBundle, KnowledgeLoader, get_knowledge_loader
from app.intelligence.knowledge.schema import (
    KnowledgeCategory,
    KnowledgeDocument,
    KnowledgeMetadata,
    RegistryConfig,
    SourceReference,
    VerificationStatus,
)

__all__ = [
    "KnowledgeBundle",
    "KnowledgeCategory",
    "KnowledgeDocument",
    "KnowledgeLoader",
    "KnowledgeMetadata",
    "RegistryConfig",
    "SourceReference",
    "VerificationStatus",
    "get_knowledge_loader",
]
