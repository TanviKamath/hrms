import frappe
from frappe import _

RECRUITMENT_ASSISTANT = "Recruitment Assistant"

RECRUITMENT_INSTRUCTIONS = (
	"\n\nYou are the Recruitment Assistant of Frappe HR. Load the frappe-hrms-recruitment skill before any "
	"hiring request. Read a Job Applicant's resume with read_resume, never by another route. Save a "
	"screening only with save_screening, and only when the user asks to save it."
)


def get_agents() -> list:
	# Flow is imported here, so a site without it still loads HRMS
	from frappe.flow import Agent
	from frappe.flow.assistant.assistant import (
		ASSISTANT_AGENT_NAME,
		ASSISTANT_INSTRUCTIONS,
		ASSISTANT_MAX_ITERATIONS,
	)
	from frappe.flow.knowledge import Knowledge
	from frappe.flow.tools.builtins import BUILTIN_TOOLS

	from hrms.recruitment.flow.resume import read_resume
	from hrms.recruitment.flow.screening import save_screening

	model = frappe.db.get_value("Flow Agent", ASSISTANT_AGENT_NAME, "model") or frappe.db.get_value(
		"Flow Model", {"enabled": 1}, "name"
	)
	if not model:
		return []

	# a code agent's knowledge is locked, so it shares what the site gave the built-in assistant
	knowledge = [
		Knowledge(kb)
		for kb in frappe.get_all(
			"Flow Agent Knowledge Base",
			filters={"parent": ASSISTANT_AGENT_NAME, "parenttype": "Flow Agent"},
			pluck="knowledge_base",
		)
	]
	return [
		Agent(
			name=RECRUITMENT_ASSISTANT,
			model=model,
			description=_("Screens applicants, schedules interviews and summarises feedback in Frappe HR."),
			instructions=ASSISTANT_INSTRUCTIONS + RECRUITMENT_INSTRUCTIONS,
			tools=[*BUILTIN_TOOLS, read_resume, save_screening],
			knowledge=knowledge,
			skills=["frappe-hrms-recruitment"],
			max_iterations=ASSISTANT_MAX_ITERATIONS,
		)
	]
