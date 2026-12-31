from __future__ import annotations

from datetime import date, datetime, time, timezone
from enum import Enum
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask_login import UserMixin
from sqlalchemy import UniqueConstraint, false, true
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from sqlalchemy.dialects.mysql import LONGTEXT, MEDIUMBLOB
from werkzeug.security import check_password_hash, generate_password_hash
from decimal import Decimal

from .extensions import db


def document_position_article_number(position) -> str:
    data = position.source_data if isinstance(position.source_data, dict) else {}
    if "article_number" in data:
        return str(data["article_number"] or "")
    for field, attribute in (("inventory_item", "item_number"), ("local_catalog_item", "item_number"), ("task_template", "code")):
        item = getattr(position, field, None)
        if item is not None:
            return str(getattr(item, attribute, "") or "")
    return ""


class DmsProfile(db.Model):
    __tablename__ = "dms_profile"

    document_type: Mapped[str] = mapped_column(db.String(80), primary_key=True)
    category_id: Mapped[str] = mapped_column(db.String(80), default="", nullable=False)
    key_property_id: Mapped[str] = mapped_column(db.String(80), default="", nullable=False)
    mappings: Mapped[dict] = mapped_column(db.JSON, default=dict, nullable=False)
    schema: Mapped[dict | None] = mapped_column(db.JSON)


class DmsDocument(db.Model):
    __tablename__ = "dms_document"
    __table_args__ = (
        db.Index("ix_dms_document_invoice_version", "entity_type", "entity_id", "invoice_version", unique=True),
    )

    id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    document_type: Mapped[str] = mapped_column(db.String(80), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(db.String(40), nullable=False, index=True)
    entity_id: Mapped[int] = mapped_column(nullable=False, index=True)
    invoice_version: Mapped[int | None] = mapped_column()
    filename: Mapped[str] = mapped_column(db.String(255), nullable=False)
    storage_name: Mapped[str] = mapped_column(db.String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(db.String(64), nullable=False)
    context: Mapped[dict] = mapped_column(db.JSON, nullable=False)
    profile_snapshot: Mapped[dict | None] = mapped_column(db.JSON)
    invoice_dispatch: Mapped[dict | None] = mapped_column(db.JSON(none_as_null=True))
    hostname: Mapped[str] = mapped_column(db.String(255), default="", nullable=False)
    repository_id: Mapped[str] = mapped_column(db.String(80), default="", nullable=False)
    status: Mapped[str] = mapped_column(db.String(30), nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(default=0, nullable=False)
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False, index=True,
    )
    locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    lock_token: Mapped[str | None] = mapped_column(db.String(36))
    upload_started: Mapped[bool] = mapped_column(default=False, nullable=False)
    dms_document_id: Mapped[str | None] = mapped_column(db.String(80))
    error: Mapped[str | None] = mapped_column(db.Text)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), nullable=False,
    )
    archived_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))


class SettingValueType(str, Enum):
    STRING = "string"
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    JSON = "json"
    SECRET = "secret"


class CommissionLocalStatus(str, Enum):
    RECORDED = "recorded"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    WAITING_FOR_ACCEPTANCE = "waiting_for_acceptance"
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    COMPLETION_REVIEW = "completion_review"
    TENANT_CHARGE_REVIEW = "tenant_charge_review"
    DONE = "done"
    AWAITING_INVOICE = "awaiting_invoice"
    CANCELED = "canceled"
    DELETED = "deleted"


class CommissionSource(str, Enum):
    WOWIPORT = "wowiport"
    WEB = "web"
    IOS = "ios"


class CommissionAssignmentType(str, Enum):
    INTERNAL = "internal"
    EXTERNAL = "external"


class CommissionSyncState(str, Enum):
    PENDING = "pending"
    SYNCED = "synced"
    FAILED = "failed"


class TicketMirrorState(str, Enum):
    NEW = "new"
    IGNORED = "ignored"
    CONVERTED = "converted"


class TicketAiState(str, Enum):
    NOT_REQUESTED = "not_requested"
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    STALE = "stale"
    FAILED = "failed"


class TicketAiAssignmentMode(str, Enum):
    SUGGEST = "suggest"
    FORCE = "force"


class ErpOperationType(str, Enum):
    CREATE_COMMISSION = "create_commission"
    ACCEPT_COMMISSION = "accept_commission"
    REFUSE_COMMISSION = "refuse_commission"
    CANCEL_COMMISSION = "cancel_commission"
    CANCEL_COMMISSION_FROM_OFFICE = "cancel_commission_from_office"
    COMPLETE_COMMISSION = "complete_commission"
    AWAIT_INVOICE = "await_invoice"
    UPLOAD_COMMISSION_PHOTO = "upload_commission_photo"
    UPLOAD_COMMISSION_ATTACHMENT = "upload_commission_attachment"


