"""Overlapping jobs (review To-Do 10 and 16), run for real in threads.

Each thread has its own database connection, so the data these tests use must be
committed: unlike the other tests, these commit and clean up after themselves.
They touch only their own records ("_DN Conc" customers and rules): scans are
limited to those customers and rules. Barriers and events force the interleavings
the review described, and every scenario runs REPEAT times.
"""

import threading
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from due_nudge import aging, drafts, guards, reminders, rules, sending
from due_nudge.constants import APPROVED, DRAFT, EXPIRED, SENT
from due_nudge.setup.install import setup as due_nudge_setup
from due_nudge.tests.utils import NOON, clear_caches, ensure_item, make_customer, make_invoice, make_rule

REPEAT = 5
PREFIX = "_DN Conc"
SETTINGS = {
	"enabled": 1,
	"kill_switch": 0,
	"dry_run": 1,
	"default_mode": "Manual",
	"email_enabled": 1,
	"quiet_hours_start": None,
	"quiet_hours_end": None,
	"holiday_list": None,
	"daily_cap_per_customer": 1,
	"high_value_threshold": 0,
	"minimum_outstanding": 0,
}
RESTORE = (*SETTINGS, "last_run", "last_scan_on")


def run_threads(*fns):
	"""Run each function in its own thread with its own connection; commit on success.

	Returns each function's result, or the exception it raised.
	"""
	site, sites_path = frappe.local.site, frappe.local.sites_path
	results: dict[int, object] = {}

	def target(i, fn):
		try:
			frappe.init(site=site, sites_path=sites_path)
			frappe.connect()
			frappe.set_user("Administrator")
			results[i] = fn()
			frappe.db.commit()
		except Exception as e:
			results[i] = e
			try:
				frappe.db.rollback()
			except Exception:
				pass
		finally:
			frappe.destroy()

	threads = [threading.Thread(target=target, args=(i, fn)) for i, fn in enumerate(fns)]
	for t in threads:
		t.start()
	for t in threads:
		t.join(90)
	return [results.get(i) for i in range(len(fns))]


def at_barrier(barrier, fn):
	"""Wrap fn so each caller waits for the others after it returns."""

	def wrapped(*args, **kwargs):
		out = fn(*args, **kwargs)
		try:
			barrier.wait()
		except threading.BrokenBarrierError:
			pass
		return out

	return wrapped


