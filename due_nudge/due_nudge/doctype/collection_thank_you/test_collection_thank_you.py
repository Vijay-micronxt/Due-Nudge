# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe

from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase

test_ignore = [*EXTERNAL_DOCTYPES, "Collection Message Log"]


class TestCollectionThankYou(DueNudgeTestCase):
	"""Thank-yous are queued and sent by due_nudge.settlement (see tests/test_settlement.py)."""

	def test_read_only_for_collections_roles(self):
		meta = frappe.get_meta("Collection Thank You")
		self.assertTrue(meta.in_create)
		for perm in meta.permissions:
			if perm.role in ("Collections Manager", "Collections Executive"):
				self.assertTrue(perm.read)
				self.assertFalse(perm.create or perm.write or perm.delete)
