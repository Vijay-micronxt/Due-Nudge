# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe

from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase

# The behaviour is tested in due_nudge/tests (test_ai, test_promises, test_replies).
test_ignore = [
	*EXTERNAL_DOCTYPES,
	"AI Call Log",
	"Collection Message Log",
	"Collection Draft",
	"Promise to Pay",
]


class TestCollectionPaymentClaim(DueNudgeTestCase):
	def test_doctype_exists(self):
		self.assertTrue(frappe.db.exists("DocType", "Collection Payment Claim"))
