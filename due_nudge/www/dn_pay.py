"""Pay page for a reminder: /dn-pay?t=<token>. Lists the reminder's invoices with their links."""

import frappe

from due_nudge import payments

no_cache = 1
sitemap = 0


def get_context(context):
	context.no_cache = 1
	context.show_sidebar = False
	form = frappe.form_dict
	context.pay = payments.page_context(form.get("t"), result=form.get("r"), invoice=form.get("i"))
	context.title = frappe._("Pay your invoices")
	# Never let a search engine or a shared proxy keep this page.
	context.metatags = {"robots": "noindex, nofollow"}
	return context
