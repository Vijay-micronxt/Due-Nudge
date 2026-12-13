"""AI features (Phase 4): wording of reminders, reading customer replies, suggested replies.

The model never sends anything and never writes a fact: amounts, invoice numbers,
dates and links are put in by code, and every AI output is checked before a person
sees it (see ``validator``). The provider, model and key are set per site in
``site_config.json`` under ``due_nudge_ai`` (see ``config``).
"""