class TestConcurrency(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		due_nudge_setup()
		ensure_item()
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self.saved = {k: frappe.db.get_single_value("Collection Settings", k, cache=False) for k in RESTORE}
		self.runs_before = set(frappe.get_all("Collection Run", pluck="name"))
		self.customers: list[str] = []
		self.rules: list[str] = []
		frappe.db.set_single_value("Collection Settings", SETTINGS)
		frappe.db.commit()
		clear_caches()
		real_fetch, real_rules = aging.fetch_open_lines, rules.get_enabled_rules
		patches = [
			patch.object(
				aging,
				"fetch_open_lines",
				lambda as_of, lookahead_days=0: [
					line for line in real_fetch(as_of, lookahead_days) if line["customer"] in self.customers
				],
			),
			patch.object(
				rules,
				"get_enabled_rules",
				lambda channel="Email": [r for r in real_rules(channel) if r.name in self.rules],
			),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		self.cleanup()
		frappe.db.set_single_value("Collection Settings", self.saved)
		frappe.db.commit()
		clear_caches()

	def cleanup(self):
		if self.customers:
			names = frappe.get_all(
				"Collection Draft", filters={"customer": ["in", self.customers]}, pluck="name"
			)
			if names:
				# Sent drafts cannot be deleted through the app (To-Do 8): remove test rows directly.
				frappe.db.delete("Collection Draft Invoice", {"parent": ["in", names]})
				frappe.db.delete(
					"Comment", {"reference_doctype": "Collection Draft", "reference_name": ["in", names]}
				)
				frappe.db.delete("Version", {"ref_doctype": "Collection Draft", "docname": ["in", names]})
				frappe.db.delete("Collection Draft", {"name": ["in", names]})
			frappe.db.delete("Collection Reminder", {"customer": ["in", self.customers]})
			for si in frappe.get_all(
				"Sales Invoice", filters={"customer": ["in", self.customers]}, fields=["name", "docstatus"]
			):
				if si.docstatus == 1:
					frappe.get_doc("Sales Invoice", si.name).cancel()
				frappe.delete_doc("Sales Invoice", si.name, force=1, ignore_permissions=True)
			for customer in self.customers:
				for contact in frappe.get_all(
					"Dynamic Link",
					filters={"link_doctype": "Customer", "link_name": customer, "parenttype": "Contact"},
					pluck="parent",
				):
					frappe.delete_doc("Contact", contact, force=1, ignore_permissions=True)
				frappe.delete_doc("Customer", customer, force=1, ignore_permissions=True)
		for rule in self.rules:
			frappe.delete_doc("Collection Rule", rule, force=1, ignore_permissions=True)
		for run in set(frappe.get_all("Collection Run", pluck="name")) - self.runs_before:
			frappe.delete_doc("Collection Run", run, force=1, ignore_permissions=True)

	# ------------------------------------------------------------------ helpers

	def customer(self, days_overdue=10):
		c = make_customer(f"{PREFIX} {frappe.generate_hash(length=6)}")
		self.customers.append(c)
		make_invoice(c, 1000, days_overdue=days_overdue)
		return c

	def rule(self, offset):
		# Unusual priority: the dev site may have its own rules at the same offset.
		self.rules.append(
			make_rule(f"{PREFIX} {offset} {frappe.generate_hash(length=4)}", offset, priority=987)
		)

	def approved_drafts(self, c, count):
		"""`count` Approved drafts for one customer: one from the scan, the rest copies."""
		aging.run_scan(triggered_by="Manual")
		(first,) = frappe.get_all("Collection Draft", filters={"customer": c}, pluck="name")
		names = [first]
		for _ in range(count - 1):
			copy = frappe.copy_doc(frappe.get_doc("Collection Draft", first))
			copy.status = DRAFT
			copy.flags.ignore_permissions = True
			copy.insert()
			names.append(copy.name)
		for name in names:
			drafts.set_system_status(name, APPROVED, "concurrency test")
		frappe.db.commit()
		return names

	def statuses(self, c):
		frappe.db.commit()  # new snapshot: see what the threads committed
		return frappe.get_all(
			"Collection Draft", filters={"customer": c}, fields=["name", "status"], order_by="creation asc"
		)

	# ------------------------------------------------------------------ scenarios

	def test_two_scans_at_once_create_one_draft(self):
		self.rule(7)
		for _ in range(REPEAT):
			c = self.customer()
			frappe.db.commit()
			barrier = threading.Barrier(2, timeout=10)
			# Both scans have read the reminder records before either writes.
			with patch.object(reminders, "blocking_index", at_barrier(barrier, reminders.blocking_index)):
				results = run_threads(
					lambda: aging.run_scan(triggered_by="Manual"),
					lambda: aging.run_scan(triggered_by="Manual"),
				)
			for r in results:
				self.assertNotIsInstance(r, Exception, r)
			self.assertEqual(len(self.statuses(c)), 1, "two overlapping scans drafted the same reminder")
			self.assertEqual(
				frappe.db.count("Collection Reminder", {"customer": c, "dedupe_key": ["is", "set"]}), 1
			)

	def test_two_sends_at_once_respect_daily_cap(self):
		self.rule(7)
		for _ in range(REPEAT):
			c = self.customer()
			first, second = self.approved_drafts(c, 2)
			barrier = threading.Barrier(2, timeout=10)
			# Both sends reach the cap check together.
			with patch.object(
				guards, "customer_contact_block", at_barrier(barrier, guards.customer_contact_block)
			):
				results = run_threads(
					lambda: sending.send_draft(first, now=NOON).outcome,
					lambda: sending.send_draft(second, now=NOON).outcome,
				)
			self.assertEqual(
				sorted(map(str, results)),
				sorted([sending.OUTCOME_DEFERRED, sending.OUTCOME_DRY_RUN]),
				"daily cap of 1 let two messages through",
			)
			self.assertEqual([d.status for d in self.statuses(c)].count(SENT), 1)

	def test_scan_never_expires_a_draft_sent_meanwhile(self):
		self.rule(7)
		self.rule(15)
		for _ in range(REPEAT):
			c = self.customer(days_overdue=20)
			aging.run_scan(as_of=add_days(nowdate(), -10), triggered_by="Manual")  # stage 7
			(name,) = frappe.get_all("Collection Draft", filters={"customer": c}, pluck="name")
			drafts.set_system_status(name, APPROVED, "concurrency test")
			frappe.db.commit()

			scan_read, sent = threading.Event(), threading.Event()
			real_supersede = drafts.supersede_open_drafts

			def paused_supersede(*args, **kwargs):
				scan_read.set()  # the scan has seen the draft as Approved
				sent.wait(15)
				return real_supersede(*args, **kwargs)

			def send():
				scan_read.wait(15)
				outcome = sending.send_draft(name, now=NOON).outcome
				frappe.db.commit()
				sent.set()
				return outcome

			with patch.object(drafts, "supersede_open_drafts", paused_supersede):
				scan, outcome = run_threads(lambda: aging.run_scan(triggered_by="Manual"), send)
			self.assertNotIsInstance(scan, Exception, scan)
			self.assertEqual(outcome, sending.OUTCOME_DRY_RUN)
			status = {d.name: d.status for d in self.statuses(c)}
			self.assertEqual(status[name], SENT, "the scan expired a draft that was sent meanwhile")
			self.assertNotIn(EXPIRED, status.values())

	def test_scan_does_not_hold_the_draft_numbering_lock(self):
		self.rule(7)
		# A committed draft to copy: the copy takes the next number in the same series.
		seed = self.customer()
		aging.run_scan(triggered_by="Manual")
		(seed_draft,) = frappe.get_all("Collection Draft", filters={"customer": seed}, pluck="name")
		frappe.db.commit()
		for _ in range(REPEAT):
			first = self.customer(days_overdue=20)  # processed first: older due date
			second = self.customer(days_overdue=10)
			frappe.db.commit()
			between, done = threading.Event(), threading.Event()
			real_process = aging._process_customer

			def paused_process(a, *args, **kwargs):
				if a.customer == second:
					between.set()  # first customer done, scan still running
					done.wait(20)
				return real_process(a, *args, **kwargs)

			def other_save():
				try:
					between.wait(20)
					frappe.db.sql("set session innodb_lock_wait_timeout = 3")
					copy = frappe.copy_doc(frappe.get_doc("Collection Draft", seed_draft))
					copy.status = DRAFT
					copy.flags.ignore_permissions = True
					copy.insert()
					return copy.name
				finally:
					done.set()

			with patch.object(aging, "_process_customer", paused_process):
				scan, saved = run_threads(lambda: aging.run_scan(triggered_by="Manual"), other_save)
			self.assertNotIsInstance(scan, Exception, scan)
			self.assertNotIsInstance(saved, Exception, f"a draft could not be saved during a scan: {saved}")
			self.assertEqual(len(self.statuses(first)), 1)
			self.assertEqual(len(self.statuses(second)), 1)
