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
# WhatsApp only: set from provider webhooks after Sent (Phase 2).
DELIVERED = "Delivered"
READ = "Read"
FAILED = "Failed"
CANCELLED = "Cancelled"
EXPIRED = "Expired"

OPEN_STATUSES = (DRAFT, PENDING_APPROVAL, APPROVED)
# A message left Due Nudge: counts toward the daily cap and can no longer be changed.
SENT_STATUSES = (SENT, DELIVERED, READ)

# Approval modes
MANUAL = "Manual"
SEMI_AUTO = "Semi-auto"
AUTOPILOT = "Autopilot"

CHANNEL_EMAIL = "Email"
CHANNEL_WHATSAPP = "WhatsApp"
# Collection Rule channel: WhatsApp when the customer can get it, otherwise email.
CHANNEL_WHATSAPP_ELSE_EMAIL = "WhatsApp, else Email"

PROVIDER_DRY_RUN = "Dry Run"
PROVIDER_WHATS91 = "Whats91"

DEFAULT_EMAIL_TEMPLATE = "Due Nudge - Payment Reminder"
DEFAULT_THANK_YOU_TEMPLATE = "Due Nudge - Thank You"