class ErpOutboxState(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    FAILED = "failed"
    SUCCEEDED = "succeeded"


class PushEventType(str, Enum):
    NEW_COMMISSION = "new_commission"
    CHANGED_COMMISSION = "changed_commission"
    APPOINTMENT_ACCEPTED = "appointment_accepted"
    APPOINTMENT_REJECTED = "appointment_rejected"
    NEW_PROCESS_INFO = "new_process_info"
    NEW_SAFETY_INSPECTION = (
        "new_safety_inspection"
    )
    CHANGED_SAFETY_INSPECTION = (
        "changed_safety_inspection"
    )
    URGENT_SAFETY_DEFECT = (
        "urgent_safety_defect"
    )
    PING = "ping"
    COMMISSION_PRIORITY_RAISED = "commission_priority_raised"


class PushDeliveryState(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    FAILED = "failed"
    SUCCEEDED = "succeeded"
    DISCARDED = "discarded"


class InventoryMovementType(str, Enum):
    WITHDRAWAL = "withdrawal"
    ORDERED = "ordered"
    STORED = "stored"
    CORRECTION = "correction"
    CANCELLATION = "cancellation"
    TRANSFER = "transfer"


class AppointmentRequestStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class InventoryLocationType(str, Enum):
    WAREHOUSE = "warehouse"
    VEHICLE = "vehicle"
    OTHER = "other"

    @property
    def label(self) -> str:
        if self == InventoryLocationType.WAREHOUSE:
            return "Lager"

        if self == InventoryLocationType.VEHICLE:
            return "Fahrzeug"

        return "Sonstiger Lagerort"


class TimeReviewStatus(str, Enum):
    OK = "ok"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class ReviewLevel(str, Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class MaterialUsageStatus(str, Enum):
    INSTALLED = "installed"
    NOT_INSTALLED = "not_installed"
    RETURNED = "returned"
    DEFECTIVE = "defective"
    IN_VEHICLE = "in_vehicle"


class MaterialSource(str, Enum):
    WAREHOUSE = "warehouse"
    VEHICLE = "vehicle"
    DIRECT_PURCHASE = "direct_purchase"
    ON_SITE = "on_site"


class InvoiceBillingRuleType(str, Enum):
    TIME_TYPE = "time_type"
    TASK_TEMPLATE = "task_template"


class InvoiceStatus(str, Enum):
    DRAFT = "draft"
    FINALIZED = "finalized"
    CANCELED = "canceled"


class InvoiceArchiveStatus(str, Enum):
    NOT_ARCHIVED = "not_archived"
    FAILED = "failed"
    ARCHIVED = "archived"


class InvoiceDocumentType(str, Enum):
    INVOICE = "invoice"
    CANCELLATION = "cancellation"


class InvoiceRecipientType(str, Enum):
    PRIVATE = "private"
    BUSINESS = "business"


class InvoicePositionSource(str, Enum):
    TIME = "time"
    MATERIAL = "material"
    CATALOG = "catalog"
    LOCAL_CATALOG = "local_catalog"
    FREE = "free"
    CANCELLATION = "cancellation"


class InvoiceKind(str, Enum):
    INVOICE = "invoice"
    CANCELLATION = "cancellation"
    EXTERNAL_CHARGE = "external_charge"


class OfferStatus(str, Enum):
    DRAFT = "draft"
    AWAITING_RESPONSE = "awaiting_response"
    IN_PROGRESS = "in_progress"
    READY_FOR_INVOICE = "ready_for_invoice"
    REVIEW_REQUIRED = "review_required"
    INVOICED = "invoiced"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELED = "canceled"


class OfferPositionSource(str, Enum):
    CATALOG = "catalog"
    MATERIAL = "material"
    LOCAL_CATALOG = "local_catalog"
    FREE = "free"


class OfferArchiveStatus(str, Enum):
    NOT_ARCHIVED = "not_archived"
    FAILED = "failed"
    ARCHIVED = "archived"


user_craft_activity = db.Table(
    "user_craft_activity",
    db.Column("user_id", db.ForeignKey("user_account.id"), primary_key=True),
    db.Column("craft_activity_id", db.ForeignKey("craft_activity.id"), primary_key=True),
)

external_craftsman_craft_activity = db.Table(
    "external_craftsman_craft_activity",
    db.Column(
        "external_craftsman_id",
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    ),
    db.Column(
        "craft_activity_id",
        db.ForeignKey(
            "craft_activity.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    ),
)

user_commission_visibility = db.Table(
    "user_commission_visibility",
    db.Column(
        "viewer_user_id",
        db.ForeignKey(
            "user_account.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    ),
    db.Column(
        "visible_user_id",
        db.ForeignKey(
            "user_account.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    ),
    db.CheckConstraint(
        "viewer_user_id <> visible_user_id",
        name=(
            "ck_user_commission_visibility_"
            "distinct_users"
        ),
    ),
)


class SafetyInspectionTemplateVersionStatus(
    str,
    Enum,
):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class SafetyInspectionScheduleFrequency(
    str,
    Enum,
):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"


class SafetyInspectionGenerationMode(
    str,
    Enum,
):
    LEAD_DAYS = "lead_days"
    PREVIOUS_MONTH_DAY = "previous_month_day"


class SafetyInspectionObjectLevel(
    str,
    Enum,
):
    ECONOMIC_UNIT = "economic_unit"
    BUILDING = "building"
    USE_UNIT = "use_unit"


class SafetyInspectionJobStatus(
    str,
    Enum,
):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    COMPLETED_WITH_DEFECTS = (
        "completed_with_defects"
    )
    MISSED = "missed"
    CANCELED = "canceled"


class SafetyInspectionResultState(
    str,
    Enum,
):
    NOT_CHECKED = "not_checked"
    NO_DEFECT = "no_defect"
    NOT_PRESENT = "not_present"
    DEFECT_INFO = "defect_info"
    DEFECT_URGENT = "defect_urgent"


class SafetyInspectionDefectStatus(
    str,
    Enum,
):
    OPEN = "open"
    COMMISSION_CREATED = "commission_created"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    REVIEW_REQUIRED = "review_required"
    DISMISSED = "dismissed"


class SafetyInspectionArchiveStatus(
    str,
    Enum,
):
    NOT_ARCHIVED = "not_archived"
    FAILED = "failed"
    ARCHIVED = "archived"


class SafetyInspectionPhotoSource(
    str,
    Enum,
):
    CAMERA = "camera"
    GALLERY = "gallery"
    WEB = "web"


class SafetyInspectionAssignmentSource(str, Enum):
    JURISDICTION = "jurisdiction"
    FALLBACK = "fallback"
    DIRECT = "direct"
    UNASSIGNED = "unassigned"
    MANUAL = "manual"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AppSetting(db.Model):
    __tablename__ = "app_setting"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(db.String(160), unique=True, nullable=False, index=True)
    value_text: Mapped[str | None] = mapped_column(
        db.Text().with_variant(LONGTEXT(), "mysql", "mariadb")
    )
    value_type: Mapped[str] = mapped_column(db.String(30), nullable=False)
    label: Mapped[str] = mapped_column(db.String(200), nullable=False)
    group: Mapped[str] = mapped_column(db.String(80), nullable=False, index=True)
    is_secret: Mapped[bool] = mapped_column(db.Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, onupdate=utc_now,
                                                 nullable=False)


class CraftActivity(db.Model):
    __tablename__ = "craft_activity"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int | None] = mapped_column(db.Integer, unique=True, index=True)
    code: Mapped[str | None] = mapped_column(db.String(100), index=True)
    name: Mapped[str] = mapped_column(db.String(255), nullable=False, index=True)
    active: Mapped[bool] = mapped_column(db.Boolean, default=True, nullable=False)
    app_enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    default_assignment_type: Mapped[str] = mapped_column(
        db.String(20),
        default=CommissionAssignmentType.INTERNAL.value,
        server_default=CommissionAssignmentType.INTERNAL.value,
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    preferred_external_craftsman_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    preferred_external_craftsman: Mapped[
        "ExternalCraftsman | None"
    ] = relationship(
        "ExternalCraftsman",
        foreign_keys=[
            preferred_external_craftsman_id
        ],
    )
    users: Mapped[list["User"]] = relationship(
        "User",
        secondary=user_craft_activity,
        back_populates="craft_activities",
    )

    external_craftsmen: Mapped[
        list["ExternalCraftsman"]
    ] = relationship(
        "ExternalCraftsman",
        secondary=external_craftsman_craft_activity,
        back_populates="craft_activities",
    )

    service_positions: Mapped[list["TimeTaskTemplate"]] = relationship(back_populates="craft_activity")
    department_mapping: Mapped[
        "CraftActivityDepartmentMapping | None"
    ] = relationship(
        back_populates="craft_activity",
        cascade="all, delete-orphan",
        uselist=False,
    )


class ExternalCraftsman(db.Model):
    __tablename__ = "external_craftsman"

    id: Mapped[int] = mapped_column(primary_key=True)
    craftsman_erp_id: Mapped[int] = mapped_column(
        db.Integer,
        unique=True,
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
    )
    email: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    username: Mapped[str | None] = mapped_column(
        db.String(120),
        unique=True,
    )
    password_hash: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    portal_light_enabled: Mapped[bool | None] = mapped_column(db.Boolean)
    reminder_first_days: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    reminder_second_days: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    cancel_unanswered_days: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    assignment_enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
        index=True,
    )
    portal_enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
        index=True,
    )
    wowi_active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    failed_login_count: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    locked_until: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    invited_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    craft_activities: Mapped[
        list["CraftActivity"]
    ] = relationship(
        "CraftActivity",
        secondary=external_craftsman_craft_activity,
        back_populates="external_craftsmen",
    )
    access_tokens: Mapped[
        list["ExternalCraftsmanAccessToken"]
    ] = relationship(
        back_populates="external_craftsman",
        cascade="all, delete-orphan",
    )
    assignment_mails: Mapped[
        list["ExternalCommissionAssignmentMail"]
    ] = relationship(
        back_populates="external_craftsman",
        cascade="all, delete-orphan",
    )
    completion_submissions: Mapped[
        list["Commission"]
    ] = relationship(
        foreign_keys=(
            "Commission."
            "completion_submitted_by_external_craftsman_id"
        ),
        back_populates=(
            "completion_submitted_by_external_craftsman"
        ),
    )

    def set_password(
        self,
        password: str | None,
    ) -> None:
        self.password_hash = (
            generate_password_hash(password)
            if password
            else None
        )

    def check_password(
        self,
        password: str,
    ) -> bool:
        if not self.password_hash:
            return False

        return check_password_hash(
            self.password_hash,
            password,
        )


class User(UserMixin, db.Model):
    __tablename__ = "user_account"

    id: Mapped[int] = mapped_column(primary_key=True)
    internal_commission_approver_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id", ondelete="RESTRICT"), index=True)
    external_commission_approver_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id", ondelete="RESTRICT"), index=True)
    email: Mapped[str] = mapped_column(db.String(255), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(db.String(255), nullable=False)
    first_name: Mapped[str | None] = mapped_column(db.String(255))
    last_name: Mapped[str | None] = mapped_column(db.String(255))
    phone: Mapped[str | None] = mapped_column(db.String(80))
    password_hash: Mapped[str | None] = mapped_column(db.String(255))
    entra_oid: Mapped[str | None] = mapped_column(db.String(80), unique=True)
    paperwork_user_id: Mapped[str | None] = mapped_column(db.String(40), unique=True)
    paperwork_d3id: Mapped[str | None] = mapped_column(db.String(10))
    paperwork_entra_oid: Mapped[str | None] = mapped_column(db.String(80))
    craftsman_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    person_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    creditor_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    creditor_number: Mapped[str | None] = mapped_column(db.String(120))
    craftsman_portal_id: Mapped[str | None] = mapped_column(db.String(120))
    wowiport_managed: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    exclude_from_wowiport_sync: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    is_admin: Mapped[bool] = mapped_column(db.Boolean, default=False, nullable=False)
    is_foreman: Mapped[bool] = mapped_column(db.Boolean, default=False, nullable=False)
    can_manage_invoices: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    can_manage_offers: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    can_manage_safety_inspections: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    can_review_safety_inspections: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    push_safety_inspection_enabled: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    is_active_flag: Mapped[bool] = mapped_column(db.Boolean, default=True, nullable=False)
    push_new_commission_enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    push_changed_commission_enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    web_list_preferences: Mapped[dict | None] = mapped_column(db.JSON, nullable=True)
    dashboard_preferences: Mapped[dict | None] = mapped_column(db.JSON, nullable=True)

    push_event_preferences: Mapped[
        dict[str, bool] | None
    ] = mapped_column(
        db.JSON,
        default=dict,
        nullable=True,
    )
    appointment_calendar_email_enabled: Mapped[bool] = mapped_column(
        db.Boolean, default=True, server_default=true(), nullable=False,
    )
    appointment_calendar_copy_user_ids: Mapped[list[int] | None] = mapped_column(db.JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))

    commissions: Mapped[list["Commission"]] = relationship(
        back_populates="user",
        foreign_keys="Commission.user_id",
    )
    inventory_movements: Mapped[list["InventoryMovement"]] = relationship(back_populates="user",
                                                                          foreign_keys="InventoryMovement.user_id")
    time_entries: Mapped[list["TimeEntry"]] = relationship(back_populates="user", foreign_keys="TimeEntry.user_id")
    work_time_profile_assignments: Mapped[
        list["UserWorkTimeProfileAssignment"]
    ] = relationship(
        foreign_keys=(
            "UserWorkTimeProfileAssignment.user_id"
        ),
        back_populates="user",
        cascade="all, delete-orphan",
    )
    work_time_target_overrides: Mapped[
        list["WorkTimeTargetOverride"]
    ] = relationship(
        foreign_keys="WorkTimeTargetOverride.user_id",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    craft_activities: Mapped[list["CraftActivity"]] = relationship(
        "CraftActivity",
        secondary=user_craft_activity,
        back_populates="users",
    )
    visible_commission_users: Mapped[
        list["User"]
    ] = relationship(
        "User",
        secondary=user_commission_visibility,
        primaryjoin=lambda: (
            User.id
            == user_commission_visibility
            .c.viewer_user_id
        ),
        secondaryjoin=lambda: (
            User.id
            == user_commission_visibility
            .c.visible_user_id
        ),
        back_populates=(
            "commission_visible_to_users"
        ),
    )
    commission_visible_to_users: Mapped[
        list["User"]
    ] = relationship(
        "User",
        secondary=user_commission_visibility,
        primaryjoin=lambda: (
            User.id
            == user_commission_visibility
            .c.visible_user_id
        ),
        secondaryjoin=lambda: (
            User.id
            == user_commission_visibility
            .c.viewer_user_id
        ),
        back_populates="visible_commission_users",
    )
    push_devices: Mapped[list["PushDevice"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    push_deliveries: Mapped[list["PushDelivery"]] = relationship(
        back_populates="user",
        foreign_keys="PushDelivery.user_id",
    )
    jurisdiction_person_mappings: Mapped[
        list["UserJurisdictionPersonMapping"]
    ] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )

    @property
    def requires_commission_approval(self) -> bool:
        return bool(self.internal_commission_approver_user_id or self.external_commission_approver_user_id)

    @property
    def can_review_work(self) -> bool:
        return bool((self.is_admin or self.is_foreman) and not self.requires_commission_approval)

    @property
    def is_active(self) -> bool:
        from .blacklist import is_blacklisted

        return self.is_active_flag and not is_blacklisted("user", self.id)

    def set_password(self, password: str | None) -> None:
        self.password_hash = generate_password_hash(password) if password else None

    def check_password(self, password: str) -> bool:
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)


class ExternalCraftsmanAccessToken(db.Model):
    __tablename__ = "external_craftsman_access_token"
    __table_args__ = (
        db.Index(
            "ix_external_access_token_craftsman",
            "external_craftsman_id",
        ),
        db.Index(
            "ix_external_access_token_expires",
            "expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    external_craftsman_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "user_account.id",
            ondelete="SET NULL",
        )
    )
    purpose: Mapped[str] = mapped_column(
        db.String(40),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(
        db.String(64),
        unique=True,
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        nullable=False,
    )
    used_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    external_craftsman: Mapped[
        ExternalCraftsman
    ] = relationship(
        back_populates="access_tokens"
    )
    created_by: Mapped[User | None] = relationship(
        foreign_keys=[created_by_user_id]
    )


class WorkTimeProfile(db.Model):
    __tablename__ = "work_time_profile"
    __table_args__ = (
        db.CheckConstraint(
            "monday_minutes BETWEEN 0 AND 1440 "
            "AND tuesday_minutes BETWEEN 0 AND 1440 "
            "AND wednesday_minutes BETWEEN 0 AND 1440 "
            "AND thursday_minutes BETWEEN 0 AND 1440 "
            "AND friday_minutes BETWEEN 0 AND 1440 "
            "AND saturday_minutes BETWEEN 0 AND 1440 "
            "AND sunday_minutes BETWEEN 0 AND 1440",
            name="ck_work_time_profile_daily_minutes",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(
        db.String(255),
        unique=True,
        nullable=False,
    )
    monday_minutes: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    tuesday_minutes: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    wednesday_minutes: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    thursday_minutes: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    friday_minutes: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    saturday_minutes: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    sunday_minutes: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    assignments: Mapped[
        list["UserWorkTimeProfileAssignment"]
    ] = relationship(back_populates="profile")

    def minutes_for_weekday(
        self,
        weekday: int,
    ) -> int:
        return (
            self.monday_minutes,
            self.tuesday_minutes,
            self.wednesday_minutes,
            self.thursday_minutes,
            self.friday_minutes,
            self.saturday_minutes,
            self.sunday_minutes,
        )[weekday]

    @property
    def weekly_minutes(self) -> int:
        return sum(
            self.minutes_for_weekday(weekday)
            for weekday in range(7)
        )


class UserWorkTimeProfileAssignment(db.Model):
    __tablename__ = (
        "user_work_time_profile_assignment"
    )
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "effective_from",
            name=(
                "uq_user_work_time_profile_"
                "assignment_date"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    profile_id: Mapped[int] = mapped_column(
        db.ForeignKey("work_time_profile.id"),
        nullable=False,
        index=True,
    )
    effective_from: Mapped[date] = mapped_column(
        db.Date,
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    user: Mapped[User] = relationship(
        foreign_keys=[user_id],
        back_populates="work_time_profile_assignments",
    )
    profile: Mapped[WorkTimeProfile] = relationship(
        back_populates="assignments"
    )
    created_by: Mapped[User | None] = relationship(
        foreign_keys=[created_by_user_id]
    )


class WorkTimeTargetOverride(db.Model):
    __tablename__ = "work_time_target_override"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "work_date",
            name="uq_work_time_target_override_user_date",
        ),
        db.CheckConstraint(
            "target_minutes BETWEEN 0 AND 1440",
            name="ck_work_time_target_override_minutes",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    work_date: Mapped[date] = mapped_column(
        db.Date,
        nullable=False,
        index=True,
    )
    target_minutes: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
    )
    created_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    user: Mapped[User] = relationship(
        foreign_keys=[user_id],
        back_populates="work_time_target_overrides",
    )
    created_by: Mapped[User | None] = relationship(
        foreign_keys=[created_by_user_id]
    )


class UserJurisdictionPersonMapping(db.Model):
    __tablename__ = (
        "user_jurisdiction_person_mapping"
    )
    __table_args__ = (
        UniqueConstraint(
            "jurisdiction_person_erp_id",
            name=(
                "uq_user_jurisdiction_person_"
                "mapping_person"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    jurisdiction_person_erp_id: Mapped[
        int
    ] = mapped_column(
        db.Integer,
        nullable=False,
    )
    person_name_snapshot: Mapped[
        str | None
    ] = mapped_column(
        db.String(255)
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    user: Mapped[User] = relationship(
        back_populates=(
            "jurisdiction_person_mappings"
        )
    )


class Commission(db.Model):
    playground_id: Mapped[int | None] = mapped_column(db.ForeignKey("playground.id"), index=True)
    playground_equipment_id: Mapped[int | None] = mapped_column(db.ForeignKey("playground_equipment.id"), index=True)
    __tablename__ = "commission"

    approval_state: Mapped[str] = mapped_column(db.String(20), default="not_required", server_default="not_required", nullable=False, index=True)
    approval_approver_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id", ondelete="RESTRICT"), index=True)
    approval_requested_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    approved_by_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id", ondelete="RESTRICT"))
    approved_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    approval_approver: Mapped[User | None] = relationship(foreign_keys=[approval_approver_user_id])
    approved_by: Mapped[User | None] = relationship(foreign_keys=[approved_by_user_id])

    is_retrospective: Mapped[bool] = mapped_column(db.Boolean, default=False, server_default=false(), nullable=False)
    overdue_notification_deadline: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))

    notify_on_completion: Mapped[bool] = mapped_column(
        db.Boolean, default=False, server_default=false(), nullable=False,
    )
    notify_tenants: Mapped[bool] = mapped_column(
        db.Boolean, default=False, server_default=false(), nullable=False,
    )
    is_high_priority: Mapped[bool] = mapped_column(
        db.Boolean, default=False, server_default=false(), nullable=False,
    )
    priority_is_manual: Mapped[bool] = mapped_column(
        db.Boolean, default=False, server_default=false(), nullable=False,
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(
        db.String(36),
        unique=True,
        nullable=False,
        index=True,
        default=lambda: str(uuid4()),
    )
    erp_id: Mapped[int | None] = mapped_column(db.Integer, unique=True, nullable=True, index=True)
    erp_idnum: Mapped[str | None] = mapped_column(db.String(80), index=True)
    erp_external_identification_number: Mapped[str | None] = mapped_column(db.String(80))
    erp_sync_state: Mapped[str] = mapped_column(
        db.String(30),
        default=CommissionSyncState.SYNCED.value,
        server_default=CommissionSyncState.SYNCED.value,
        nullable=False,
        index=True,
    )
    erp_sync_message: Mapped[str | None] = mapped_column(db.Text)
    source: Mapped[str] = mapped_column(
        db.String(30),
        default=CommissionSource.WOWIPORT.value,
        server_default=CommissionSource.WOWIPORT.value,
        nullable=False,
        index=True,
    )
    assignment_type: Mapped[str] = mapped_column(
        db.String(20),
        default=CommissionAssignmentType.INTERNAL.value,
        server_default=CommissionAssignmentType.INTERNAL.value,
        nullable=False,
        index=True,
    )
    commission_type_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    crafts_process_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    company_code_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    company_code_code: Mapped[str | None] = mapped_column(
        db.String(40),
        index=True,
    )
    economic_unit_erp_id: Mapped[int | None] = mapped_column(
            db.Integer,
            index = True,
    )
    economic_unit_idnum: Mapped[str | None] = mapped_column(
            db.String(100),
            index = True,
    )
    crafts_process_type_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    crafts_process_type_code: Mapped[str | None] = mapped_column(
        db.String(120),
        index=True,
    )
    crafts_process_status_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    crafts_process_status_code: Mapped[str | None] = mapped_column(
        db.String(120),
        index=True,
    )
    sales_tax_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    sales_tax_code: Mapped[str | None] = mapped_column(
        db.String(40),
        index=True,
    )
    creditor_erp_id: Mapped[int | None] = mapped_column(db.Integer)
    department_erp_id: Mapped[int | None] = mapped_column(db.Integer)
    responsible_official_repair_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    local_official_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id", ondelete="RESTRICT"), index=True,
    )
    local_official: Mapped[User | None] = relationship(
        foreign_keys=[local_official_user_id],
    )
    code: Mapped[str | None] = mapped_column(db.String(120), index=True)
    title: Mapped[str | None] = mapped_column(db.String(255))
    description: Mapped[str | None] = mapped_column(db.Text)
    damage_location: Mapped[str | None] = mapped_column(db.String(255))
    contact_person: Mapped[str | None] = mapped_column(db.String(255))
    reporter: Mapped[str | None] = mapped_column(db.Text)
    other_affected: Mapped[str | None] = mapped_column(db.Text)
    preferred_contact_refs: Mapped[list[dict[str, int]] | None] = mapped_column(db.JSON)
    status_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    status_code: Mapped[str | None] = mapped_column(db.String(120), index=True)
    craftsman_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    use_unit_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    use_unit_idnum: Mapped[str | None] = mapped_column(
        db.String(100),
        index=True,
    )
    building_idnum: Mapped[str | None] = mapped_column(
        db.String(100),
        index=True,
    )
    license_agreement_idnum: Mapped[str | None] = mapped_column(
        db.String(100),
        index=True,
    )
    license_agreement_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    apartment_address: Mapped[str | None] = mapped_column(db.String(500))
    apartment_location: Mapped[str | None] = mapped_column(db.String(255))
    tenant_name: Mapped[str | None] = mapped_column(db.String(255))
    user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id"), index=True)
    created_by_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id"), index=True)
    local_status: Mapped[str] = mapped_column(
        db.String(40),
        default=CommissionLocalStatus.OPEN.value,
        nullable=False,
        index=True,
    )
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    recording_date: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    status_changed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    release_date: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    execution_from: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    execution_to: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    completion_successful: Mapped[bool | None] = mapped_column(db.Boolean)
    tenant_charge_requested: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default="0",
        nullable=False,
    )
    tenant_charge_target: Mapped[dict[str, Any] | None] = mapped_column(db.JSON(none_as_null=True))
    completion_reason: Mapped[str | None] = mapped_column(db.Text)
    completion_submitted_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    completion_submitted_by_external_craftsman_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    completion_submitted_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True), index=True)
    review_resolved_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True), index=True)
    review_resolution: Mapped[str | None] = mapped_column(db.String(30))
    review_resolved_by_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id"), index=True)
    review_resolved_by: Mapped[User | None] = relationship(foreign_keys=[review_resolved_by_user_id])
    reissued_from_commission_id: Mapped[int | None] = mapped_column(db.ForeignKey("commission.id"), unique=True)
    reissued_from: Mapped["Commission | None"] = relationship(
        remote_side="Commission.id", foreign_keys=[reissued_from_commission_id], back_populates="reissued_commission",
    )
    reissued_commission: Mapped["Commission | None"] = relationship(
        foreign_keys="Commission.reissued_from_commission_id", back_populates="reissued_from", uselist=False,
    )
    external_assignment_version: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    synced_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    document_synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    document_sync_failed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    document_sync_error: Mapped[str | None] = mapped_column(
        db.Text
    )
    media_synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    media_sync_error: Mapped[str | None] = mapped_column(
        db.Text
    )
    building_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    latitude: Mapped[float | None] = mapped_column(db.Float)
    longitude: Mapped[float | None] = mapped_column(db.Float)

    accepted_appointment_from: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    accepted_appointment_to: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    accepted_appointment_comment: Mapped[str | None] = mapped_column(
        db.Text
    )

    accepted_appointment_has_time: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    accepted_appointment_is_manual: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )

    user: Mapped[User | None] = relationship(
        back_populates="commissions",
        foreign_keys=[user_id],
    )
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_user_id])
    completion_submitted_by: Mapped[User | None] = relationship(
        foreign_keys=[completion_submitted_by_user_id],
    )
    completion_submitted_by_external_craftsman: Mapped[
        ExternalCraftsman | None
    ] = relationship(
        foreign_keys=[
            completion_submitted_by_external_craftsman_id
        ],
        back_populates="completion_submissions",
    )
    positions: Mapped[list["CommissionPosition"]] = relationship(
        back_populates="commission",
        cascade="all, delete-orphan",
        order_by="CommissionPosition.position_index",
    )
    erp_operations: Mapped[list["ErpOutboxOperation"]] = relationship(
        back_populates="commission",
        cascade="all, delete-orphan",
    )
    inventory_movements: Mapped[list["InventoryMovement"]] = relationship(back_populates="commission")
    time_entries: Mapped[list["TimeEntry"]] = relationship(back_populates="commission")
    invoice_links: Mapped[
        list["InvoiceCommission"]
    ] = relationship(
        back_populates="commission"
    )
    photos: Mapped[list["CommissionPhoto"]] = relationship(
        back_populates="commission",
        cascade="all, delete-orphan",
    )
    attachments: Mapped[list["CommissionAttachment"]] = relationship(
        back_populates="commission",
        cascade="all, delete-orphan",
    )
    appointment_requests: Mapped[list["CommissionAppointmentRequest"]] = relationship(
        back_populates="commission",
        cascade="all, delete-orphan",
    )
    push_deliveries: Mapped[list["PushDelivery"]] = relationship(
        back_populates="commission",
    )
    external_assignment_mails: Mapped[
        list["ExternalCommissionAssignmentMail"]
    ] = relationship(
        back_populates="commission",
        cascade="all, delete-orphan",
    )

    @validates("title")
    def normalize_title(self, key: str, value: str | None) -> str | None:
        if value is None:
            return None
        maximum_length = self.__table__.c[key].type.length
        return value if len(value) <= maximum_length else value[:maximum_length - 1].rstrip() + "…"

    def apply_building_location(self, building: WowiBuilding) -> None:
        if self.building_erp_id is not None and self.building_erp_id != building.erp_id:
            self.latitude = self.longitude = None
        self.building_erp_id = building.erp_id
        if (
            building.latitude is not None and -90 <= building.latitude <= 90
            and building.longitude is not None and -180 <= building.longitude <= 180
        ):
            self.latitude, self.longitude = building.latitude, building.longitude

    @property
    def is_actionable(self) -> bool:
        return (
                self.approval_state != "pending"
                and self.erp_id is not None
                and bool(self.erp_idnum)
                and self.rejected_at is None
                and self.review_resolved_at is None
                and self.local_status not in {
                    CommissionLocalStatus.RECORDED.value,
                    CommissionLocalStatus.CANCELED.value,
                    CommissionLocalStatus.DELETED.value,
                }
        )

    def allows_new_time_entries(self, *, allow_on_completed: bool, max_days: int = 0, on_date: date | None = None) -> bool:
        if self.local_status not in {
            CommissionLocalStatus.DONE.value, CommissionLocalStatus.AWAITING_INVOICE.value,
            CommissionLocalStatus.TENANT_CHARGE_REVIEW.value,
        }:
            return True
        if not allow_on_completed:
            return False
        if max_days <= 0:
            return True
        if self.completed_at is None:
            return False
        zone = ZoneInfo("Europe/Berlin")
        completed = self.completed_at
        if completed.tzinfo is None:
            completed = completed.replace(tzinfo=timezone.utc)
        today = on_date or utc_now().astimezone(zone).date()
        return (today - completed.astimezone(zone).date()).days <= max_days

    @property
    def can_be_canceled(self) -> bool:
        return (
            self.erp_id is not None
            and self.deleted_at is None
            and self.approval_state != "pending"
            and self.rejected_at is None
            and self.status_id not in (9, 10, 11)
            and self.local_status in {
                CommissionLocalStatus.OPEN.value,
                CommissionLocalStatus.WAITING_FOR_ACCEPTANCE.value,
                CommissionLocalStatus.IN_PROGRESS.value,
                CommissionLocalStatus.COMPLETION_REVIEW.value,
            }
        )

    @property
    def has_pending_cancellation(self) -> bool:
        return self.local_status == CommissionLocalStatus.CANCELED.value and self.status_id != 10

    @property
    def display_title(self) -> str:
        if len(self.positions) > 1:
            return "Mehrere Positionen"
        if self.title:
            return self.title
        if self.positions:
            return self.positions[0].display_text
        return "Ausstehender Auftrag"

    @property
    def object_type(self) -> str | None:
        payload = self.raw_payload if isinstance(self.raw_payload, dict) else {}
        scope = payload.get("commission_scope")
        if isinstance(scope, dict) and scope.get("object_type") in {
            "license_agreement", "use_unit", "building", "economic_unit",
        }:
            return scope["object_type"]
        for object_type, reference in (
            ("license_agreement", self.license_agreement_id or self.license_agreement_idnum),
            ("use_unit", self.use_unit_id or self.use_unit_idnum),
            ("building", self.building_erp_id or self.building_idnum),
            ("economic_unit", self.economic_unit_erp_id or self.economic_unit_idnum),
        ):
            if reference:
                return object_type
        return None

    @property
    def economic_unit_name(self) -> str | None:
        payload = self.raw_payload if isinstance(self.raw_payload, dict) else {}
        scope = payload.get("commission_scope")
        value = scope.get("economic_unit_name") if isinstance(scope, dict) else None
        return value.strip() or None if isinstance(value, str) else None

    @property
    def contact_information_text(self) -> str:
        return "\n\n".join(
            f"{label}:\n{value.strip()}"
            for label, value in (
                ("Melder", self.reporter),
                ("Weitere Betroffene", self.other_affected),
            )
            if value and value.strip()
        )

    def with_contact_information(self, text: str) -> str:
        value = text.rstrip()
        suffix = self.contact_information_text
        if suffix and value != suffix and not value.endswith("\n\n" + suffix):
            return "\n\n".join(filter(None, (value, suffix)))
        return value

    def without_contact_information(self, text: str | None) -> str | None:
        suffix = self.contact_information_text
        if text and suffix:
            value = text.rstrip()
            if value == suffix:
                return ""
            if value.endswith("\n\n" + suffix):
                return value[:-(len(suffix) + 2)].rstrip()
        return text

    @property
    def needs_completion_review(self) -> bool:
        return (
            self.local_status == CommissionLocalStatus.COMPLETION_REVIEW.value
            and self.completion_successful is False
            and self.completion_submitted_at is not None
            and self.review_resolved_at is None
        )

    @property
    def requires_office_review(self) -> bool:
        return self.local_status == CommissionLocalStatus.COMPLETION_REVIEW.value and self.review_resolved_at is None

    @staticmethod
    def tenant_charge_type_ids() -> set[int]:
        from .settings import SettingKeys, settings

        ids = settings.get(SettingKeys.COMMISSION_TENANT_CHARGE_TYPE_IDS)
        return {item for item in ids if type(item) is int and item > 0} if isinstance(ids, list) else set()

    def tenant_charge_default(self, type_ids: set[int] | None = None) -> bool:
        if self.tenant_charge_target is not None:
            return True
        if self.commission_type_erp_id is None:
            return False
        return self.commission_type_erp_id in (self.tenant_charge_type_ids() if type_ids is None else type_ids)

    @property
    def display_local_status(self) -> str:
        return "rejected" if self.rejected_at is not None else self.local_status

    @property
    def completion_submitted_by_name(
        self,
    ) -> str | None:
        if self.completion_submitted_by is not None:
            return self.completion_submitted_by.display_name

        if (
            self.completion_submitted_by_external_craftsman
            is not None
        ):
            return (
                self
                .completion_submitted_by_external_craftsman
                .display_name
            )

        return None


class WorkflowNotification(db.Model):
    __tablename__ = "workflow_notification"
    __table_args__ = (db.Index("ix_workflow_notification_due", "state", "available_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    notification_key: Mapped[str] = mapped_column(db.String(180), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(db.String(30), nullable=False)
    commission_id: Mapped[int | None] = mapped_column(db.ForeignKey("commission.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int | None] = mapped_column(db.ForeignKey("ticket_mirror.id", ondelete="CASCADE"), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(db.JSON, default=dict, nullable=False)
    state: Mapped[str] = mapped_column(db.String(30), default="pending", server_default="pending", nullable=False)
    attempt_count: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    available_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(db.Text)
    commission: Mapped[Commission | None] = relationship()
    ticket: Mapped["TicketMirror | None"] = relationship()


class CommissionTenantNotification(db.Model):
    __tablename__ = "commission_tenant_notification"
    __table_args__ = (
        UniqueConstraint("commission_id", name="uq_commission_tenant_notification"),
        db.Index("ix_tenant_notification_due", "state", "available_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id", ondelete="CASCADE"), nullable=False,
    )
    state: Mapped[str] = mapped_column(
        db.String(30), default="pending", server_default="pending", nullable=False,
    )
    payload: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    attempt_count: Mapped[int] = mapped_column(
        db.Integer, default=0, server_default="0", nullable=False,
    )
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utc_now, nullable=False,
    )
    locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(db.Text)
    sent_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    commission: Mapped[Commission] = relationship()


class CommissionTenantSmsNotification(db.Model):
    __tablename__ = "commission_tenant_sms_notification"
    __table_args__ = (
        UniqueConstraint("commission_id", name="uq_commission_tenant_sms_notification"),
        db.Index("ix_tenant_sms_notification_due", "state", "available_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id", ondelete="CASCADE"), nullable=False,
    )
    state: Mapped[str] = mapped_column(db.String(30), default="pending", server_default="pending", nullable=False)
    payload: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    attempt_count: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    available_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(db.Text)
    sent_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    commission: Mapped[Commission] = relationship()


class CommissionCompletionNotification(db.Model):
    __tablename__ = "commission_completion_notification"
    __table_args__ = (
        UniqueConstraint("commission_id", "notification_key", name="uq_commission_completion_notification_event"),
        db.Index("ix_completion_notification_due", "state", "available_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id", ondelete="CASCADE"), nullable=False,
    )
    notification_key: Mapped[str] = mapped_column(
        db.String(100), default="completion", server_default="completion", nullable=False,
    )
    report_submitted_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    state: Mapped[str] = mapped_column(
        db.String(30), default="pending", server_default="pending", nullable=False,
    )
    payload: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    attempt_count: Mapped[int] = mapped_column(
        db.Integer, default=0, server_default="0", nullable=False,
    )
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utc_now, nullable=False,
    )
    locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(db.Text)
    sent_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    commission: Mapped[Commission] = relationship()


class ExternalCommissionAssignmentMail(db.Model):
    __tablename__ = "external_commission_assignment_mail"
    __table_args__ = (
        UniqueConstraint(
            "commission_id",
            "assignment_version",
            name="uq_external_assignment_mail_version",
        ),
        db.Index(
            "ix_external_assignment_mail_state",
            "state",
            "available_at",
        ),
        db.Index(
            "ix_external_assignment_mail_craftsman",
            "external_craftsman_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "commission.id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    external_craftsman_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    assignment_version: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
    )
    response_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    response_decision: Mapped[str | None] = mapped_column(db.String(20))
    response_text: Mapped[str | None] = mapped_column(db.Text)
    auto_canceled_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    state: Mapped[str] = mapped_column(
        db.String(30),
        default="pending",
        server_default="pending",
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    locked_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    last_error: Mapped[str | None] = mapped_column(
        db.Text
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    commission: Mapped[Commission] = relationship(
        back_populates="external_assignment_mails"
    )
    external_craftsman: Mapped[
        ExternalCraftsman
    ] = relationship(
        back_populates="assignment_mails"
    )


class CommissionTicketLink(db.Model):
    __tablename__ = "commission_ticket_link"

    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "commission.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    ticket_erp_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "ticket_mirror.erp_id",
            ondelete="CASCADE",
        ),
        primary_key=True,
        index=True,
    )

    commission: Mapped[Commission] = relationship()
    ticket: Mapped["TicketMirror"] = relationship(
        back_populates="commission_links"
    )


class TicketAiAssignmentRule(db.Model):
    __tablename__ = "ticket_ai_assignment_rule"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(
        db.String(160),
        nullable=False,
    )
    condition_text: Mapped[str] = mapped_column(
        db.Text,
        nullable=False,
    )
    target_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "user_account.id",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    target_assignment_type: Mapped[str | None] = mapped_column(
        db.String(20),
        nullable=True,
    )
    target_external_craftsman_id: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    target_craft_activity_id: Mapped[
        int | None
        ] = mapped_column(
        db.ForeignKey(
            "craft_activity.id",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    target_task_template_id: Mapped[
        int | None
        ] = mapped_column(
        db.ForeignKey(
            "time_task_template.id",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    enforcement_mode: Mapped[str] = mapped_column(
        db.String(20),
        default=TicketAiAssignmentMode.SUGGEST.value,
        server_default=TicketAiAssignmentMode.SUGGEST.value,
        nullable=False,
        index=True,
    )
    priority: Mapped[int] = mapped_column(
        db.Integer,
        default=100,
        server_default="100",
        nullable=False,
        index=True,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    updated_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    target_user: Mapped[User | None] = relationship(
        foreign_keys=[target_user_id]
    )
    target_craft_activity: Mapped[
        CraftActivity | None
        ] = relationship(
        foreign_keys=[target_craft_activity_id]
    )
    target_task_template: Mapped[
        "TimeTaskTemplate | None"
    ] = relationship(
        foreign_keys=[target_task_template_id]
    )
    created_by: Mapped[User | None] = relationship(
        foreign_keys=[created_by_user_id]
    )
    updated_by: Mapped[User | None] = relationship(
        foreign_keys=[updated_by_user_id]
    )
    target_external_craftsman: Mapped[
        ExternalCraftsman | None
    ] = relationship(
        foreign_keys=[target_external_craftsman_id]
    )


class TicketMirror(db.Model):
    __tablename__ = "ticket_mirror"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(
        db.Integer,
        unique=True,
        nullable=False,
        index=True,
    )
    id_num: Mapped[str | None] = mapped_column(
        db.String(120),
        index=True,
    )
    subject: Mapped[str | None] = mapped_column(
        db.String(500),
        index=True,
    )
    content_excerpt: Mapped[str | None] = mapped_column(db.Text)
    received_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    status_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    status_code: Mapped[str | None] = mapped_column(
        db.String(120),
        index=True,
    )
    priority_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    priority_code: Mapped[str | None] = mapped_column(
        db.String(120),
    )
    source_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    source_code: Mapped[str | None] = mapped_column(
        db.String(120),
    )
    department_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    department_name: Mapped[str | None] = mapped_column(
        db.String(255),
    )
    assigned_user_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    assignments: Mapped[list[dict[str, Any]] | None] = mapped_column(
        db.JSON
    )
    state: Mapped[str] = mapped_column(
        db.String(30),
        default=TicketMirrorState.NEW.value,
        server_default=TicketMirrorState.NEW.value,
        nullable=False,
        index=True,
    )
    commission_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("commission.id", ondelete="SET NULL"),
        index=True,
    )
    source_signature: Mapped[str | None] = mapped_column(
        db.String(64)
    )
    ai_state: Mapped[str] = mapped_column(
        db.String(30),
        default=TicketAiState.NOT_REQUESTED.value,
        server_default=TicketAiState.NOT_REQUESTED.value,
        nullable=False,
        index=True,
    )
    ai_candidate: Mapped[bool | None] = mapped_column(db.Boolean)
    ai_classification: Mapped[str | None] = mapped_column(
        db.String(30)
    )
    ai_craft_activity_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("craft_activity.id", ondelete="SET NULL"),
        index=True,
    )
    ai_task_template_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey(
                "time_task_template.id",
                ondelete="SET NULL",
            ),
            index=True,
        )
    )
    ai_assignment_rule_id: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "ticket_ai_assignment_rule.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    ai_assigned_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "user_account.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    ai_assignment_mode: Mapped[str | None] = mapped_column(
        db.String(20)
    )
    ai_title: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    ai_commission_text: Mapped[str | None] = mapped_column(db.Text)
    ai_damage_location: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    ai_missing_information: Mapped[list[str] | None] = mapped_column(
        db.JSON
    )
    ai_model: Mapped[str | None] = mapped_column(
        db.String(120)
    )
    ai_input_hash: Mapped[str | None] = mapped_column(
        db.String(64)
    )
    ai_generated_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    ai_error: Mapped[str | None] = mapped_column(db.Text)
    synced_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    commission: Mapped[Commission | None] = relationship()
    commission_links: Mapped[
        list[CommissionTicketLink]
    ] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
    )

    commissions: Mapped[list[Commission]] = relationship(
        "Commission",
        secondary="commission_ticket_link",
        viewonly=True,
        order_by="Commission.id.desc()",
    )
    ai_craft_activity: Mapped[CraftActivity | None] = relationship()

    @property
    def state_label(self) -> str:
        return {
            TicketMirrorState.NEW.value: "Zu prüfen",
            TicketMirrorState.IGNORED.value: "Kein Auftrag",
            TicketMirrorState.CONVERTED.value: "Auftrag erstellt",
        }.get(self.state, self.state)

    @property
    def ai_state_label(self) -> str:
        return {
            TicketAiState.NOT_REQUESTED.value: "Nicht analysiert",
            TicketAiState.QUEUED.value: "Vorbereitung vorgemerkt",
            TicketAiState.PROCESSING.value: "Vorschlag wird erstellt",
            TicketAiState.READY.value: "Vorschlag vorhanden",
            TicketAiState.STALE.value: "Vorschlag veraltet",
            TicketAiState.FAILED.value: "Analyse fehlgeschlagen",
        }.get(self.ai_state, self.ai_state)

    @property
    def ai_classification_label(self) -> str:
        return {
            "clear": "Eindeutig",
            "ambiguous": "Mehrdeutig",
            "no_match": "Nicht zuordenbar",
        }.get(self.ai_classification or "", "")

    ai_task_template: Mapped[
        TimeTaskTemplate | None
    ] = relationship(
        foreign_keys=[ai_task_template_id]
    )

    ai_assignment_rule: Mapped[
        TicketAiAssignmentRule | None
    ] = relationship(
        foreign_keys=[ai_assignment_rule_id]
    )
    ai_assigned_user: Mapped[User | None] = relationship(
        foreign_keys=[ai_assigned_user_id]
    )


class ProcessInfoThread(db.Model):
    __tablename__ = "process_info_thread"

    process_erp_id: Mapped[int] = mapped_column(
        db.Integer,
        primary_key=True,
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    next_sync_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )
    last_error: Mapped[str | None] = mapped_column(db.Text)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class ProcessInfo(db.Model):
    __tablename__ = "process_info"
    __table_args__ = (
        UniqueConstraint(
            "process_erp_id",
            "erp_note_id",
            name="uq_process_info_erp_note",
        ),
    )

    id: Mapped[str] = mapped_column(
        db.String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    process_erp_id: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
        index=True,
    )
    erp_note_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    sender_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    sender_external_craftsman_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    direction: Mapped[str] = mapped_column(
        db.String(20),
        nullable=False,
        index=True,
    )
    body: Mapped[str] = mapped_column(
        db.Text,
        nullable=False,
    )
    erp_body: Mapped[str] = mapped_column(
        db.Text,
        nullable=False,
    )
    erp_note_ids_before: Mapped[list[int] | None] = mapped_column(
        db.JSON
    )
    author_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    erp_date: Mapped[date | None] = mapped_column(
        db.Date
    )
    version: Mapped[int] = mapped_column(
        db.Integer,
        default=1,
        server_default="1",
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        db.String(20),
        default="pending",
        server_default="pending",
        nullable=False,
        index=True,
    )
    mail_state: Mapped[str] = mapped_column(
        db.String(20),
        default="not_required",
        server_default="not_required",
        nullable=False,
        index=True,
    )
    mail_attempt_count: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    mail_available_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    mail_recipients: Mapped[list[str] | None] = mapped_column(
        db.JSON
    )
    last_error: Mapped[str | None] = mapped_column(
        db.Text
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    sender_user: Mapped[User | None] = relationship()
    sender_external_craftsman: Mapped[
        ExternalCraftsman | None
    ] = relationship(
        foreign_keys=[
            sender_external_craftsman_id
        ]
    )

    @classmethod
    def visible_filter(cls):
        return cls.state.notin_(("deleted", "initial_description"))

    @property
    def visible_author_name(self) -> str | None:
        from .blacklist import is_blacklisted

        if (
            is_blacklisted("user", self.sender_user_id)
            or is_blacklisted("external", self.sender_external_craftsman_id)
        ):
            return None
        return self.author_name


class ProcessInfoRead(db.Model):
    __tablename__ = "process_info_read"

    process_info_id: Mapped[str] = mapped_column(
        db.ForeignKey(
            "process_info.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    user_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "user_account.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    read_verified: Mapped[bool] = mapped_column(
        db.Boolean, default=False, server_default=false(), nullable=False,
    )
    read_version: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
    )
    read_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )


class PushDevice(db.Model):
    __tablename__ = "push_device"
    __table_args__ = (
        UniqueConstraint(
            "installation_id",
            name="uq_push_device_installation_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    installation_id: Mapped[str] = mapped_column(
        db.String(36),
        nullable=False,
        index=True,
    )
    device_token: Mapped[str] = mapped_column(
        db.String(512),
        nullable=False,
        index=True,
    )
    platform: Mapped[str] = mapped_column(
        db.String(30),
        default="ios",
        server_default="ios",
        nullable=False,
    )
    app_version: Mapped[str | None] = mapped_column(db.String(80))
    device_name: Mapped[str | None] = mapped_column(db.String(255))
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    last_registered_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="push_devices")
    deliveries: Mapped[list["PushDelivery"]] = relationship(
        back_populates="device",
    )


class PushDelivery(db.Model):
    __tablename__ = "push_delivery"
    __table_args__ = (
        UniqueConstraint(
            "batch_id",
            "device_id",
            name="uq_push_delivery_batch_device",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[str] = mapped_column(
        db.String(36),
        nullable=False,
        index=True,
    )
    device_id: Mapped[int] = mapped_column(
        db.ForeignKey("push_device.id"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    commission_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("commission.id"),
        index=True,
    )
    safety_inspection_job_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey(
            "safety_inspection_job.id"
        ),
        index=True,
    )
    device_token: Mapped[str] = mapped_column(
        db.String(512),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(
        db.String(40),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(db.String(180), nullable=False)
    body: Mapped[str] = mapped_column(db.String(500), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(db.JSON, nullable=False)
    collapse_id: Mapped[str | None] = mapped_column(db.String(64))
    state: Mapped[str] = mapped_column(
        db.String(30),
        default=PushDeliveryState.PENDING.value,
        server_default=PushDeliveryState.PENDING.value,
        nullable=False,
        index=True,
    )
    attempt_count: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )
    locked_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    last_error: Mapped[str | None] = mapped_column(db.Text)
    provider_status: Mapped[int | None] = mapped_column(db.Integer)
    provider_reason: Mapped[str | None] = mapped_column(db.String(120))
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    device: Mapped[PushDevice] = relationship(back_populates="deliveries")
    user: Mapped[User] = relationship(
        back_populates="push_deliveries",
        foreign_keys=[user_id],
    )
    commission: Mapped[Commission | None] = relationship(
        back_populates="push_deliveries",
    )
    safety_inspection_job: Mapped[
        "SafetyInspectionJob | None"
    ] = relationship(
        back_populates="push_deliveries",
    )


class CommissionPosition(db.Model):
    __tablename__ = "commission_position"
    __table_args__ = (
        UniqueConstraint(
            "commission_id",
            "position_index",
            name="uq_commission_position_index",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=False,
        index=True,
    )
    erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    position_index: Mapped[int] = mapped_column(db.Integer, nullable=False)
    position_number: Mapped[float | None] = mapped_column(db.Float)
    code: Mapped[str | None] = mapped_column(db.String(120))
    article_number: Mapped[str | None] = mapped_column(db.String(120))
    commission_text: Mapped[str | None] = mapped_column(db.Text)
    internal_description: Mapped[str | None] = mapped_column(db.Text)
    description: Mapped[str | None] = mapped_column(db.Text)
    units: Mapped[float] = mapped_column(db.Float, default=1, server_default="1", nullable=False)
    unit_price: Mapped[float | None] = mapped_column(db.Float)
    net_amount: Mapped[float | None] = mapped_column(db.Float)
    material_costs: Mapped[float | None] = mapped_column(db.Float)
    labour_costs: Mapped[float | None] = mapped_column(db.Float)
    service_catalog_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    craft_activity_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)

    commission: Mapped[Commission] = relationship(back_populates="positions")

    @property
    def display_article_number(self) -> str:
        return str(self.code or "") if self.article_number is None else self.article_number

    @property
    def display_text(self) -> str:
        return (
                self.internal_description
                or self.commission_text
                or self.description
                or self.code
                or f"Position {self.position_index + 1}"
        )

    def to_erp_payload(self) -> dict[str, Any]:
        values = {
            "CraftActivityId": self.craft_activity_erp_id,
            "Code": self.code,
            "ServiceCatalogId": self.service_catalog_erp_id,
            "CommissionText": self.commission_text,
            "Units": self.units,
            "UnitPrice": self.unit_price,
            "NetAmount": self.net_amount,
            "MaterialCosts": self.material_costs,
            "LabourCosts": self.labour_costs,
            "Description": self.description,
        }
        return {key: value for key, value in values.items() if value is not None}


class CommissionPhoto(db.Model):
    __tablename__ = "commission_photo"
    __table_args__ = (
        UniqueConstraint(
            "commission_id",
            "external_id",
            name="uq_commission_photo_external_id",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    commission_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=True,
        index=True,
    )
    uploaded_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    context: Mapped[str] = mapped_column(
        db.String(40),
        default="order",
        server_default="order",
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(
        db.String(40),
        default="app",
        server_default="app",
        nullable=False,
        index=True,
    )
    external_id: Mapped[str | None] = mapped_column(
        db.String(160),
        index=True,
    )
    external_document_id: Mapped[str] = mapped_column(
        db.String(80),
        default=lambda: str(uuid4()),
        nullable=False,
        unique=True,
        index=True,
    )
    external_file_guid: Mapped[str | None] = mapped_column(
        db.String(64),
        index=True,
    )
    external_entity_name: Mapped[str | None] = mapped_column(
        db.String(80),
        index=True,
    )
    external_entity_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    picture_type_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    picture_type_name: Mapped[str | None] = mapped_column(
        db.String(160)
    )
    original_filename: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
    )
    storage_name: Mapped[str] = mapped_column(
        db.String(500),
        unique=True,
        nullable=False,
    )
    thumbnail_storage_name: Mapped[str] = mapped_column(
        db.String(500),
        unique=True,
        nullable=False,
    )
    mime_type: Mapped[str] = mapped_column(
        db.String(100),
        default="image/jpeg",
        server_default="image/jpeg",
        nullable=False,
    )
    size_bytes: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
    )
    content_sha256: Mapped[str] = mapped_column(
        db.String(64),
        nullable=False,
        index=True,
    )
    metadata_signature: Mapped[str | None] = mapped_column(
        db.String(64),
        index=True,
    )
    caption: Mapped[str | None] = mapped_column(
        db.String(500)
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
        index=True,
    )
    erp_sync_state: Mapped[str] = mapped_column(
        db.String(30),
        default=CommissionSyncState.PENDING.value,
        server_default=CommissionSyncState.PENDING.value,
        nullable=False,
        index=True,
    )
    erp_sync_message: Mapped[str | None] = mapped_column(
        db.Text
    )
    erp_synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    external_updated_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    commission: Mapped[Commission | None] = relationship(
        back_populates="photos"
    )
    uploaded_by: Mapped[User | None] = relationship(
        foreign_keys=[uploaded_by_user_id]
    )


class CommissionAttachment(db.Model):
    __tablename__ = "commission_attachment"
    __table_args__ = (
        UniqueConstraint(
            "commission_id",
            "external_file_guid",
            name="uq_commission_attachment_external_file",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=False,
        index=True,
    )
    uploaded_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    source: Mapped[str] = mapped_column(
        db.String(40),
        default="app",
        server_default="app",
        nullable=False,
        index=True,
    )
    source_entity_name: Mapped[str | None] = mapped_column(
        db.String(80),
        index=True,
    )
    source_entity_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    external_id: Mapped[str | None] = mapped_column(
        db.String(160),
        index=True,
    )
    external_file_guid: Mapped[str | None] = mapped_column(
        db.String(160),
        index=True,
    )
    external_document_id: Mapped[str] = mapped_column(
        db.String(80),
        default=lambda: str(uuid4()),
        nullable=False,
        unique=True,
        index=True,
    )
    original_filename: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
    )
    storage_name: Mapped[str] = mapped_column(
        db.String(500),
        nullable=False,
        unique=True,
    )
    thumbnail_storage_name: Mapped[str | None] = mapped_column(
        db.String(500),
        unique=True,
    )
    mime_type: Mapped[str] = mapped_column(
        db.String(160),
        default="application/octet-stream",
        server_default="application/octet-stream",
        nullable=False,
    )
    size_bytes: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
    )
    content_sha256: Mapped[str] = mapped_column(
        db.String(64),
        nullable=False,
        index=True,
    )
    file_type_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    file_type_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    privacy_category_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    privacy_category_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    caption: Mapped[str | None] = mapped_column(
        db.String(500)
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
        index=True,
    )
    erp_sync_state: Mapped[str] = mapped_column(
        db.String(30),
        default=CommissionSyncState.PENDING.value,
        server_default=CommissionSyncState.PENDING.value,
        nullable=False,
        index=True,
    )
    erp_sync_message: Mapped[str | None] = mapped_column(
        db.Text
    )
    erp_synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    external_created_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    external_updated_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    commission: Mapped[Commission] = relationship(
        back_populates="attachments"
    )
    uploaded_by: Mapped[User | None] = relationship(
        foreign_keys=[uploaded_by_user_id]
    )


class AppointmentWindow(db.Model):
    __tablename__ = "appointment_window"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    code: Mapped[str] = mapped_column(
        db.String(80),
        unique=True,
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )
    start_time: Mapped[time] = mapped_column(
        db.Time,
        nullable=False,
    )
    end_time: Mapped[time] = mapped_column(
        db.Time,
        nullable=False,
    )
    sort_order: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class CommissionAppointmentRequest(db.Model):
    __tablename__ = "commission_appointment_request"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    recipient_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    recipient_email: Mapped[str] = mapped_column(
        db.String(320),
        nullable=False,
        index=True,
    )
    message: Mapped[str | None] = mapped_column(
        db.Text
    )
    token_hash: Mapped[str] = mapped_column(
        db.String(64),
        unique=True,
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        db.String(40),
        default=AppointmentRequestStatus.PENDING.value,
        server_default=AppointmentRequestStatus.PENDING.value,
        nullable=False,
        index=True,
    )
    tenant_comment: Mapped[str | None] = mapped_column(
        db.Text
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    responded_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    expires_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    commission: Mapped[Commission] = relationship(
        back_populates="appointment_requests"
    )
    created_by: Mapped[User | None] = relationship(
        foreign_keys=[created_by_user_id]
    )
    proposals: Mapped[list["CommissionAppointmentProposal"]] = relationship(
        back_populates="appointment_request",
        cascade="all, delete-orphan",
        order_by="CommissionAppointmentProposal.proposed_date",
    )


class CommissionAppointmentProposal(db.Model):
    __tablename__ = "commission_appointment_proposal"
    __table_args__ = (
        UniqueConstraint(
            "appointment_request_id",
            "proposed_date",
            "start_time",
            "end_time",
            name="uq_appointment_proposal_time",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    appointment_request_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "commission_appointment_request.id"
        ),
        nullable=False,
        index=True,
    )
    window_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("appointment_window.id"),
        index=True,
    )
    proposed_date: Mapped[date] = mapped_column(
        db.Date,
        nullable=False,
        index=True,
    )
    start_time: Mapped[time] = mapped_column(
        db.Time,
        nullable=False,
    )
    end_time: Mapped[time] = mapped_column(
        db.Time,
        nullable=False,
    )
    window_name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
    )
    accepted: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default="0",
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    appointment_request: Mapped[CommissionAppointmentRequest] = relationship(
        back_populates="proposals"
    )
    window: Mapped[AppointmentWindow | None] = relationship()


class WowiCompanyCode(db.Model):
    __tablename__ = "wowi_company_code"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(
        db.Integer,
        unique=True,
        nullable=False,
        index=True,
    )
    code: Mapped[str] = mapped_column(
        db.String(40),
        unique=True,
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
        index=True,
    )
    synced_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    document_creation_disabled: Mapped[bool] = mapped_column(
        db.Boolean, default=False, server_default="0", nullable=False,
    )

    @classmethod
    def available_for_documents(cls):
        return cls.query.filter_by(active=True, document_creation_disabled=False)

    invoice_number_mask: Mapped[str] = mapped_column(
        db.String(160),
        default="<company_code>-<year>-<counter>",
        server_default="<company_code>-<year>-<counter>",
        nullable=False,
    )
    invoice_counter: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    invoice_counter_year: Mapped[int | None] = mapped_column(
        db.Integer
    )
    invoice_counter_digits: Mapped[int] = mapped_column(
        db.Integer,
        default=5,
        server_default="5",
        nullable=False,
    )
    offer_number_mask: Mapped[str] = mapped_column(
        db.String(160),
        default=(
            "<company_code>-ANG-"
            "<year>-<counter>"
        ),
        server_default=(
            "<company_code>-ANG-"
            "<year>-<counter>"
        ),
        nullable=False,
    )
    offer_counter: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    offer_counter_year: Mapped[int | None] = (
        mapped_column(
            db.Integer
        )
    )
    offer_counter_digits: Mapped[int] = (
        mapped_column(
            db.Integer,
            default=5,
            server_default="5",
            nullable=False,
        )
    )
    stationery_filename: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    cover_letter_stationery_filename: Mapped[str | None] = mapped_column(db.String(255))
    inspection_logo_data: Mapped[bytes | None] = mapped_column(db.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb"))
    inspection_logo_version: Mapped[str | None] = mapped_column(db.String(64))
    invoice_default_hourly_rate_net: Mapped[float | None] = mapped_column(
        db.Numeric(12, 4)
    )
    invoice_default_vat_rate: Mapped[float | None] = mapped_column(
        db.Numeric(5, 2)
    )
    invoice_material_markup_percent: Mapped[float | None] = mapped_column(
        db.Numeric(7, 2)
    )
    invoice_payment_terms_days: Mapped[int | None] = mapped_column(
        db.Integer
    )
    seller_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_street: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_postal_code: Mapped[str | None] = mapped_column(
        db.String(20)
    )
    seller_town: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_country_code: Mapped[str] = mapped_column(
        db.String(2),
        default="DE",
        server_default="DE",
        nullable=False,
    )
    seller_vat_id: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_tax_number: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_email: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_phone: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_iban: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_bic: Mapped[str | None] = mapped_column(
        db.String(40)
    )
    seller_creditor_id: Mapped[str | None] = mapped_column(db.String(80))
    tenant_billing_issuer_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("wowi_company_code.id", name="fk_company_code_tenant_billing_issuer"),
    )
    tenant_billing_issuer: Mapped["WowiCompanyCode | None"] = relationship(
        remote_side=[id],
    )
    tenant_billing_recipient_email: Mapped[str | None] = mapped_column(db.String(255))
    invoice_delivery_recipients: Mapped[list[str] | None] = mapped_column(db.JSON)
    external_charge_delivery_recipients: Mapped[list[str] | None] = mapped_column(db.JSON)
    tenant_charge_letter_enabled: Mapped[bool] = mapped_column(
        default=False, server_default=db.false(), nullable=False,
    )

    @property
    def uses_tenant_charge_letter(self) -> bool:
        return bool(self.tenant_charge_letter_enabled or self.tenant_billing_issuer_id is not None)

    invoice_billing_rules: Mapped[
        list["InvoiceBillingRule"]
    ] = relationship(
        back_populates="company_code",
        cascade="all, delete-orphan",
    )

    invoices: Mapped[list["Invoice"]] = relationship(
        back_populates="company_code"
    )


class WowiCommissionType(db.Model):
    __tablename__ = "wowi_commission_type"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(db.Integer, unique=True, nullable=False, index=True)
    code: Mapped[str | None] = mapped_column(db.String(160), index=True)
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
        index=True,
    )
    synced_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )


class ErpOutboxOperation(db.Model):
    __tablename__ = "erp_outbox_operation"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_erp_outbox_operation_idempotency_key",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=False,
        index=True,
    )
    operation_type: Mapped[str] = mapped_column(db.String(50), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(db.String(180), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(db.JSON, default=dict, nullable=False)
    state: Mapped[str] = mapped_column(
        db.String(30),
        default=ErpOutboxState.PENDING.value,
        nullable=False,
        index=True,
    )
    attempt_count: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )
    locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(db.Text)
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))

    commission: Mapped[Commission] = relationship(back_populates="erp_operations")


class InventoryLocation(db.Model):
    __tablename__ = "inventory_location"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    code: Mapped[str] = mapped_column(
        db.String(80),
        unique=True,
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )
    location_type: Mapped[str] = mapped_column(
        db.String(40),
        default=InventoryLocationType.WAREHOUSE.value,
        server_default=InventoryLocationType.WAREHOUSE.value,
        nullable=False,
        index=True,
    )
    is_default: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default="0",
        nullable=False,
        index=True,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    stocks: Mapped[list["InventoryStock"]] = relationship(
        back_populates="location",
        cascade="all, delete-orphan",
    )
    outgoing_movements: Mapped[list["InventoryMovement"]] = relationship(
        back_populates="source_location",
        foreign_keys="InventoryMovement.source_location_id",
    )
    incoming_movements: Mapped[list["InventoryMovement"]] = relationship(
        back_populates="target_location",
        foreign_keys="InventoryMovement.target_location_id",
    )

    @property
    def type_label(self) -> str:
        try:
            return InventoryLocationType(
                self.location_type
            ).label
        except ValueError:
            return self.location_type


class InventoryStock(db.Model):
    __tablename__ = "inventory_stock"
    __table_args__ = (
        UniqueConstraint(
            "item_id",
            "location_id",
            name="uq_inventory_stock_item_location",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    item_id: Mapped[int] = mapped_column(
        db.ForeignKey("inventory_item.id"),
        nullable=False,
        index=True,
    )
    location_id: Mapped[int] = mapped_column(
        db.ForeignKey("inventory_location.id"),
        nullable=False,
        index=True,
    )
    quantity: Mapped[float] = mapped_column(
        db.Float,
        default=0,
        server_default="0",
        nullable=False,
    )

    item: Mapped[InventoryItem] = relationship(
        back_populates="stocks"
    )
    location: Mapped[InventoryLocation] = relationship(
        back_populates="stocks"
    )


class InventoryItemBarcode(db.Model):
    __tablename__ = "inventory_item_barcode"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    item_id: Mapped[int] = mapped_column(
        db.ForeignKey("inventory_item.id"),
        nullable=False,
        index=True,
    )
    code: Mapped[str] = mapped_column(
        db.String(160),
        unique=True,
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(
        db.String(40),
        default="ean",
        server_default="ean",
        nullable=False,
        index=True,
    )
    description: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    item: Mapped[InventoryItem] = relationship(
        back_populates="barcodes"
    )


class InventoryItemGroup(db.Model):
    __tablename__ = "inventory_item_group"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    code: Mapped[str] = mapped_column(
        db.String(100),
        unique=True,
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        unique=True,
        nullable=False,
        index=True,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    item_types: Mapped[list["InventoryItemType"]] = relationship(
        back_populates="group"
    )


class InventoryItemType(db.Model):
    __tablename__ = "inventory_item_type"
    __table_args__ = (
        UniqueConstraint(
            "group_id",
            "name",
            name="uq_inventory_item_type_group_name",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    group_id: Mapped[int] = mapped_column(
        db.ForeignKey("inventory_item_group.id"),
        nullable=False,
        index=True,
    )
    code: Mapped[str] = mapped_column(
        db.String(100),
        unique=True,
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )
    unit: Mapped[str] = mapped_column(
        db.String(40),
        default="Stk",
        server_default="Stk",
        nullable=False,
    )
    serial_number_required: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    group: Mapped[InventoryItemGroup] = relationship(
        back_populates="item_types"
    )
    items: Mapped[list["InventoryItem"]] = relationship(
        back_populates="item_type"
    )
    expected_task_materials: Mapped[
        list["TimeTaskExpectedMaterial"]
    ] = relationship(
        back_populates="item_type"
    )


class InventoryItem(db.Model):
    __tablename__ = "inventory_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_type_id: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "inventory_item_type.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    item_number: Mapped[str] = mapped_column(db.String(100), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(db.String(255), nullable=False)
    unit: Mapped[str] = mapped_column(db.String(40), default="Stk", nullable=False)
    ean: Mapped[str | None] = mapped_column(db.String(80), index=True)
    qr_code_payload: Mapped[str] = mapped_column(db.String(160), unique=True, nullable=False,
                                                 default=lambda: f"datlaeuft:item:{uuid4()}")
    stock_quantity: Mapped[float] = mapped_column(db.Float, default=0, nullable=False)
    reorder_level: Mapped[float] = mapped_column(db.Float, default=0, nullable=False)
    billing_base_price_net: Mapped[float | None] = mapped_column(
        db.Numeric(12, 4)
    )
    billing_vat_rate: Mapped[float | None] = mapped_column(
        db.Numeric(5, 2)
    )
    active: Mapped[bool] = mapped_column(db.Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)

    movements: Mapped[list["InventoryMovement"]] = relationship(back_populates="item")
    stocks: Mapped[list["InventoryStock"]] = relationship(
        back_populates="item",
        cascade="all, delete-orphan",
    )
    barcodes: Mapped[list["InventoryItemBarcode"]] = relationship(
        back_populates="item",
        cascade="all, delete-orphan",
    )
    expected_task_materials: Mapped[list["TimeTaskExpectedMaterial"]] = relationship(back_populates="item")

    item_type: Mapped[InventoryItemType | None] = relationship(
        back_populates="items"
    )

    @property
    def is_below_reorder_level(self) -> bool:
        if self.reorder_level <= 0:
            return False

        return self.stock_quantity < self.reorder_level

    @property
    def serial_number_required(self) -> bool:
        return bool(
            self.item_type
            and self.item_type.serial_number_required
        )


class InventoryMovement(db.Model):
    __tablename__ = "inventory_movement"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(db.ForeignKey("inventory_item.id"), nullable=False, index=True)
    item_type_id_snapshot: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "inventory_item_type.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    item_group_id_snapshot: Mapped[int | None] = mapped_column(
        db.ForeignKey(
            "inventory_item_group.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id"), index=True)
    commission_id: Mapped[int | None] = mapped_column(db.ForeignKey("commission.id"), index=True)
    task_template_id: Mapped[int | None] = mapped_column(db.ForeignKey("time_task_template.id"), index=True)
    source_location_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("inventory_location.id"),
        index=True,
    )
    target_location_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("inventory_location.id"),
        index=True,
    )
    movement_type: Mapped[str] = mapped_column(db.String(40), nullable=False, index=True)
    quantity: Mapped[float] = mapped_column(db.Float, nullable=False)
    serial_number: Mapped[str | None] = mapped_column(
        db.String(255),
        index=True,
    )
    note: Mapped[str | None] = mapped_column(db.Text)
    usage_status: Mapped[str] = mapped_column(db.String(40), default=MaterialUsageStatus.INSTALLED.value,
                                              server_default=MaterialUsageStatus.INSTALLED.value, nullable=False,
                                              index=True)
    source: Mapped[str] = mapped_column(db.String(40), default=MaterialSource.WAREHOUSE.value,
                                        server_default=MaterialSource.WAREHOUSE.value, nullable=False, index=True)
    deviation_reason: Mapped[str | None] = mapped_column(db.String(120))
    review_status: Mapped[str] = mapped_column(db.String(40), default=TimeReviewStatus.OK.value,
                                               server_default=TimeReviewStatus.OK.value, nullable=False, index=True)
    review_level: Mapped[str] = mapped_column(db.String(20), default=ReviewLevel.GREEN.value,
                                              server_default=ReviewLevel.GREEN.value, nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False,
                                                  index=True)
    reviewed_by_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id"), index=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))

    item: Mapped[InventoryItem] = relationship(back_populates="movements")
    user: Mapped[User | None] = relationship(back_populates="inventory_movements", foreign_keys=[user_id])
    commission: Mapped[Commission | None] = relationship(back_populates="inventory_movements")
    task_template: Mapped[TimeTaskTemplate | None] = relationship()
    source_location: Mapped[InventoryLocation | None] = relationship(
        back_populates="outgoing_movements",
        foreign_keys=[source_location_id],
    )
    target_location: Mapped[InventoryLocation | None] = relationship(
        back_populates="incoming_movements",
        foreign_keys=[target_location_id],
    )
    reviewed_by: Mapped[User | None] = relationship(foreign_keys=[reviewed_by_user_id])
    item_type_snapshot: Mapped[InventoryItemType | None] = relationship(
        foreign_keys=[item_type_id_snapshot]
    )
    item_group_snapshot: Mapped[InventoryItemGroup | None] = relationship(
        foreign_keys=[item_group_id_snapshot]
    )


class LocalCatalogItem(db.Model):
    __tablename__ = "local_catalog_item"
    __table_args__ = (
        UniqueConstraint("item_number", "name", "business_area", "tax_label", "vat_rate", name="uq_local_catalog_item_variant"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_number: Mapped[str] = mapped_column(
        db.String(100), index=True
    )
    name: Mapped[str] = mapped_column(
        db.String(255), index=True
    )
    business_area: Mapped[str] = mapped_column(
        db.String(100), default="", server_default=""
    )
    product_group: Mapped[str] = mapped_column(
        db.String(100), default="", server_default=""
    )
    unit: Mapped[str] = mapped_column(
        db.String(40), default="Stk", server_default="Stk"
    )
    price_net: Mapped[Decimal] = mapped_column(
        db.Numeric(14, 4), default=0, server_default="0"
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        index=True,
    )
    tax_label: Mapped[str] = mapped_column(
        db.String(80),
        default="Normalsteuersatz",
        server_default="Normalsteuersatz",
    )
    vat_rate: Mapped[Decimal] = mapped_column(
        db.Numeric(5, 2), default=19, server_default="19"
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utc_now
    )


class TimeTaskTemplate(db.Model):
    __tablename__ = "time_task_template"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(db.String(120), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(db.String(255), nullable=False, index=True)
    suggested_minutes: Mapped[int] = mapped_column(db.Integer, default=0, nullable=False)
    review_when_shorter: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    free_time_enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    craft_activity_id: Mapped[int | None] = mapped_column(db.ForeignKey("craft_activity.id"), index=True)
    erp_service_catalogue_id: Mapped[int | None] = mapped_column(db.Integer, unique=True, index=True)
    erp_idnum: Mapped[str | None] = mapped_column(db.String(120), index=True)
    commission_type_erp_ids: Mapped[
        list[int] | None
    ] = mapped_column(db.JSON)
    source: Mapped[str] = mapped_column(db.String(40), default="manual", server_default="manual", nullable=False)
    active: Mapped[bool] = mapped_column(db.Boolean, default=True, nullable=False)
    synced_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))

    craft_activity: Mapped[CraftActivity | None] = relationship(back_populates="service_positions")
    expected_materials: Mapped[list["TimeTaskExpectedMaterial"]] = relationship(back_populates="task_template",
                                                                                cascade="all, delete-orphan")
    invoice_billing_rules: Mapped[
        list["InvoiceBillingRule"]
    ] = relationship(
        back_populates="task_template"
    )


class TimeTaskExpectedMaterial(db.Model):
    __tablename__ = "time_task_expected_material"
    __table_args__ = (
        UniqueConstraint(
            "task_template_id",
            "item_id",
            name="uq_time_task_expected_material_task_item",
        ),
        UniqueConstraint(
            "task_template_id",
            "item_type_id",
            name="uq_time_task_expected_material_task_type",
        ),
        db.CheckConstraint(
            (
                "(item_id IS NOT NULL "
                "AND item_type_id IS NULL) "
                "OR "
                "(item_id IS NULL "
                "AND item_type_id IS NOT NULL)"
            ),
            name="ck_time_task_expected_material_target",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    task_template_id: Mapped[int] = mapped_column(
        db.ForeignKey("time_task_template.id"),
        nullable=False,
        index=True,
    )
    item_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("inventory_item.id"),
        index=True,
    )
    item_type_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("inventory_item_type.id"),
        index=True,
    )
    quantity: Mapped[float] = mapped_column(
        db.Float,
        default=1,
        server_default="1",
        nullable=False,
    )
    required: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default="1",
        nullable=False,
    )
    note: Mapped[str | None] = mapped_column(
        db.Text
    )

    task_template: Mapped[TimeTaskTemplate] = relationship(
        back_populates="expected_materials"
    )
    item: Mapped[InventoryItem | None] = relationship(
        back_populates="expected_task_materials"
    )
    item_type: Mapped[InventoryItemType | None] = relationship(
        back_populates="expected_task_materials"
    )


class TimeEntry(db.Model):
    __tablename__ = "time_entry"
    __table_args__ = (
        UniqueConstraint("safety_inspection_job_id", name="uq_time_entry_safety_inspection_job"),
        db.CheckConstraint(
            "(safety_inspection_job_id IS NULL AND safety_inspection_protocol_id IS NULL) OR "
            "(safety_inspection_job_id IS NOT NULL AND safety_inspection_protocol_id IS NOT NULL "
            "AND commission_id IS NULL)",
            name="ck_time_entry_safety_inspection_source",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=True,
        index=True,
    )
    safety_inspection_job_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("safety_inspection_job.id", name="fk_time_entry_safety_inspection_job"),
    )
    safety_inspection_protocol_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("safety_inspection_protocol.id", name="fk_time_entry_safety_inspection_protocol"),
    )
    user_id: Mapped[int] = mapped_column(db.ForeignKey("user_account.id"), nullable=False, index=True)
    task_template_id: Mapped[int | None] = mapped_column(db.ForeignKey("time_task_template.id"), index=True)
    started_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    service_date: Mapped[date] = mapped_column(
        db.Date,
        default=date.today,
        nullable=False,
        index=True,
    )
    minutes: Mapped[int] = mapped_column(db.Integer, nullable=False)
    work_minutes: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    waiting_minutes: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    material_minutes: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    travel_minutes: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    documentation_minutes: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    extra_minutes: Mapped[int] = mapped_column(db.Integer, default=0, server_default="0", nullable=False)
    deviation_reason: Mapped[str | None] = mapped_column(db.String(120))
    note: Mapped[str | None] = mapped_column(db.Text)
    deviation_minutes: Mapped[int] = mapped_column(db.Integer, default=0, nullable=False)
    deviation_percent: Mapped[float] = mapped_column(db.Float, default=0, nullable=False)
    review_status: Mapped[str] = mapped_column(db.String(40), default=TimeReviewStatus.OK.value, nullable=False,
                                               index=True)
    review_level: Mapped[str] = mapped_column(db.String(20), default=ReviewLevel.GREEN.value,
                                              server_default=ReviewLevel.GREEN.value, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    reviewed_by_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id"), index=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))

    commission: Mapped[Commission | None] = relationship(
        back_populates="time_entries"
    )
    safety_inspection_job: Mapped[SafetyInspectionJob | None] = relationship(back_populates="time_entry")
    safety_inspection_protocol: Mapped[SafetyInspectionProtocol | None] = relationship()
    user: Mapped[User] = relationship(foreign_keys=[user_id], back_populates="time_entries")
    task_template: Mapped[TimeTaskTemplate | None] = relationship()
    reviewed_by: Mapped[User | None] = relationship(foreign_keys=[reviewed_by_user_id])


    @property
    def is_free_time(self) -> bool:
        return (self.commission_id is None and self.safety_inspection_job_id is None
                and self.safety_inspection_protocol_id is None and self.commission is None
                and self.safety_inspection_job is None and self.safety_inspection_protocol is None)

    def allows_free_time_changes(self, *, enabled: bool, max_days: int = 0, on_date: date | None = None) -> bool:
        if not self.is_free_time or not enabled:
            return False
        if max_days <= 0:
            return True
        if self.created_at is None:
            return False
        zone = ZoneInfo("Europe/Berlin")
        created = self.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        today = on_date or utc_now().astimezone(zone).date()
        return (today - created.astimezone(zone).date()).days <= max_days

    def audit_snapshot(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "user_name": self.user.display_name if self.user else None,
            "task_template_id": self.task_template_id,
            "task_title": self.task_template.title if self.task_template else None,
            "service_date": self.service_date.isoformat(),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "note": self.note,
            **{field: getattr(self, field) for field in (
                "minutes", "work_minutes", "waiting_minutes", "material_minutes", "travel_minutes",
                "documentation_minutes", "extra_minutes", "review_status", "review_level",
            )},
        }


class CommissionPerformanceReview(db.Model):
    __tablename__ = "commission_performance_review"
    __table_args__ = (
        UniqueConstraint(
            "commission_id",
            "scope_key",
            name="uq_commission_performance_review_scope",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=False,
        index=True,
    )
    scope_key: Mapped[str] = mapped_column(
        db.String(80),
        nullable=False,
    )
    task_template_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("time_task_template.id"),
        index=True,
    )
    fingerprint: Mapped[str] = mapped_column(
        db.String(64),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        db.String(40),
        default=TimeReviewStatus.NEEDS_REVIEW.value,
        server_default=TimeReviewStatus.NEEDS_REVIEW.value,
        nullable=False,
        index=True,
    )
    reviewed_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    commission: Mapped[Commission] = relationship()
    task_template: Mapped[TimeTaskTemplate | None] = relationship()
    reviewed_by: Mapped[User | None] = relationship()


class InvoiceBillingRule(db.Model):
    __tablename__ = "invoice_billing_rule"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    company_code_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("wowi_company_code.id"),
        index=True,
    )
    rule_type: Mapped[str] = mapped_column(
        db.String(40),
        nullable=False,
        index=True,
    )
    time_type: Mapped[str | None] = mapped_column(
        db.String(80),
        index=True,
    )
    task_template_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("time_task_template.id"),
        index=True,
    )
    enabled: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    position_title: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    hourly_rate_net: Mapped[float | None] = mapped_column(
        db.Numeric(12, 4)
    )
    vat_rate: Mapped[float | None] = mapped_column(
        db.Numeric(5, 2)
    )
    sort_order: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    company_code: Mapped[
        WowiCompanyCode | None
    ] = relationship(
        back_populates="invoice_billing_rules"
    )
    task_template: Mapped[
        TimeTaskTemplate | None
    ] = relationship(
        back_populates="invoice_billing_rules"
    )


class Invoice(db.Model):
    __tablename__ = "invoice"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    public_id: Mapped[str] = mapped_column(
        db.String(36),
        unique=True,
        nullable=False,
        index=True,
        default=lambda: str(uuid4()),
    )
    status: Mapped[str] = mapped_column(
        db.String(40),
        default=InvoiceStatus.DRAFT.value,
        server_default=InvoiceStatus.DRAFT.value,
        nullable=False,
        index=True,
    )
    invoice_kind: Mapped[str] = mapped_column(
        db.String(30),
        default=InvoiceKind.INVOICE.value,
        server_default=InvoiceKind.INVOICE.value,
        nullable=False,
        index=True,
    )
    original_invoice_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("invoice.id"),
        unique=True,
        index=True,
    )
    document_type: Mapped[str] = mapped_column(
        db.String(40),
        default=InvoiceDocumentType.INVOICE.value,
        server_default=InvoiceDocumentType.INVOICE.value,
        nullable=False,
        index=True,
    )
    dms_archive_status: Mapped[str] = mapped_column(
        db.String(30),
        default=InvoiceArchiveStatus.NOT_ARCHIVED.value,
        server_default=InvoiceArchiveStatus.NOT_ARCHIVED.value,
        nullable=False,
        index=True,
    )
    dms_archive_key: Mapped[str | None] = mapped_column(
        db.String(180),
        unique=True,
        index=True,
    )
    dms_document_id: Mapped[str | None] = mapped_column(
        db.String(255),
        unique=True,
        index=True,
    )
    dms_archive_pdf_sha256: Mapped[str | None] = mapped_column(
        db.String(64),
    )
    dms_archive_attempted_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
    )
    dms_archived_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
    )
    dms_archived_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    dms_archive_error: Mapped[str | None] = mapped_column(
        db.Text,
    )

    dms_archived_by: Mapped[User | None] = relationship(
        foreign_keys=[dms_archived_by_user_id],
    )
    company_code_id: Mapped[int] = mapped_column(
        db.ForeignKey("wowi_company_code.id"),
        nullable=False,
        index=True,
    )
    company_code_erp_id: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
        index=True,
    )
    company_code_code: Mapped[str] = mapped_column(
        db.String(40),
        nullable=False,
        index=True,
    )
    invoice_number: Mapped[str | None] = mapped_column(
        db.String(160),
        unique=True,
        index=True,
    )
    invoice_date: Mapped[date | None] = mapped_column(
        db.Date
    )
    service_date_from: Mapped[date | None] = mapped_column(
        db.Date
    )
    service_date_to: Mapped[date | None] = mapped_column(
        db.Date
    )
    due_date: Mapped[date | None] = mapped_column(
        db.Date
    )
    recipient_type: Mapped[str] = mapped_column(
        db.String(40),
        default=InvoiceRecipientType.PRIVATE.value,
        server_default=InvoiceRecipientType.PRIVATE.value,
        nullable=False,
    )
    recipient_person_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    recipient_license_agreement_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    recipient_license_agreement_idnum: Mapped[str | None] = mapped_column(
        db.String(100),
        index=True,
    )
    recipient_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    recipient_name_addition: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    recipient_street: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    recipient_postal_code: Mapped[str | None] = mapped_column(
        db.String(20)
    )
    recipient_town: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    recipient_country_code: Mapped[str] = mapped_column(
        db.String(2),
        default="DE",
        server_default="DE",
        nullable=False,
    )
    recipient_email: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    recipient_vat_id: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_street: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_postal_code: Mapped[str | None] = mapped_column(
        db.String(20)
    )
    seller_town: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_country_code: Mapped[str | None] = mapped_column(
        db.String(2)
    )
    seller_vat_id: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_tax_number: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_email: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    seller_phone: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_iban: Mapped[str | None] = mapped_column(
        db.String(80)
    )
    seller_bic: Mapped[str | None] = mapped_column(
        db.String(40)
    )
    currency_code: Mapped[str] = mapped_column(
        db.String(3),
        default="EUR",
        server_default="EUR",
        nullable=False,
    )
    payment_reference: Mapped[str | None] = mapped_column(
        db.String(160)
    )
    payment_information: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    tenant_billing_reference: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    tenant_charge_letter: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    completed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    completion_mode: Mapped[str | None] = mapped_column(db.String(20))
    delivery_without_attachments: Mapped[bool] = mapped_column(
        default=False, server_default=db.false(), nullable=False,
    )
    insurance_claim_number: Mapped[str | None] = mapped_column(db.String(120))
    introductory_text: Mapped[str | None] = mapped_column(
        db.Text
    )
    cover_letter_title: Mapped[str | None] = mapped_column(db.String(200))
    cover_letter_text: Mapped[str | None] = mapped_column(db.Text)
    cover_letter_date: Mapped[date | None] = mapped_column(db.Date)
    concluding_text: Mapped[str | None] = mapped_column(
        db.Text
    )
    total_net: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    total_vat: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    total_gross: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    document_filename: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    document_sha256: Mapped[str | None] = mapped_column(
        db.String(64)
    )
    dvelop_document_id: Mapped[str | None] = mapped_column(
        db.String(255),
        index=True,
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    archive_error: Mapped[str | None] = mapped_column(
        db.Text
    )
    reference_invoice_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("invoice.id"),
        index=True,
    )
    cancellation_reason: Mapped[str | None] = mapped_column(
        db.Text
    )
    created_by_user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    responsible_user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id"), nullable=False, index=True,
        default=lambda context: context.get_current_parameters()["created_by_user_id"],
    )
    responsibility_revision: Mapped[int] = mapped_column(
        db.Integer, nullable=False, default=0, server_default="0",
    )
    finalized_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    canceled_by_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    finalized_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    canceled_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    company_code: Mapped[WowiCompanyCode] = relationship(
        back_populates="invoices"
    )
    positions: Mapped[list["InvoicePosition"]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by="InvoicePosition.position_index",
    )
    pdf_attachments: Mapped[list["InvoiceAttachment"]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by="[InvoiceAttachment.position_index, InvoiceAttachment.id]",
    )
    commission_links: Mapped[
        list["InvoiceCommission"]
    ] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
    )
    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )
    responsible_user: Mapped[User] = relationship(foreign_keys=[responsible_user_id])
    finalized_by: Mapped[User | None] = relationship(
        foreign_keys=[finalized_by_user_id]
    )
    canceled_by: Mapped[User | None] = relationship(
        foreign_keys=[canceled_by_user_id]
    )
    reference_invoice: Mapped["Invoice | None"] = relationship(
        "Invoice",
        remote_side="Invoice.id",
        foreign_keys=[reference_invoice_id],
        back_populates="related_documents",
    )
    related_documents: Mapped[list["Invoice"]] = relationship(
        "Invoice",
        foreign_keys="Invoice.reference_invoice_id",
        back_populates="reference_invoice",
    )
    original_invoice: Mapped["Invoice | None"] = relationship(
        "Invoice",
        remote_side="Invoice.id",
        foreign_keys=[original_invoice_id],
        back_populates="cancellation_invoice",
    )
    cancellation_invoice: Mapped["Invoice | None"] = relationship(
        "Invoice",
        foreign_keys="Invoice.original_invoice_id",
        back_populates="original_invoice",
        uselist=False,
    )


    external_charge: Mapped["ExternalCharge | None"] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", uselist=False, passive_deletes=True,
    )

    @property
    def is_external_charge(self) -> bool:
        return self.invoice_kind == InvoiceKind.EXTERNAL_CHARGE.value

    @property
    def can_delete(self) -> bool:
        return not self.invoice_number

    @property
    def reference_number(self) -> str | None:
        return self.external_charge.invoice_number if self.is_external_charge and self.external_charge else self.invoice_number

    @property
    def document_label(self) -> str:
        return "Weiterbelastung" if self.is_external_charge else "Stornorechnung" if self.invoice_kind == "cancellation" else "Rechnung"

    @property
    def dms_document_type(self) -> str:
        if self.is_external_charge:
            return "external_charge"
        document_type = "cancellation_invoice" if self.invoice_kind == InvoiceKind.CANCELLATION.value else "invoice"
        if not str(self.billing_contract_number or "").strip():
            document_type += "_without_tenant"
        return document_type

    @property
    def tenant_billing_to_company(self) -> bool:
        return bool(self.tenant_billing_reference and not self.tenant_billing_reference.get("self_billing"))

    @property
    def billing_contract_number(self) -> str | None:
        if self.tenant_billing_reference:
            return self.tenant_billing_reference["agreement_number"]
        return self.recipient_license_agreement_idnum

    @property
    def billing_contract_erp_id(self) -> int | None:
        if self.tenant_billing_reference:
            return self.tenant_billing_reference["agreement_erp_id"]
        return self.recipient_license_agreement_erp_id

    @property
    def has_commission_tenant_charge_target(self) -> bool:
        return any(
            link.commission is not None and link.commission.tenant_charge_target is not None
            and (link.commission.tenant_charge_requested
                 or link.commission.local_status == CommissionLocalStatus.TENANT_CHARGE_REVIEW.value)
            for link in self.commission_links
        )

    @property
    def can_edit_agreement(self) -> bool:
        return (
            self.status == InvoiceStatus.DRAFT.value and self.invoice_kind == InvoiceKind.INVOICE.value
            and not self.has_commission_tenant_charge_target
        )


class ExternalCharge(db.Model):
    __tablename__ = "external_charge"

    invoice_id: Mapped[int] = mapped_column(db.ForeignKey("invoice.id", ondelete="CASCADE"), primary_key=True)
    supplier_name: Mapped[str | None] = mapped_column(db.String(255))
    invoice_number: Mapped[str | None] = mapped_column(db.String(160), index=True)
    gross_amount: Mapped[float | None] = mapped_column(db.Numeric(14, 2))
    service_date: Mapped[date | None] = mapped_column(db.Date)
    purpose: Mapped[str | None] = mapped_column(db.Text)
    original_filename: Mapped[str | None] = mapped_column(db.String(255))
    source_dms_id: Mapped[str | None] = mapped_column(db.String(255), index=True)
    source_hostname: Mapped[str | None] = mapped_column(db.String(255))
    source_repository: Mapped[str | None] = mapped_column(db.String(255))
    source_properties: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    revision: Mapped[int] = mapped_column(default=0, server_default="0", nullable=False)
    invoice: Mapped["Invoice"] = relationship(back_populates="external_charge")


class InvoicePosition(db.Model):
    __tablename__ = "invoice_position"
    __table_args__ = (
        UniqueConstraint(
            "invoice_id",
            "position_index",
            name="uq_invoice_position_index",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    invoice_id: Mapped[int] = mapped_column(
        db.ForeignKey("invoice.id"),
        nullable=False,
        index=True,
    )
    position_index: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(
        db.String(40),
        default=InvoicePositionSource.FREE.value,
        server_default=InvoicePositionSource.FREE.value,
        nullable=False,
        index=True,
    )
    task_template_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("time_task_template.id"),
        index=True,
    )
    inventory_item_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("inventory_item.id"),
        index=True,
    )
    local_catalog_item_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("local_catalog_item.id", ondelete="SET NULL"),
        index=True,
    )
    local_catalog_item: Mapped[LocalCatalogItem | None] = relationship()
    source_data: Mapped[dict[str, Any] | None] = mapped_column(
        db.JSON
    )
    description: Mapped[str] = mapped_column(
        db.Text,
        nullable=False,
    )
    details: Mapped[str | None] = mapped_column(
        db.Text
    )
    quantity: Mapped[float] = mapped_column(
        db.Numeric(12, 4),
        default=1,
        server_default="1",
        nullable=False,
    )
    unit: Mapped[str] = mapped_column(
        db.String(40),
        default="Stk",
        server_default="Stk",
        nullable=False,
    )
    unit_price_net: Mapped[float] = mapped_column(
        db.Numeric(14, 4),
        default=0,
        server_default="0",
        nullable=False,
    )
    vat_rate: Mapped[float] = mapped_column(
        db.Numeric(5, 2),
        default=19,
        server_default="19",
        nullable=False,
    )
    net_amount: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    vat_amount: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    gross_amount: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    invoice: Mapped[Invoice] = relationship(
        back_populates="positions"
    )
    task_template: Mapped[
        TimeTaskTemplate | None
    ] = relationship()
    inventory_item: Mapped[
        InventoryItem | None
    ] = relationship()

    @property
    def article_number(self) -> str:
        return document_position_article_number(self)



class InvoiceCommission(db.Model):
    __tablename__ = "invoice_commission"
    __table_args__ = (
        UniqueConstraint(
            "invoice_id",
            "commission_id",
            name="uq_invoice_commission",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    invoice_id: Mapped[int] = mapped_column(
        db.ForeignKey("invoice.id"),
        nullable=False,
        index=True,
    )
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    invoice: Mapped[Invoice] = relationship(
        back_populates="commission_links"
    )
    commission: Mapped[Commission] = relationship(
        back_populates="invoice_links"
    )


class Offer(db.Model):
    __tablename__ = "offer"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    public_id: Mapped[str] = mapped_column(
        db.String(36),
        unique=True,
        nullable=False,
        index=True,
        default=lambda: str(uuid4()),
    )
    status: Mapped[str] = mapped_column(
        db.String(40),
        default=OfferStatus.DRAFT.value,
        server_default=OfferStatus.DRAFT.value,
        nullable=False,
        index=True,
    )
    source_offer_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("offer.id"),
            index=True,
        )
    )
    company_code_id: Mapped[int] = mapped_column(
        db.ForeignKey("wowi_company_code.id"),
        nullable=False,
        index=True,
    )
    company_code_erp_id: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
            index=True,
        )
    )
    company_code_code: Mapped[str] = (
        mapped_column(
            db.String(40),
            nullable=False,
            index=True,
        )
    )
    craft_activity_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("craft_activity.id"),
            index=True,
        )
    )
    offer_number: Mapped[str | None] = (
        mapped_column(
            db.String(160),
            unique=True,
            index=True,
        )
    )
    offer_date: Mapped[date | None] = (
        mapped_column(
            db.Date
        )
    )
    valid_until: Mapped[date | None] = (
        mapped_column(
            db.Date,
            index=True,
        )
    )
    title: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    object_type: Mapped[str | None] = (
        mapped_column(
            db.String(40),
            index=True,
        )
    )
    object_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    economic_unit_erp_id: Mapped[int | None] = (
        mapped_column(
            db.Integer,
            index=True,
        )
    )
    building_erp_id: Mapped[int | None] = (
        mapped_column(
            db.Integer,
            index=True,
        )
    )
    use_unit_erp_id: Mapped[int | None] = (
        mapped_column(
            db.Integer,
            index=True,
        )
    )
    license_agreement_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    license_agreement_idnum: Mapped[
        str | None
    ] = mapped_column(
        db.String(100),
        index=True,
    )
    object_address: Mapped[str | None] = (
        mapped_column(
            db.String(500)
        )
    )
    object_location: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    tenant_name: Mapped[str | None] = (
        mapped_column(
            db.String(255),
            index=True,
        )
    )
    recipient_type: Mapped[str] = mapped_column(
        db.String(40),
        default=InvoiceRecipientType.PRIVATE.value,
        server_default=(
            InvoiceRecipientType.PRIVATE.value
        ),
        nullable=False,
    )
    recipient_person_erp_id: Mapped[int | None] = (
        mapped_column(
            db.Integer,
            index=True,
        )
    )
    recipient_name: Mapped[str | None] = (
        mapped_column(
            db.String(255),
            index=True,
        )
    )
    recipient_name_addition: Mapped[
        str | None
    ] = mapped_column(
        db.String(255)
    )
    recipient_street: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    recipient_postal_code: Mapped[
        str | None
    ] = mapped_column(
        db.String(20)
    )
    recipient_town: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    recipient_country_code: Mapped[str] = (
        mapped_column(
            db.String(2),
            default="DE",
            server_default="DE",
            nullable=False,
        )
    )
    recipient_email: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    recipient_vat_id: Mapped[str | None] = (
        mapped_column(
            db.String(80)
        )
    )
    seller_name: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    seller_street: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    seller_postal_code: Mapped[str | None] = (
        mapped_column(
            db.String(20)
        )
    )
    seller_town: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    seller_country_code: Mapped[str] = (
        mapped_column(
            db.String(2),
            default="DE",
            server_default="DE",
            nullable=False,
        )
    )
    seller_vat_id: Mapped[str | None] = (
        mapped_column(
            db.String(80)
        )
    )
    seller_tax_number: Mapped[str | None] = (
        mapped_column(
            db.String(80)
        )
    )
    seller_email: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    seller_phone: Mapped[str | None] = (
        mapped_column(
            db.String(80)
        )
    )
    currency_code: Mapped[str] = mapped_column(
        db.String(3),
        default="EUR",
        server_default="EUR",
        nullable=False,
    )
    introductory_text: Mapped[str | None] = (
        mapped_column(
            db.Text
        )
    )
    concluding_text: Mapped[str | None] = (
        mapped_column(
            db.Text
        )
    )
    total_net: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    total_vat: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    total_gross: Mapped[float] = (
        mapped_column(
            db.Numeric(14, 2),
            default=0,
            server_default="0",
            nullable=False,
        )
    )
    document_filename: Mapped[str | None] = (
        mapped_column(
            db.String(255)
        )
    )
    document_sha256: Mapped[str | None] = (
        mapped_column(
            db.String(64)
        )
    )
    commission_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("commission.id"),
            unique=True,
            index=True,
        )
    )
    invoice_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("invoice.id"),
            unique=True,
            index=True,
        )
    )
    status_note: Mapped[str | None] = (
        mapped_column(
            db.Text
        )
    )
    dms_archive_status: Mapped[str] = (
        mapped_column(
            db.String(30),
            default=(
                OfferArchiveStatus
                .NOT_ARCHIVED.value
            ),
            server_default=(
                OfferArchiveStatus
                .NOT_ARCHIVED.value
            ),
            nullable=False,
            index=True,
        )
    )
    dms_archive_key: Mapped[str | None] = (
        mapped_column(
            db.String(180),
            unique=True,
            index=True,
        )
    )
    dms_document_id: Mapped[str | None] = (
        mapped_column(
            db.String(255),
            unique=True,
            index=True,
        )
    )
    dms_archive_pdf_sha256: Mapped[
        str | None
    ] = mapped_column(
        db.String(64)
    )
    dms_archive_attempted_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    dms_archived_at: Mapped[datetime | None] = (
        mapped_column(
            db.DateTime(timezone=True)
        )
    )
    dms_archived_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    dms_archive_error: Mapped[str | None] = (
        mapped_column(
            db.Text
        )
    )
    created_by_user_id: Mapped[int] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            nullable=False,
            index=True,
        )
    )
    released_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            index=True,
        )
    )
    accepted_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            index=True,
        )
    )
    rejected_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            index=True,
        )
    )
    canceled_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            index=True,
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    released_at: Mapped[datetime | None] = (
        mapped_column(
            db.DateTime(timezone=True)
        )
    )
    accepted_at: Mapped[datetime | None] = (
        mapped_column(
            db.DateTime(timezone=True)
        )
    )
    rejected_at: Mapped[datetime | None] = (
        mapped_column(
            db.DateTime(timezone=True)
        )
    )
    canceled_at: Mapped[datetime | None] = (
        mapped_column(
            db.DateTime(timezone=True)
        )
    )
    invoiced_at: Mapped[datetime | None] = (
        mapped_column(
            db.DateTime(timezone=True)
        )
    )

    company_code: Mapped[WowiCompanyCode] = (
        relationship()
    )
    craft_activity: Mapped[
        CraftActivity | None
    ] = relationship()
    commission: Mapped[
        Commission | None
    ] = relationship()
    invoice: Mapped[Invoice | None] = relationship()
    positions: Mapped[list["OfferPosition"]] = (
        relationship(
            back_populates="offer",
            cascade="all, delete-orphan",
            order_by="OfferPosition.position_index",
        )
    )
    source_offer: Mapped["Offer | None"] = (
        relationship(
            "Offer",
            remote_side=[id],
            foreign_keys=[source_offer_id],
        )
    )
    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )
    released_by: Mapped[User | None] = (
        relationship(
            foreign_keys=[released_by_user_id]
        )
    )
    accepted_by: Mapped[User | None] = (
        relationship(
            foreign_keys=[accepted_by_user_id]
        )
    )
    rejected_by: Mapped[User | None] = (
        relationship(
            foreign_keys=[rejected_by_user_id]
        )
    )
    canceled_by: Mapped[User | None] = (
        relationship(
            foreign_keys=[canceled_by_user_id]
        )
    )
    dms_archived_by: Mapped[User | None] = (
        relationship(
            foreign_keys=[
                dms_archived_by_user_id
            ]
        )
    )


