# Import order matters — base first, then models with no FK deps,
# then models that reference others. This ensures SQLAlchemy sees all
# tables before relationships are resolved.

from app.models.base import Base, TimestampMixin, make_id, utc_now  # noqa: F401

from app.models.org import (  # noqa: F401
    OrganizationORM,
    UserORM,
    OrganizationSettingsORM,
    NotificationSettingsORM,
    IntegrationORM,
)
from app.models.customer import CustomerORM  # noqa: F401
from app.models.ticket import (  # noqa: F401
    Ticket,
    TicketStatus,
    TicketPriority,
    TicketCategory,
    TicketORM,
    TicketMessageORM,
    TicketEventORM,
    TicketAssignmentORM,
    TicketIdempotencyKeyORM,
    TagORM,
    TicketTagORM,
)
from app.models.knowledge import (  # noqa: F401
    KnowledgeSourceORM,
    KnowledgeDocumentORM,
    KnowledgeDocumentVersionORM,
    KnowledgeChunkORM,
    KnowledgeIngestionJobORM,
)
from app.models.ai import (  # noqa: F401
    AIRunORM,
    AIStepORM,
    AIToolCallORM,
    AISuggestedActionORM,
    AIResponseORM,
    AIToolDefinitionORM,
)
from app.models.api_key import ApiKeyORM  # noqa: F401
from app.models.widget import WidgetKeyORM  # noqa: F401
from app.models.invitation import InvitationORM  # noqa: F401
from app.models.audit import AuditLogORM, NotificationORM, NotificationReadORM  # noqa: F401
from app.models.webhook import WebhookEndpointORM, WebhookDeliveryORM, WebhookDeliveryAttemptORM  # noqa: F401
from app.models.email import EmailIntegrationORM, EmailMessageORM  # noqa: F401
from app.models.usage import ModelPriceORM, UsageRecordORM, UsageEventORM  # noqa: F401
from app.models.password_reset import PasswordResetTokenORM  # noqa: F401
from app.models.email_verification import EmailVerificationTokenORM  # noqa: F401
from app.models.pending_signup import PendingSignupORM  # noqa: F401
from app.models.api_request_log import ApiRequestLogORM  # noqa: F401
from app.models.platform_admin import (  # noqa: F401
    PlatformAdminORM,
    PlatformAdminInvitationORM,
    PlatformApprovalORM,
    PlatformAuditLogORM,
)
from app.models.export import OrganizationExportORM  # noqa: F401
from app.models.billing import StripeEventORM, UsageAlertORM  # noqa: F401
