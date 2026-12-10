"""SQLAlchemy model registry. Importing this module registers every business table for Alembic and application startup."""

from .model_tables.accounts import AdminPermissionModel, AdminRoleModel, AdminRolePermissionModel, RefreshTokenModel, UserAdminRoleModel, UserModel
from .model_tables.assets import MaterialExportModel, SceneAssetModel, ShotAssetModel, VoiceAssetModel
from .model_tables.base import Base, LifecycleMixin, utcnow
from .model_tables.billing import DailyUsageQuotaModel, TokenUsageModel, VideoBillingRecordModel, VideoPricingRuleModel
from .model_tables.chat import ChatMessageModel, ChatSessionModel
from .model_tables.configuration import (
    AiModelModel,
    AiProviderModel,
    H3TestPresetModel,
    ModelPriceVersionModel,
    PromptTemplateModel,
    PromptVersionModel,
    SongEmotionProfileModel,
    StoryboardOptionItemModel,
)
from .model_tables.generation import GenerationJobModel, PromptOptimizationTaskModel, TextExecutionSlotModel, WorkerInstanceModel
from .model_tables.observability import (
    AdminOperationLogModel,
    ApiErrorLogModel,
    ApiRequestLogModel,
    LlmCallLogModel,
    ServerAlertEventModel,
    ServerMaintenanceRunModel,
    ServerMetricSampleModel,
    ServerTrafficMonthModel,
)
from .model_tables.workspace import (
    DigitalHumanModel,
    DigitalHumanStyleModel,
    ProjectAudioAssetModel,
    ProjectCastModel,
    ProjectModel,
    ProjectTaskModel,
    StoryboardLineCastModel,
    StoryboardLineModel,
)

__all__ = [
    "AdminOperationLogModel",
    "AdminPermissionModel",
    "AdminRoleModel",
    "AdminRolePermissionModel",
    "AiModelModel",
    "AiProviderModel",
    "ApiErrorLogModel",
    "ApiRequestLogModel",
    "Base",
    "ChatMessageModel",
    "ChatSessionModel",
    "DailyUsageQuotaModel",
    "DigitalHumanModel",
    "DigitalHumanStyleModel",
    "GenerationJobModel",
    "H3TestPresetModel",
    "LifecycleMixin",
    "LlmCallLogModel",
    "MaterialExportModel",
    "ModelPriceVersionModel",
    "ProjectAudioAssetModel",
    "ProjectCastModel",
    "ProjectModel",
    "ProjectTaskModel",
    "PromptOptimizationTaskModel",
    "PromptTemplateModel",
    "PromptVersionModel",
    "RefreshTokenModel",
    "SceneAssetModel",
    "ServerAlertEventModel",
    "ServerMaintenanceRunModel",
    "ServerMetricSampleModel",
    "ServerTrafficMonthModel",
    "ShotAssetModel",
    "SongEmotionProfileModel",
    "StoryboardLineCastModel",
    "StoryboardLineModel",
    "StoryboardOptionItemModel",
    "TextExecutionSlotModel",
    "TokenUsageModel",
    "UserAdminRoleModel",
    "UserModel",
    "VideoBillingRecordModel",
    "VideoPricingRuleModel",
    "VoiceAssetModel",
    "WorkerInstanceModel",
    "utcnow",
]