class OfferPosition(db.Model):
    __tablename__ = "offer_position"
    __table_args__ = (
        UniqueConstraint(
            "offer_id",
            "position_index",
            name="uq_offer_position_index",
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    offer_id: Mapped[int] = mapped_column(
        db.ForeignKey("offer.id"),
        nullable=False,
        index=True,
    )
    position_index: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(
        db.String(40),
        default=OfferPositionSource.FREE.value,
        server_default=(
            OfferPositionSource.FREE.value
        ),
        nullable=False,
        index=True,
    )
    task_template_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("time_task_template.id"),
            index=True,
        )
    )
    inventory_item_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("inventory_item.id", ondelete="SET NULL"),
        index=True,
    )
    local_catalog_item_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("local_catalog_item.id", ondelete="SET NULL"),
        index=True,
    )
    source_data: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    inventory_item: Mapped[InventoryItem | None] = relationship()
    local_catalog_item: Mapped[LocalCatalogItem | None] = relationship()
    description: Mapped[str] = mapped_column(
        db.Text,
        nullable=False,
    )
    details: Mapped[str | None] = mapped_column(
        db.Text
    )
    quantity: Mapped[float] = mapped_column(
        db.Numeric(12, 4),
        default=1,
        server_default="1",
        nullable=False,
    )
    unit: Mapped[str] = mapped_column(
        db.String(40),
        default="Stk",
        server_default="Stk",
        nullable=False,
    )
    unit_price_net: Mapped[float] = (
        mapped_column(
            db.Numeric(14, 4),
            default=0,
            server_default="0",
            nullable=False,
        )
    )
    vat_rate: Mapped[float] = mapped_column(
        db.Numeric(5, 2),
        default=19,
        server_default="19",
        nullable=False,
    )
    net_amount: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    vat_amount: Mapped[float] = mapped_column(
        db.Numeric(14, 2),
        default=0,
        server_default="0",
        nullable=False,
    )
    gross_amount: Mapped[float] = (
        mapped_column(
            db.Numeric(14, 2),
            default=0,
            server_default="0",
            nullable=False,
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    offer: Mapped[Offer] = relationship(
        back_populates="positions"
    )
    task_template: Mapped[
        TimeTaskTemplate | None
    ] = relationship()

    @property
    def article_number(self) -> str:
        return document_position_article_number(self)



class OfferCraftFallback(db.Model):
    __tablename__ = "offer_craft_fallback"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    craft_activity_id: Mapped[int] = (
        mapped_column(
            db.ForeignKey("craft_activity.id"),
            unique=True,
            nullable=False,
            index=True,
        )
    )
    task_template_id: Mapped[int] = (
        mapped_column(
            db.ForeignKey("time_task_template.id"),
            unique=True,
            nullable=False,
            index=True,
        )
    )
    updated_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            index=True,
        )
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    craft_activity: Mapped[CraftActivity] = (
        relationship()
    )
    task_template: Mapped[TimeTaskTemplate] = (
        relationship()
    )
    updated_by: Mapped[User | None] = (
        relationship()
    )


class TicketCraftFallback(db.Model):
    __tablename__ = "ticket_craft_fallback"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    craft_activity_id: Mapped[int] = (
        mapped_column(
            db.ForeignKey("craft_activity.id"),
            unique=True,
            nullable=False,
            index=True,
        )
    )
    task_template_id: Mapped[int] = (
        mapped_column(
            db.ForeignKey("time_task_template.id"),
            unique=True,
            nullable=False,
            index=True,
        )
    )
    updated_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            index=True,
        )
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    craft_activity: Mapped[CraftActivity] = (
        relationship()
    )
    task_template: Mapped[TimeTaskTemplate] = (
        relationship()
    )
    updated_by: Mapped[User | None] = (
        relationship()
    )


