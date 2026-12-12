from app.models.ai import LlmUsage  # noqa: E402,F401
from app.models.fundamentals import CompanyProfile, FinancialRatio, FinancialStatement, Instrument  # noqa: F401
from app.models.user import (  # noqa: F401  (imported so Alembic sees every table)
    AuditLog,
    Permission,
    RefreshToken,
    Role,
    User,
    UserPreference,
    role_permissions,
    user_roles,
)
