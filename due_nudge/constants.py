"""Shared names and statuses for Due Nudge."""

COLLECTIONS_MANAGER = "Collections Manager"
COLLECTIONS_EXECUTIVE = "Collections Executive"

WORKFLOW_NAME = "Collection Draft Approval"

# Collection Draft statuses (workflow states)
DRAFT = "Draft"
PENDING_APPROVAL = "Pending Approval"
APPROVED = "Approved"
SENDING = "Sending"
SENT = "Sent"
FAILED = "Failed"
CANCELLED = "Cancelled"
EXPIRED = "Expired"

OPEN_STATUSES = (DRAFT, PENDING_APPROVAL, APPROVED)
# A draft in one of these statuses "used up" its stage for the trigger invoice.
DEDUPE_STATUSES = (DRAFT, PENDING_APPROVAL, APPROVED, SENDING, SENT)

# Approval modes
MANUAL = "Manual"
SEMI_AUTO = "Semi-auto"
AUTOPILOT = "Autopilot"

CHANNEL_EMAIL = "Email"

DEFAULT_EMAIL_TEMPLATE = "Due Nudge - Payment Reminder"