class Playground(db.Model):
    __tablename__ = "playground"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(db.String(36), default=lambda: str(uuid4()), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(db.String(255), nullable=False)
    economic_unit_erp_id: Mapped[int] = mapped_column(db.Integer, nullable=False, index=True)
    building_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    address: Mapped[str | None] = mapped_column(db.String(500))
    location: Mapped[str | None] = mapped_column(db.Text)
    latitude: Mapped[float | None] = mapped_column(db.Float)
    longitude: Mapped[float | None] = mapped_column(db.Float)
    active: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    revision: Mapped[int] = mapped_column(default=1, server_default="1", nullable=False)
    site_revision: Mapped[int] = mapped_column(default=1, server_default="1", nullable=False)
    created_by_user_id: Mapped[int] = mapped_column(db.ForeignKey("user_account.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    equipment: Mapped[list["PlaygroundEquipment"]] = relationship(back_populates="playground")
    plans: Mapped[list["SafetyInspectionGroup"]] = relationship(back_populates="playground")


class PlaygroundEquipmentType(db.Model):
    __tablename__ = "playground_equipment_type"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(db.String(255), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(db.Text)
    active: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    requires_visual_inspection: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    requires_operational_inspection: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    requires_annual_inspection: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    profiles: Mapped[list["PlaygroundEquipmentProfile"]] = relationship(back_populates="equipment_type")

    def requires_inspection(self, kind):
        return getattr(self, f"requires_{kind}_inspection") is not False


class PlaygroundEquipmentProfile(db.Model):
    __tablename__ = "playground_equipment_profile"
    __table_args__ = (UniqueConstraint("equipment_type_id", "inspection_kind", "template_id", name="uq_playground_equipment_profile"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_type_id: Mapped[int] = mapped_column(db.ForeignKey("playground_equipment_type.id"), nullable=False)
    inspection_kind: Mapped[str] = mapped_column(db.String(30), nullable=False)
    template_id: Mapped[int] = mapped_column(db.ForeignKey("safety_inspection_template.id"), nullable=False)
    equipment_type: Mapped["PlaygroundEquipmentType"] = relationship(back_populates="profiles")
    template: Mapped["SafetyInspectionTemplate"] = relationship()


class PlaygroundInspectionLabel(db.Model):
    __tablename__ = "playground_inspection_label"

    inspection_kind: Mapped[str] = mapped_column(db.String(30), primary_key=True)
    label: Mapped[str] = mapped_column(db.String(100), nullable=False)


playground_block_type = db.Table(
    "playground_block_type",
    db.Column("block_id", db.ForeignKey("playground_inspection_block.id"), primary_key=True),
    db.Column("equipment_type_id", db.ForeignKey("playground_equipment_type.id"), primary_key=True),
)


class PlaygroundInspectionBlock(db.Model):
    __tablename__ = "playground_inspection_block"
    __table_args__ = (
        UniqueConstraint("inspection_kind", "template_id", name="uq_playground_block_template"),
        db.CheckConstraint("placement IN ('before', 'after')", name="ck_playground_block_placement"),
        db.CheckConstraint("position_index > 0", name="ck_playground_block_position"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    inspection_kind: Mapped[str] = mapped_column(db.String(30), nullable=False)
    template_id: Mapped[int] = mapped_column(db.ForeignKey("safety_inspection_template.id"), nullable=False, index=True)
    placement: Mapped[str] = mapped_column(db.String(10), nullable=False)
    position_index: Mapped[int] = mapped_column(nullable=False)
    all_types: Mapped[bool] = mapped_column(default=False, server_default=false(), nullable=False)
    revision: Mapped[int] = mapped_column(default=1, server_default="1", nullable=False)
    template: Mapped["SafetyInspectionTemplate"] = relationship()
    equipment_types: Mapped[list["PlaygroundEquipmentType"]] = relationship(secondary=playground_block_type)


class PlaygroundEquipment(db.Model):
    __tablename__ = "playground_equipment"
    __table_args__ = (UniqueConstraint("playground_id", "identifier", name="uq_playground_equipment_identifier"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(db.String(36), default=lambda: str(uuid4()), unique=True, nullable=False)
    playground_id: Mapped[int] = mapped_column(db.ForeignKey("playground.id"), nullable=False, index=True)
    equipment_type_id: Mapped[int] = mapped_column(db.ForeignKey("playground_equipment_type.id"), nullable=False)
    identifier: Mapped[str] = mapped_column(db.String(100), nullable=False)
    name: Mapped[str] = mapped_column(db.String(255), nullable=False)
    manufacturer: Mapped[str | None] = mapped_column(db.String(255))
    model: Mapped[str | None] = mapped_column(db.String(255))
    serial_number: Mapped[str | None] = mapped_column(db.String(255))
    location: Mapped[str | None] = mapped_column(db.Text)
    documentation_reference: Mapped[str | None] = mapped_column(db.Text)
    commissioning_reference: Mapped[str | None] = mapped_column(db.Text)
    status: Mapped[str] = mapped_column(db.String(30), default="planned", server_default="planned", nullable=False)
    installed_on: Mapped[date | None] = mapped_column(db.Date)
    active_from: Mapped[date | None] = mapped_column(db.Date)
    requires_visual_inspection: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    requires_operational_inspection: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    requires_annual_inspection: Mapped[bool] = mapped_column(default=True, server_default=true(), nullable=False)
    inventory_revision: Mapped[int] = mapped_column(default=1, server_default="1", nullable=False)
    inventory_recorded_on: Mapped[date | None] = mapped_column(db.Date)
    removed_on: Mapped[date | None] = mapped_column(db.Date)
    revision: Mapped[int] = mapped_column(default=1, server_default="1", nullable=False)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    playground: Mapped["Playground"] = relationship(back_populates="equipment")
    equipment_type: Mapped["PlaygroundEquipmentType"] = relationship()

    def requires_inspection(self, kind):
        return (
            getattr(self, f"requires_{kind}_inspection") is not False
            and self.equipment_type.requires_inspection(kind)
        )


class SafetyInspectionCategory(db.Model):
    __tablename__ = "safety_inspection_category"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(db.String(120), nullable=False, unique=True)
    icon_data: Mapped[bytes | None] = mapped_column(db.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb"), deferred=True)
    icon_version: Mapped[str | None] = mapped_column(db.String(64))
    templates: Mapped[list["SafetyInspectionTemplate"]] = relationship(back_populates="category")


def default_inspection_category_id(context):
    table = SafetyInspectionCategory.__table__
    category_id = context.connection.execute(db.select(table.c.id).where(table.c.name == "Allgemein")).scalar_one_or_none()
    if category_id is None:
        category_id = context.connection.execute(table.insert().values(name="Allgemein")).inserted_primary_key[0]
    return category_id


class SafetyInspectionTemplate(db.Model):
    __tablename__ = "safety_inspection_template"
    __table_args__ = (
        db.CheckConstraint("time_allowance_minutes > 0", name="ck_safety_inspection_time_allowance"),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )
    description: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    legal_reference: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    usage: Mapped[str] = mapped_column(db.String(20), default="plan", server_default="plan", nullable=False)
    category_id: Mapped[int] = mapped_column(
        db.ForeignKey("safety_inspection_category.id", ondelete="RESTRICT"),
        nullable=False, index=True, default=default_inspection_category_id,
    )
    category: Mapped[SafetyInspectionCategory] = relationship(back_populates="templates")
    requires_duration: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=False, server_default=false())
    allow_not_present: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=True, server_default=true())
    require_not_present_note: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=True, server_default=true())
    time_allowance_minutes: Mapped[int | None] = mapped_column(db.Integer)
    used_for_jobs: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
        )
    )
    updated_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            onupdate=utc_now,
            nullable=False,
        )
    )

    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )
    versions: Mapped[
        list["SafetyInspectionTemplateVersion"]
    ] = relationship(
        back_populates="template",
        cascade="all, delete-orphan",
        order_by=(
            "SafetyInspectionTemplateVersion."
            "version_number"
        ),
    )
    groups: Mapped[
        list["SafetyInspectionGroup"]
    ] = relationship(
        back_populates="template"
    )
    time_surcharges: Mapped[list["SafetyInspectionTimeSurcharge"]] = relationship(
        cascade="all, delete-orphan",
    )

    @property
    def not_present_mode(self) -> str:
        if not self.allow_not_present:
            return "no"
        return "without_note" if self.require_not_present_note is False else "yes"


class SafetyInspectionTimeSurcharge(db.Model):
    __tablename__ = "safety_inspection_time_surcharge"
    __table_args__ = (
        db.CheckConstraint("minutes > 0", name="ck_inspection_surcharge_minutes"),
        db.CheckConstraint("object_erp_id > 0", name="ck_inspection_surcharge_object_id"),
        db.CheckConstraint(
            "object_type IN ('economic_unit', 'building', 'use_unit')", name="ck_inspection_surcharge_object_type",
        ),
    )

    template_id: Mapped[int] = mapped_column(
        db.ForeignKey("safety_inspection_template.id", ondelete="CASCADE"), primary_key=True,
    )
    object_type: Mapped[str] = mapped_column(db.String(30), primary_key=True)
    object_erp_id: Mapped[int] = mapped_column(db.Integer, primary_key=True)
    minutes: Mapped[int] = mapped_column(db.Integer, nullable=False)


class SafetyInspectionTemplateVersion(db.Model):
    __tablename__ = (
        "safety_inspection_template_version"
    )
    __table_args__ = (
        UniqueConstraint(
            "template_id",
            "version_number",
            name=(
                "uq_safety_inspection_template_"
                "version"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    template_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_template.id"
        ),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
        )
    )
    status: Mapped[str] = mapped_column(
        db.String(30),
        default=(
            SafetyInspectionTemplateVersionStatus
            .DRAFT.value
        ),
        server_default=(
            SafetyInspectionTemplateVersionStatus
            .DRAFT.value
        ),
        nullable=False,
        index=True,
    )
    change_note: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    created_by_user_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    published_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
        )
    )
    published_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )

    template: Mapped[
        SafetyInspectionTemplate
    ] = relationship(
        back_populates="versions"
    )
    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )
    published_by: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[published_by_user_id]
    )
    items: Mapped[
        list["SafetyInspectionTemplateItem"]
    ] = relationship(
        back_populates="template_version",
        cascade="all, delete-orphan",
        order_by=(
            "SafetyInspectionTemplateItem."
            "position_index"
        ),
    )
    jobs: Mapped[
        list["SafetyInspectionJob"]
    ] = relationship(
        back_populates="template_version"
    )


