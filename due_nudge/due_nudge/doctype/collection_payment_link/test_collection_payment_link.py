# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe

from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase

test_ignore = EXTERNAL_DOCTYPES


class TestCollectionPaymentLink(DueNudgeTestCase):
	"""Links are made by due_nudge.payments only (see tests/test_payment_links.py)."""

	def test_read_only_for_collections_roles(self):
		meta = frappe.get_meta("Collection Payment Link")
		self.assertTrue(meta.in_create)
		for perm in meta.permissions:
			if perm.role in ("Collections Manager", "Collections Executive"):
				self.assertTrue(perm.read)
				self.assertFalse(perm.create or perm.write or perm.delete)
		self.assertTrue(
			all(f.read_only for f in meta.fields if f.fieldtype not in ("Column Break", "Section Break"))
		)
