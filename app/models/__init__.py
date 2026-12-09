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