class SafetyInspectionTemplateItem(db.Model):
    __tablename__ = (
        "safety_inspection_template_item"
    )
    __table_args__ = (
        UniqueConstraint(
            "template_version_id",
            "position_index",
            name=(
                "uq_safety_inspection_template_"
                "item_position"
            ),
        ),
        UniqueConstraint(
            "template_version_id",
            "stable_key",
            name=(
                "uq_safety_inspection_template_"
                "item_key"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    template_version_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey(
            "safety_inspection_template_version.id"
        ),
        nullable=False,
        index=True,
    )
    stable_key: Mapped[str] = mapped_column(
        db.String(36),
        default=lambda: str(uuid4()),
        nullable=False,
    )
    row_type: Mapped[str] = mapped_column(
        db.String(16),
        default="check",
        server_default="check",
        nullable=False,
    )
    catalog_position: Mapped[str | None] = mapped_column(db.String(16))
    position_index: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
        )
    )
    title: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
    )
    description: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    help_text: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    required: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    allow_not_present: Mapped[bool | None] = mapped_column(db.Boolean)
    require_not_present_note: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=True, server_default=true())
    photo_required_no_defect: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    photo_required_not_present: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    photo_required_defect_info: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    photo_required_defect_urgent: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )

    template_version: Mapped[
        SafetyInspectionTemplateVersion
    ] = relationship(
        back_populates="items"
    )

    @property
    def effective_allow_not_present(self) -> bool:
        if self.allow_not_present is not None:
            return self.allow_not_present
        return self.template_version.template.allow_not_present

    @property
    def effective_require_not_present_note(self) -> bool:
        if self.allow_not_present is not None:
            return self.require_not_present_note is not False
        return self.template_version.template.require_not_present_note is not False


class SafetyInspectionSchedule(db.Model):
    __tablename__ = "safety_inspection_schedule"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        unique=True,
        index=True,
    )
    frequency: Mapped[str] = mapped_column(
        db.String(30),
        default=(
            SafetyInspectionScheduleFrequency
            .MONTHLY.value
        ),
        server_default=(
            SafetyInspectionScheduleFrequency
            .MONTHLY.value
        ),
        nullable=False,
    )
    interval_value: Mapped[int] = (
        mapped_column(
            db.Integer,
            default=1,
            server_default="1",
            nullable=False,
        )
    )
    generation_mode: Mapped[
        str
    ] = mapped_column(
        db.String(40),
        default=(
            SafetyInspectionGenerationMode
            .PREVIOUS_MONTH_DAY.value
        ),
        server_default=(
            SafetyInspectionGenerationMode
            .PREVIOUS_MONTH_DAY.value
        ),
        nullable=False,
    )
    generation_lead_days: Mapped[
        int
    ] = mapped_column(
        db.Integer,
        default=7,
        server_default="7",
        nullable=False,
    )
    generation_day_of_month: Mapped[
        int | None
    ] = mapped_column(db.Integer)
    due_start_offset_days: Mapped[
        int
    ] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    due_end_offset_days: Mapped[
        int
    ] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    warning_days: Mapped[int] = (
        mapped_column(
            db.Integer,
            default=7,
            server_default="7",
            nullable=False,
        )
    )
    grace_days: Mapped[int] = (
        mapped_column(
            db.Integer,
            default=0,
            server_default="0",
            nullable=False,
        )
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
        )
    )
    updated_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            onupdate=utc_now,
            nullable=False,
        )
    )

    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )
    groups: Mapped[
        list["SafetyInspectionGroup"]
    ] = relationship(
        back_populates="schedule"
    )


class SafetyInspectionGroup(db.Model):
    __tablename__ = "safety_inspection_group"
    __table_args__ = (UniqueConstraint("playground_id", "inspection_kind", name="uq_playground_inspection_plan"),)

    playground_id: Mapped[int | None] = mapped_column(db.ForeignKey("playground.id"), index=True)
    inspection_kind: Mapped[str | None] = mapped_column(db.String(30))
    due_at_period_start: Mapped[bool] = mapped_column(default=False, server_default=false(), nullable=False)
    playground: Mapped["Playground | None"] = relationship(back_populates="plans")

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        unique=True,
        index=True,
    )
    description: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    template_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_template.id"
        ),
        nullable=False,
        index=True,
    )
    schedule_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_schedule.id"
        ),
        nullable=False,
        index=True,
    )
    object_level: Mapped[str] = (
        mapped_column(
            db.String(30),
            nullable=False,
            index=True,
        )
    )
    selection_mode: Mapped[str] = mapped_column(
        db.String(30), default="fixed", server_default="whitelist", nullable=False,
    )
    id_num_regex: Mapped[
        str | None
    ] = mapped_column(db.Text)
    id_num_regex_action: Mapped[
        str | None
    ] = mapped_column(
        db.String(20)
    )
    department_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("wowi_department.id"),
        nullable=True,
        index=True,
    )
    fallback_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    corrective_commission_type_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        nullable=True,
        index=True,
    )
    corrective_craft_activity_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("craft_activity.id"),
        nullable=True,
        index=True,
    )
    corrective_task_template_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("time_task_template.id"),
        nullable=True,
        index=True,
    )
    first_period_start: Mapped[
        date
    ] = mapped_column(
        db.Date,
        nullable=False,
        index=True,
    )
    ends_on: Mapped[
        date | None
    ] = mapped_column(
        db.Date,
        index=True,
    )
    include_vacancies: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    automatic_archive: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    archive_original_photos: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    last_generation_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    last_generation_error: Mapped[
        str | None
    ] = mapped_column(db.Text)
    created_by_user_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
        )
    )
    updated_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            onupdate=utc_now,
            nullable=False,
        )
    )

    template: Mapped[
        SafetyInspectionTemplate
    ] = relationship(
        back_populates="groups"
    )
    schedule: Mapped[
        SafetyInspectionSchedule
    ] = relationship(
        back_populates="groups"
    )
    department: Mapped[WowiDepartment | None] = relationship()
    fallback_user: Mapped[User | None] = relationship(
        foreign_keys=[fallback_user_id]
    )
    corrective_craft_activity: Mapped[CraftActivity | None] = relationship()
    corrective_task_template: Mapped[TimeTaskTemplate | None] = relationship()
    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )
    targets: Mapped[
        list["SafetyInspectionGroupTarget"]
    ] = relationship(
        back_populates="group",
        cascade="all, delete-orphan",
    )
    jobs: Mapped[
        list["SafetyInspectionJob"]
    ] = relationship(
        back_populates="group"
    )

    @property
    def corrective_orders_enabled(self) -> bool:
        return all(value is not None for value in (
            self.corrective_commission_type_erp_id,
            self.corrective_craft_activity_id,
            self.corrective_task_template_id,
        ))


class SafetyInspectionGroupTarget(db.Model):
    __tablename__ = (
        "safety_inspection_group_target"
    )
    __table_args__ = (
        UniqueConstraint(
            "group_id",
            "object_type",
            "object_erp_id",
            name=(
                "uq_safety_inspection_group_"
                "target"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    group_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_group.id"
        ),
        nullable=False,
        index=True,
    )
    object_type: Mapped[str] = (
        mapped_column(
            db.String(30),
            nullable=False,
            index=True,
        )
    )
    object_erp_id: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
            index=True,
        )
    )
    object_label: Mapped[
        str | None
    ] = mapped_column(db.String(500))
    included: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )

    group: Mapped[
        SafetyInspectionGroup
    ] = relationship(
        back_populates="targets"
    )


class SafetyInspectionJob(db.Model):
    __tablename__ = "safety_inspection_job"
    __table_args__ = (
        db.CheckConstraint("duration_minutes BETWEEN 1 AND 1440", name="ck_safety_inspection_duration"),
        UniqueConstraint("group_id", "playground_id", "period_start", "scope_key", name="uq_playground_job_scope"),
        UniqueConstraint(
            "group_id",
            "object_level",
            "object_erp_id",
            "period_start",
            name=(
                "uq_safety_inspection_job_period"
            ),
        ),
        {"sqlite_autoincrement": True},
    )

    playground_id: Mapped[int | None] = mapped_column(db.ForeignKey("playground.id"), index=True)
    parent_job_id: Mapped[int | None] = mapped_column(db.ForeignKey("safety_inspection_job.id"), index=True)
    replacement_job_id: Mapped[int | None] = mapped_column(db.ForeignKey("safety_inspection_job.id"), index=True)
    scope_key: Mapped[str] = mapped_column(db.String(80), default="regular", server_default="regular", nullable=False)
    scope_version: Mapped[int] = mapped_column(default=1, server_default="1", nullable=False)
    scope_locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    scope_data: Mapped[dict | None] = mapped_column(db.JSON)
    duration_minutes: Mapped[int | None] = mapped_column(db.Integer)
    time_surcharge_minutes: Mapped[int | None] = mapped_column(db.Integer)
    playground: Mapped["Playground | None"] = relationship()
    parent_job: Mapped["SafetyInspectionJob | None"] = relationship(remote_side="SafetyInspectionJob.id", foreign_keys=[parent_job_id], back_populates="supplements")
    supplements: Mapped[list["SafetyInspectionJob"]] = relationship(foreign_keys=[parent_job_id], back_populates="parent_job")
    replacement_job: Mapped["SafetyInspectionJob | None"] = relationship(remote_side="SafetyInspectionJob.id", foreign_keys=[replacement_job_id], back_populates="replaced_jobs")
    replaced_jobs: Mapped[list["SafetyInspectionJob"]] = relationship(foreign_keys=[replacement_job_id], back_populates="replacement_job")

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    public_id: Mapped[str] = mapped_column(
        db.String(36),
        default=lambda: str(uuid4()),
        nullable=False,
        unique=True,
        index=True,
    )
    group_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_group.id"
        ),
        nullable=False,
        index=True,
    )
    template_version_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey(
            "safety_inspection_template_version.id"
        ),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        db.String(40),
        default=(
            SafetyInspectionJobStatus
            .PLANNED.value
        ),
        server_default=(
            SafetyInspectionJobStatus
            .PLANNED.value
        ),
        nullable=False,
        index=True,
    )
    period_key: Mapped[str] = (
        mapped_column(
            db.String(80),
            nullable=False,
            index=True,
        )
    )
    period_start: Mapped[date] = (
        mapped_column(
            db.Date,
            nullable=False,
            index=True,
        )
    )
    period_end: Mapped[date] = (
        mapped_column(
            db.Date,
            nullable=False,
            index=True,
        )
    )
    due_from: Mapped[date] = mapped_column(
        db.Date,
        nullable=False,
        index=True,
    )
    due_to: Mapped[date] = mapped_column(
        db.Date,
        nullable=False,
        index=True,
    )
    warning_on: Mapped[date] = (
        mapped_column(
            db.Date,
            nullable=False,
            index=True,
        )
    )
    missed_on: Mapped[date] = (
        mapped_column(
            db.Date,
            nullable=False,
            index=True,
        )
    )
    object_level: Mapped[str] = (
        mapped_column(
            db.String(30),
            nullable=False,
            index=True,
        )
    )
    object_erp_id: Mapped[int | None] = (
        mapped_column(
            db.Integer,
            nullable=True,
            index=True,
        )
    )
    company_code_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    company_code_code: Mapped[
        str | None
    ] = mapped_column(
        db.String(40),
        index=True,
    )
    economic_unit_erp_id: Mapped[
        int
    ] = mapped_column(
        db.Integer,
        nullable=False,
        index=True,
    )
    economic_unit_idnum: Mapped[
        str | None
    ] = mapped_column(
        db.String(100),
        index=True,
    )
    economic_unit_name: Mapped[
        str | None
    ] = mapped_column(db.String(255))
    building_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    building_idnum: Mapped[
        str | None
    ] = mapped_column(
        db.String(100),
        index=True,
    )
    use_unit_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    use_unit_idnum: Mapped[
        str | None
    ] = mapped_column(
        db.String(100),
        index=True,
    )
    object_address: Mapped[
        str | None
    ] = mapped_column(db.String(500))
    object_location: Mapped[
        str | None
    ] = mapped_column(db.String(255))
    latitude: Mapped[
        float | None
    ] = mapped_column(db.Float)
    longitude: Mapped[
        float | None
    ] = mapped_column(db.Float)
    department_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("wowi_department.id"),
        nullable=True,
        index=True,
    )
    jurisdiction_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey(
            "wowi_economic_unit_jurisdiction.id"
        ),
        index=True,
    )
    assigned_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    responsible_official_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    assignment_source: Mapped[
        str
    ] = mapped_column(
        db.String(30),
        default=(
            SafetyInspectionAssignmentSource
            .UNASSIGNED.value
        ),
        server_default=(
            SafetyInspectionAssignmentSource
            .UNASSIGNED.value
        ),
        nullable=False,
        index=True,
    )
    assignment_error: Mapped[
        str | None
    ] = mapped_column(db.Text)
    visit_data: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    overall_note: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    started_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    completed_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    completed_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    missed_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    canceled_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    canceled_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    cancellation_reason: Mapped[
        str | None
    ] = mapped_column(db.Text)
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
            index=True,
        )
    )
    updated_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            onupdate=utc_now,
            nullable=False,
        )
    )

    group: Mapped[
        SafetyInspectionGroup
    ] = relationship(
        back_populates="jobs"
    )
    template_version: Mapped[
        SafetyInspectionTemplateVersion
    ] = relationship(
        back_populates="jobs"
    )
    department: Mapped[WowiDepartment | None] = relationship()
    jurisdiction: Mapped[
        WowiEconomicUnitJurisdiction | None
    ] = relationship()
    assigned_user: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[assigned_user_id]
    )
    completed_by: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[completed_by_user_id]
    )
    canceled_by: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[canceled_by_user_id]
    )
    results: Mapped[
        list["SafetyInspectionResult"]
    ] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        order_by=(
            "SafetyInspectionResult."
            "position_index"
        ),
    )
    defects: Mapped[
        list["SafetyInspectionDefect"]
    ] = relationship(
        back_populates="job"
    )
    protocols: Mapped[
        list["SafetyInspectionProtocol"]
    ] = relationship(
        back_populates="job",
        order_by=(
            "SafetyInspectionProtocol."
            "version_number"
        ),
    )
    time_entry: Mapped[TimeEntry | None] = relationship(
        back_populates="safety_inspection_job",
        passive_deletes="all",
    )
    push_deliveries: Mapped[
        list["PushDelivery"]
    ] = relationship(
        back_populates="safety_inspection_job",
    )

    @property
    def playground_requirements_notice(self) -> str | None:
        if self.playground_id and not self.is_terminal:
            return (self.scope_data or {}).get("requirements_notice")
        return None

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            SafetyInspectionJobStatus
            .COMPLETED.value,
            SafetyInspectionJobStatus
            .COMPLETED_WITH_DEFECTS.value,
            SafetyInspectionJobStatus
            .MISSED.value,
            SafetyInspectionJobStatus
            .CANCELED.value,
        }

    @property
    def is_overdue(self) -> bool:
        return (
            not self.is_terminal
            and self.due_to < date.today()
        )

    @property
    def is_due(self) -> bool:
        return (
            not self.is_terminal
            and self.due_from <= date.today()
            <= self.due_to
        )


class SafetyInspectionResult(db.Model):
    __tablename__ = "safety_inspection_result"
    __table_args__ = (
        UniqueConstraint(
            "job_id",
            "item_key",
            name=(
                "uq_safety_inspection_result_item"
            ),
        ),
        UniqueConstraint(
            "job_id",
            "position_index",
            name=(
                "uq_safety_inspection_result_position"
            ),
        ),
    )

    equipment_id: Mapped[int | None] = mapped_column(db.ForeignKey("playground_equipment.id"), index=True)
    equipment_label: Mapped[str | None] = mapped_column(db.String(255))
    excluded_reason: Mapped[str | None] = mapped_column(db.Text)
    equipment: Mapped["PlaygroundEquipment | None"] = relationship()

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    public_id: Mapped[str] = mapped_column(
        db.String(36),
        default=lambda: str(uuid4()),
        nullable=False,
        unique=True,
        index=True,
    )
    job_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_job.id"
        ),
        nullable=False,
        index=True,
    )
    template_item_id: Mapped[int] = (
        mapped_column(
            db.ForeignKey(
                "safety_inspection_template_item.id"
            ),
            nullable=False,
            index=True,
        )
    )
    item_key: Mapped[str] = mapped_column(
        db.String(36),
        nullable=False,
    )
    section_key: Mapped[str | None] = mapped_column(db.String(36))
    section_title: Mapped[str | None] = mapped_column(db.String(255))
    item_catalog_position: Mapped[str | None] = mapped_column(db.String(16))
    position_index: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
        )
    )
    item_title: Mapped[str] = (
        mapped_column(
            db.String(255),
            nullable=False,
        )
    )
    item_description: Mapped[
        str | None
    ] = mapped_column(db.Text)
    item_help_text: Mapped[
        str | None
    ] = mapped_column(db.Text)
    required: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    allow_not_present: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    require_not_present_note: Mapped[bool] = mapped_column(db.Boolean, nullable=False, default=True, server_default=true())
    photo_required_no_defect: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    photo_required_not_present: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    photo_required_defect_info: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    photo_required_defect_urgent: Mapped[
        bool
    ] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        db.String(40),
        default=(
            SafetyInspectionResultState
            .NOT_CHECKED.value
        ),
        server_default=(
            SafetyInspectionResultState
            .NOT_CHECKED.value
        ),
        nullable=False,
        index=True,
    )
    note: Mapped[str | None] = (
        mapped_column(db.Text)
    )
    immediate_action: Mapped[
        str | None
    ] = mapped_column(db.Text)
    checked_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    checked_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    not_present_acknowledged_version: Mapped[int | None] = mapped_column(db.Integer)
    version: Mapped[int] = mapped_column(
        db.Integer,
        default=1,
        server_default="1",
        nullable=False,
    )
    updated_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            onupdate=utc_now,
            nullable=False,
        )
    )

    job: Mapped[
        SafetyInspectionJob
    ] = relationship(
        back_populates="results"
    )
    template_item: Mapped[
        SafetyInspectionTemplateItem
    ] = relationship()
    checked_by: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[checked_by_user_id]
    )
    photos: Mapped[
        list["SafetyInspectionPhoto"]
    ] = relationship(
        back_populates="result",
        cascade="all, delete-orphan",
    )
    defect: Mapped[
        "SafetyInspectionDefect | None"
    ] = relationship(
        back_populates="result",
        cascade="all, delete-orphan",
        uselist=False,
    )

    @property
    def display_title(self) -> str:
        if self.item_catalog_position:
            return f"{self.item_catalog_position} · {self.item_title}"
        return self.item_title


class SafetyInspectionPhoto(db.Model):
    __tablename__ = "safety_inspection_photo"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    public_id: Mapped[str] = mapped_column(
        db.String(36),
        default=lambda: str(uuid4()),
        nullable=False,
        unique=True,
        index=True,
    )
    result_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_result.id"
        ),
        nullable=False,
        index=True,
    )
    uploaded_by_user_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(
        db.String(30),
        default=(
            SafetyInspectionPhotoSource
            .CAMERA.value
        ),
        server_default=(
            SafetyInspectionPhotoSource
            .CAMERA.value
        ),
        nullable=False,
        index=True,
    )
    original_filename: Mapped[str] = (
        mapped_column(
            db.String(255),
            nullable=False,
        )
    )
    storage_name: Mapped[str] = (
        mapped_column(
            db.String(500),
            nullable=False,
            unique=True,
        )
    )
    thumbnail_storage_name: Mapped[
        str
    ] = mapped_column(
        db.String(500),
        nullable=False,
        unique=True,
    )
    mime_type: Mapped[str] = (
        mapped_column(
            db.String(100),
            default="image/jpeg",
            server_default="image/jpeg",
            nullable=False,
        )
    )
    size_bytes: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
        )
    )
    content_sha256: Mapped[str] = (
        mapped_column(
            db.String(64),
            nullable=False,
            index=True,
        )
    )
    caption: Mapped[str | None] = (
        mapped_column(db.String(500))
    )
    captured_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        server_default=true(),
        nullable=False,
        index=True,
    )
    dms_archive_status: Mapped[
        str
    ] = mapped_column(
        db.String(30),
        default=(
            SafetyInspectionArchiveStatus
            .NOT_ARCHIVED.value
        ),
        server_default=(
            SafetyInspectionArchiveStatus
            .NOT_ARCHIVED.value
        ),
        nullable=False,
        index=True,
    )
    dms_document_id: Mapped[
        str | None
    ] = mapped_column(
        db.String(255),
        unique=True,
    )
    dms_archive_attempted_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    dms_archived_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    dms_archive_error: Mapped[
        str | None
    ] = mapped_column(db.Text)
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
            index=True,
        )
    )
    updated_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            onupdate=utc_now,
            nullable=False,
        )
    )
    deleted_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )

    result: Mapped[
        SafetyInspectionResult
    ] = relationship(
        back_populates="photos"
    )
    uploaded_by: Mapped[User] = relationship(
        foreign_keys=[uploaded_by_user_id]
    )


class SafetyInspectionDefect(db.Model):
    __tablename__ = "safety_inspection_defect"
    __table_args__ = (
        UniqueConstraint(
            "result_id",
            name=(
                "uq_safety_inspection_defect_result"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    public_id: Mapped[str] = mapped_column(
        db.String(36),
        default=lambda: str(uuid4()),
        nullable=False,
        unique=True,
        index=True,
    )
    job_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_job.id"
        ),
        nullable=False,
        index=True,
    )
    result_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_result.id"
        ),
        nullable=False,
        index=True,
    )
    severity: Mapped[str] = (
        mapped_column(
            db.String(40),
            nullable=False,
            index=True,
        )
    )
    status: Mapped[str] = mapped_column(
        db.String(40),
        default=(
            SafetyInspectionDefectStatus
            .OPEN.value
        ),
        server_default=(
            SafetyInspectionDefectStatus
            .OPEN.value
        ),
        nullable=False,
        index=True,
    )
    description: Mapped[str] = (
        mapped_column(
            db.Text,
            nullable=False,
        )
    )
    immediate_action: Mapped[
        str | None
    ] = mapped_column(db.Text)
    review_note: Mapped[
        str | None
    ] = mapped_column(db.Text)
    reviewer_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
            index=True,
        )
    )
    resolved_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    resolved_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    dismissed_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    dismissed_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )

    job: Mapped[
        SafetyInspectionJob
    ] = relationship(
        back_populates="defects"
    )
    result: Mapped[
        SafetyInspectionResult
    ] = relationship(
        back_populates="defect"
    )
    reviewer: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[reviewer_user_id]
    )
    resolved_by: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[resolved_by_user_id]
    )
    dismissed_by: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[dismissed_by_user_id]
    )
    commission_links: Mapped[
        list[
            "SafetyInspectionDefectCommission"
        ]
    ] = relationship(
        back_populates="defect",
        cascade="all, delete-orphan",
    )


class SafetyInspectionDefectCommission(
    db.Model
):
    __tablename__ = (
        "safety_inspection_defect_commission"
    )
    __table_args__ = (
        UniqueConstraint(
            "defect_id",
            "commission_id",
            name=(
                "uq_safety_inspection_defect_"
                "commission"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    defect_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_defect.id"
        ),
        nullable=False,
        index=True,
    )
    commission_id: Mapped[int] = (
        mapped_column(
            db.ForeignKey("commission.id"),
            nullable=False,
            index=True,
        )
    )
    primary_link: Mapped[bool] = (
        mapped_column(
            db.Boolean,
            default=True,
            server_default=true(),
            nullable=False,
        )
    )
    created_by_user_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
        )
    )

    defect: Mapped[
        SafetyInspectionDefect
    ] = relationship(
        back_populates="commission_links"
    )
    commission: Mapped[
        Commission
    ] = relationship()
    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )


class SafetyInspectionProtocol(db.Model):
    __tablename__ = "safety_inspection_protocol"
    __table_args__ = (
        UniqueConstraint(
            "job_id",
            "version_number",
            name=(
                "uq_safety_inspection_protocol_"
                "version"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    job_id: Mapped[int] = mapped_column(
        db.ForeignKey(
            "safety_inspection_job.id"
        ),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
        )
    )
    correction_reason: Mapped[
        str | None
    ] = mapped_column(db.Text)
    document_filename: Mapped[str] = (
        mapped_column(
            db.String(255),
            nullable=False,
        )
    )
    document_sha256: Mapped[str] = (
        mapped_column(
            db.String(64),
            nullable=False,
        )
    )
    dms_archive_status: Mapped[
        str
    ] = mapped_column(
        db.String(30),
        default=(
            SafetyInspectionArchiveStatus
            .NOT_ARCHIVED.value
        ),
        server_default=(
            SafetyInspectionArchiveStatus
            .NOT_ARCHIVED.value
        ),
        nullable=False,
        index=True,
    )
    dms_archive_key: Mapped[
        str | None
    ] = mapped_column(
        db.String(180),
        unique=True,
    )
    dms_document_id: Mapped[
        str | None
    ] = mapped_column(
        db.String(255),
        unique=True,
    )
    dms_archive_pdf_sha256: Mapped[
        str | None
    ] = mapped_column(db.String(64))
    dms_archive_attempted_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    dms_archived_at: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    dms_archived_by_user_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        index=True,
    )
    dms_archive_error: Mapped[
        str | None
    ] = mapped_column(db.Text)
    created_by_user_id: Mapped[
        int
    ] = mapped_column(
        db.ForeignKey("user_account.id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = (
        mapped_column(
            db.DateTime(timezone=True),
            default=utc_now,
            nullable=False,
            index=True,
        )
    )

    job: Mapped[
        SafetyInspectionJob
    ] = relationship(
        back_populates="protocols"
    )
    created_by: Mapped[User] = relationship(
        foreign_keys=[created_by_user_id]
    )
    dms_archived_by: Mapped[
        User | None
    ] = relationship(
        foreign_keys=[
            dms_archived_by_user_id
        ]
    )


class HealthHeartbeat(db.Model):
    __tablename__ = "health_heartbeat"

    name: Mapped[str] = mapped_column(
        db.String(40),
        primary_key=True,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        nullable=False,
    )


class WebhookEvent(db.Model):
    __tablename__ = "webhook_event"

    __table_args__ = (
        db.Index(
            "ix_webhook_event_processed_received_at",
            "processed",
            "received_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str | None] = mapped_column(db.String(80), index=True)
    entity_name: Mapped[str | None] = mapped_column(db.String(120), index=True)
    entity_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    action: Mapped[str | None] = mapped_column(db.String(40), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(db.JSON, nullable=False)
    processed: Mapped[bool] = mapped_column(db.Boolean, default=False, nullable=False)
    message: Mapped[str | None] = mapped_column(db.Text)
    received_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False,
                                                  index=True)

    attempt_count: Mapped[int] = mapped_column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    processing_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True),
        index=True,
    )
    processed_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))


class AuditLog(db.Model):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id"), index=True)
    actor_external_craftsman_id: Mapped[
        int | None
    ] = mapped_column(
        db.ForeignKey(
            "external_craftsman.id",
            ondelete="SET NULL",
        ),
        index=True,
    )
    action: Mapped[str] = mapped_column(db.String(120), nullable=False, index=True)
    entity_type: Mapped[str | None] = mapped_column(db.String(120), index=True)
    entity_id: Mapped[str | None] = mapped_column(db.String(120), index=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(db.JSON)
    ip_address: Mapped[str | None] = mapped_column(db.String(80))
    user_agent: Mapped[str | None] = mapped_column(db.String(255))
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False,
                                                 index=True)

    actor: Mapped[User | None] = relationship()
    external_actor: Mapped[
        ExternalCraftsman | None
    ] = relationship()


class ApiTokenBlocklist(db.Model):
    __tablename__ = "api_token_blocklist"
    __table_args__ = (UniqueConstraint("jti", name="uq_api_token_blocklist_jti"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    jti: Mapped[str] = mapped_column(db.String(80), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)


class WowiDepartment(db.Model):
    __tablename__ = "wowi_department"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    erp_id: Mapped[int] = mapped_column(
        db.Integer,
        unique=True,
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    craft_activity_mappings: Mapped[
        list["CraftActivityDepartmentMapping"]
    ] = relationship(
        back_populates="department",
    )


class CraftActivityDepartmentMapping(db.Model):
    __tablename__ = "craft_activity_department_mapping"

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    craft_activity_id: Mapped[int] = mapped_column(
        db.ForeignKey("craft_activity.id"),
        unique=True,
        nullable=False,
        index=True,
    )
    department_id: Mapped[int] = mapped_column(
        db.ForeignKey("wowi_department.id"),
        nullable=False,
        index=True,
    )
    updated_by_user_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey("user_account.id"),
            index=True,
        )
    )
    updated_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    craft_activity: Mapped[CraftActivity] = relationship(
        back_populates="department_mapping"
    )
    department: Mapped[WowiDepartment] = relationship(
        back_populates="craft_activity_mappings"
    )
    updated_by: Mapped[User | None] = relationship()


class InvoiceAttachment(db.Model):
    __tablename__ = "invoice_attachment"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(db.ForeignKey("invoice.id", ondelete="CASCADE"), nullable=False, index=True)
    uploaded_by_user_id: Mapped[int | None] = mapped_column(db.ForeignKey("user_account.id", ondelete="SET NULL"))
    original_filename: Mapped[str] = mapped_column(db.String(255), nullable=False)
    storage_name: Mapped[str] = mapped_column(db.String(500), nullable=False, unique=True)
    sha256: Mapped[str] = mapped_column(db.String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(db.Integer, nullable=False)
    page_count: Mapped[int] = mapped_column(db.Integer, nullable=False)
    position_index: Mapped[int] = mapped_column(db.Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    invoice: Mapped["Invoice"] = relationship(back_populates="pdf_attachments")
    uploaded_by: Mapped["User | None"] = relationship()


class WowiResponsibleOfficial(db.Model):
    __tablename__ = "wowi_responsible_official"

    erp_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    user_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    person_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    name: Mapped[str | None] = mapped_column(db.String(500))
    active: Mapped[bool] = mapped_column(db.Boolean, default=True, nullable=False)
    synced_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))


class WowiEconomicUnit(db.Model):
    __tablename__ = "wowi_economic_unit"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(
        db.Integer,
        unique=True,
        nullable=False,
        index=True,
    )
    id_num: Mapped[str | None] = mapped_column(
        db.String(100),
        index=True,
    )
    name: Mapped[str | None] = mapped_column(
        db.String(255),
        index=True,
    )
    location: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    company_code_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    company_code_code: Mapped[str | None] = mapped_column(
        db.String(40),
        index=True,
    )
    universal_responsibility: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        nullable=False,
    )
    universal_responsible_official_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    universal_responsible_person_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    universal_responsible_user_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    universal_responsible_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    buildings: Mapped[list["WowiBuilding"]] = relationship(
        back_populates="economic_unit"
    )
    use_units: Mapped[list["WowiUseUnit"]] = relationship(
        back_populates="economic_unit"
    )
    jurisdictions: Mapped[
        list["WowiEconomicUnitJurisdiction"]
    ] = relationship(
        back_populates="economic_unit",
        cascade="all, delete-orphan",
    )


class WowiEconomicUnitJurisdiction(db.Model):
    __tablename__ = "wowi_economic_unit_jurisdiction"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(
        db.Integer,
        unique=True,
        nullable=False,
        index=True,
    )
    economic_unit_id: Mapped[int] = mapped_column(
        db.ForeignKey("wowi_economic_unit.id"),
        nullable=False,
        index=True,
    )
    department_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    department_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    department_type_erp_id: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
        index=True,
    )
    department_type_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    responsible_official_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    responsible_person_erp_id: Mapped[
        int | None
    ] = mapped_column(
        db.Integer,
        index=True,
    )
    responsible_user_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    responsible_name: Mapped[str | None] = mapped_column(
        db.String(255)
    )
    main_jurisdiction: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    economic_unit: Mapped[WowiEconomicUnit] = relationship(
        back_populates="jurisdictions"
    )


class WowiLicenseAgreement(db.Model):
    __tablename__ = "wowi_license_agreement"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(
        db.Integer,
        unique=True,
        nullable=False,
        index=True,
    )
    id_num: Mapped[str | None] = mapped_column(
        db.String(100),
        index=True,
    )
    use_unit_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    use_unit_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("wowi_use_unit.id"),
        index=True,
    )
    start_date: Mapped[date | None] = mapped_column(db.Date)
    end_date: Mapped[date | None] = mapped_column(db.Date)
    is_vacancy: Mapped[bool] = mapped_column(
        db.Boolean,
        default=False,
        nullable=False,
        index=True,
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )

    use_unit: Mapped["WowiUseUnit | None"] = relationship(
        back_populates="license_agreements"
    )
    contractors: Mapped[list["WowiContractor"]] = relationship(
        back_populates="license_agreement",
        cascade="all, delete-orphan",
    )


class WowiContractor(db.Model):
    __tablename__ = "wowi_contractor"
    __table_args__ = (
        db.Index(
            (
                "ux_wowi_contractor_"
                "erp_license_agreement"
            ),
            "erp_id",
            "license_agreement_erp_id",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(
        primary_key=True
    )
    erp_id: Mapped[int] = mapped_column(
        db.Integer,
        nullable=False,
        index=True,
    )
    license_agreement_erp_id: Mapped[int] = (
        mapped_column(
            db.Integer,
            nullable=False,
            index=True,
        )
    )
    license_agreement_id: Mapped[int | None] = (
        mapped_column(
            db.ForeignKey(
                "wowi_license_agreement.id"
            ),
            index=True,
        )
    )
    person_erp_id: Mapped[int | None] = (
        mapped_column(
            db.Integer,
            index=True,
        )
    )
    display_name: Mapped[str] = mapped_column(
        db.String(255),
        nullable=False,
        index=True,
    )
    contractual_use_from: Mapped[date | None] = (
        mapped_column(
            db.Date
        )
    )
    contractual_use_to: Mapped[date | None] = (
        mapped_column(
            db.Date
        )
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = (
        mapped_column(
            db.DateTime(timezone=True)
        )
    )

    license_agreement: Mapped[
        WowiLicenseAgreement | None
    ] = relationship(
        back_populates="contractors"
    )


class WowiBuilding(db.Model):
    __tablename__ = "wowi_building"

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(db.Integer, unique=True, index=True, nullable=False)
    id_num: Mapped[str | None] = mapped_column(db.String(100), index=True)
    economic_unit_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    economic_unit_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("wowi_economic_unit.id"),
        index=True,
    )
    street: Mapped[str | None] = mapped_column(db.String(255))
    zip_code: Mapped[str | None] = mapped_column(db.String(20))
    town: Mapped[str | None] = mapped_column(db.String(255))
    address: Mapped[str | None] = mapped_column(db.String(500))
    latitude: Mapped[float | None] = mapped_column(db.Float)
    longitude: Mapped[float | None] = mapped_column(db.Float)
    coordinate_source: Mapped[str | None] = mapped_column(db.String(40))
    geocoded_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    exit_date: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(db.Boolean, default=True, nullable=False)
    synced_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    economic_unit: Mapped[
        WowiEconomicUnit | None
    ] = relationship(
        back_populates="buildings"
    )
    use_units: Mapped[list["WowiUseUnit"]] = relationship(
        back_populates="building"
    )


class WowiUseUnit(db.Model):
    __tablename__ = "wowi_use_unit"

    usage_type_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    usage_type_name: Mapped[str | None] = mapped_column(db.String(255))
    usage_type_valid_from: Mapped[date | None] = mapped_column(db.Date)
    usage_type_valid_to: Mapped[date | None] = mapped_column(db.Date)

    id: Mapped[int] = mapped_column(primary_key=True)
    erp_id: Mapped[int] = mapped_column(db.Integer, unique=True, index=True, nullable=False)
    id_num: Mapped[str | None] = mapped_column(db.String(100), index=True)
    economic_unit_erp_id: Mapped[int | None] = mapped_column(
        db.Integer,
        index=True,
    )
    economic_unit_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("wowi_economic_unit.id"),
        index=True,
    )
    building_erp_id: Mapped[int | None] = mapped_column(db.Integer, index=True)
    building_id: Mapped[int | None] = mapped_column(db.ForeignKey("wowi_building.id"), index=True)
    floor_name: Mapped[str | None] = mapped_column(db.String(255))
    position_name: Mapped[str | None] = mapped_column(db.String(255))
    description_of_position: Mapped[str | None] = mapped_column(db.String(255))
    address: Mapped[str | None] = mapped_column(db.String(500))
    exit_date: Mapped[
        datetime | None
    ] = mapped_column(
        db.DateTime(timezone=True)
    )
    active: Mapped[bool] = mapped_column(
        db.Boolean,
        default=True,
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    economic_unit: Mapped[
        WowiEconomicUnit | None
    ] = relationship(
        back_populates="use_units"
    )
    building: Mapped[
        WowiBuilding | None
    ] = relationship(
        back_populates="use_units"
    )
    license_agreements: Mapped[
        list[WowiLicenseAgreement]
    ] = relationship(
        back_populates="use_unit"
    )


class ProcessInfoExternalRead(db.Model):
    __tablename__ = "process_info_external_read"

    process_info_id: Mapped[str] = mapped_column(
        db.ForeignKey("process_info.id", ondelete="CASCADE"), primary_key=True,
    )
    external_craftsman_id: Mapped[int] = mapped_column(
        db.ForeignKey("external_craftsman.id", ondelete="CASCADE"), primary_key=True,
    )
    read_version: Mapped[int] = mapped_column(nullable=False)
    read_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utc_now, nullable=False,
    )


class BrowserPushSubscription(db.Model):
    __tablename__ = "browser_push_subscription"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        db.ForeignKey("user_account.id", ondelete="CASCADE"), index=True,
    )
    endpoint_hash: Mapped[str] = mapped_column(db.String(64), unique=True)
    subscription: Mapped[dict] = mapped_column(db.JSON, nullable=False)
    active: Mapped[bool] = mapped_column(
        db.Boolean, default=True, server_default=true(), nullable=False,
    )


class ProcessInfoDelivery(db.Model):
    __tablename__ = "process_info_delivery"
    __table_args__ = (
        UniqueConstraint(
            "process_info_id", "version", "channel", "destination_key",
            name="uq_process_info_delivery_destination",
        ),
        db.Index("ix_process_info_delivery_due", "state", "available_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    process_info_id: Mapped[str] = mapped_column(
        db.ForeignKey("process_info.id", ondelete="CASCADE"), index=True,
    )
    version: Mapped[int] = mapped_column(nullable=False)
    commission_id: Mapped[int] = mapped_column(
        db.ForeignKey("commission.id", ondelete="CASCADE"), nullable=False,
    )
    user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id", ondelete="SET NULL"), index=True,
    )
    recipient_key: Mapped[str] = mapped_column(db.String(80), nullable=False)
    recipient_email: Mapped[str] = mapped_column(db.String(255), nullable=False)
    recipient_name: Mapped[str] = mapped_column(db.String(255), nullable=False)
    channel: Mapped[str] = mapped_column(db.String(20), nullable=False)
    destination_key: Mapped[str] = mapped_column(db.String(80), nullable=False)
    subscription_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("browser_push_subscription.id", ondelete="CASCADE"),
    )
    state: Mapped[str] = mapped_column(
        db.String(20), default="pending", server_default="pending", nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(
        default=0, server_default="0", nullable=False,
    )
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utc_now, nullable=False,
    )
    sent_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(db.Text)


class BlacklistEntry(db.Model):
    __tablename__ = "blacklist_entry"
    __table_args__ = (
        db.CheckConstraint(
            "target_type IN ('user', 'official', 'external')",
            name="ck_blacklist_target_type",
        ),
        db.CheckConstraint("target_id > 0", name="ck_blacklist_target_id"),
    )

    target_type: Mapped[str] = mapped_column(db.String(20), primary_key=True)
    target_id: Mapped[int] = mapped_column(db.Integer, primary_key=True)
    name_snapshot: Mapped[str] = mapped_column(db.String(500), nullable=False)
    reason: Mapped[str | None] = mapped_column(db.String(500))
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utc_now, nullable=False,
    )


class SafetyInspectionMobileOperation(db.Model):
    __tablename__ = "safety_inspection_mobile_operation"

    user_id: Mapped[int] = mapped_column(db.Integer, primary_key=True)
    operation_id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    job_id: Mapped[int] = mapped_column(db.Integer, nullable=False, index=True)
    request_sha256: Mapped[str] = mapped_column(db.String(64), nullable=False)
    response_payload: Mapped[dict] = mapped_column(db.JSON, nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )


class MobileSyncOperation(db.Model):
    __tablename__ = "mobile_sync_operation"

    user_id: Mapped[int] = mapped_column(db.Integer, primary_key=True)
    operation_id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    request_sha256: Mapped[str] = mapped_column(db.String(64), nullable=False)
    response_payload: Mapped[dict] = mapped_column(db.JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)


class MobileSyncConflict(db.Model):
    __tablename__ = "mobile_sync_conflict"
    __table_args__ = (db.Index("ix_mobile_sync_conflict_last_seen", "last_seen_at"),)

    user_id: Mapped[int] = mapped_column(db.ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True)
    operation_id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    commission_id: Mapped[int | None] = mapped_column(db.ForeignKey("commission.id", ondelete="SET NULL"))
    method: Mapped[str] = mapped_column(db.String(6), nullable=False)
    path: Mapped[str] = mapped_column(db.String(512), nullable=False)
    base_path: Mapped[str] = mapped_column(db.String(512), nullable=False)
    details: Mapped[dict] = mapped_column(db.JSON, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)
    attempts: Mapped[int] = mapped_column(db.Integer, default=1, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    user: Mapped[User] = relationship()
    commission: Mapped[Commission | None] = relationship()


class MobileSyncReport(db.Model):
    __tablename__ = "mobile_sync_report"

    user_id: Mapped[int] = mapped_column(db.ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True)
    device_id: Mapped[str] = mapped_column(db.String(36), primary_key=True)
    app_version: Mapped[str] = mapped_column(db.String(40), nullable=False)
    app_build: Mapped[str] = mapped_column(db.String(40), nullable=False)
    reported_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), nullable=False)
    total_entries: Mapped[int] = mapped_column(db.Integer, nullable=False)
    entries: Mapped[list[dict]] = mapped_column(db.JSON, nullable=False)


class MobileSyncDelivery(db.Model):
    __tablename__ = "mobile_sync_delivery"

    id: Mapped[str] = mapped_column(db.String(200), primary_key=True)
    user_id: Mapped[int] = mapped_column(db.Integer, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(db.String(40), nullable=False)
    payload: Mapped[dict] = mapped_column(db.JSON, nullable=False)
    state: Mapped[str] = mapped_column(db.String(20), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(db.Text)
    available_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, nullable=False)


class MapPoint(db.Model):
    __tablename__ = "map_point"
    __table_args__ = (
        db.CheckConstraint("latitude >= -90 AND latitude <= 90", name="ck_map_point_latitude"),
        db.CheckConstraint("longitude >= -180 AND longitude <= 180", name="ck_map_point_longitude"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(db.String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(db.Text)
    latitude: Mapped[float] = mapped_column(db.Float, nullable=False)
    longitude: Mapped[float] = mapped_column(db.Float, nullable=False)
    active: Mapped[bool] = mapped_column(default=True, nullable=False)
    logo_data: Mapped[bytes | None] = mapped_column(db.LargeBinary().with_variant(MEDIUMBLOB(), "mysql", "mariadb"))
    logo_version: Mapped[str | None] = mapped_column(db.String(64))
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class TicketAiJob(db.Model):
    __tablename__ = "ticket_ai_job"

    ticket_id: Mapped[int] = mapped_column(
        db.ForeignKey("ticket_mirror.id", ondelete="CASCADE"),
        primary_key=True,
    )
    revision: Mapped[int] = mapped_column(default=1, nullable=False)
    source_signature: Mapped[str | None] = mapped_column(db.String(64))
    automatic: Mapped[bool] = mapped_column(default=True, nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("user_account.id", ondelete="SET NULL")
    )
    available_at: Mapped[datetime] = mapped_column(
        db.DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )
    attempt_count: Mapped[int] = mapped_column(default=0, nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    lock_token: Mapped[str | None] = mapped_column(db.String(32))




