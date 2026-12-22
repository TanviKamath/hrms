import frappe
from frappe import _
from frappe.flow import Agent, ToolContext, tool

RECRUITMENT_ASSISTANT = "Recruitment Assistant"
MAX_OCR_PAGES = 20

RECRUITMENT_INSTRUCTIONS = (
	"\n\nYou are the Recruitment Assistant of Frappe HR. Load the frappe-hrms-recruitment skill before any "
	"hiring request. Read a Job Applicant's resume with read_resume, never by another route."
)


@tool(display_template="Reading the resume of {{ job_applicant }}")
def read_resume(job_applicant: str, *, ctx: ToolContext) -> dict:
	"""Return the text of a Job Applicant's resume file (PDF, DOCX, text or an image), by the
	Job Applicant's name, such as neha.kulkarni@example.com. HR can read any applicant's resume;
	an interviewer only the resume of an applicant whose interview they are on."""
	applicant = frappe.db.get_value(
		"Job Applicant",
		job_applicant,
		["name", "applicant_name", "resume_attachment", "resume_link"],
		as_dict=True,
	)
	if not applicant:
		frappe.throw(
			_("Job Applicant {0} not found.").format(job_applicant), title=_("Job Applicant Not Found")
		)

	if not can_read_resume(applicant.name, ctx.user):
		frappe.throw(
			_(
				"You cannot read the resume of {0}: only applicants you may open, or whose interview you are on."
			).format(applicant.name),
			frappe.PermissionError,
			title=_("Resume Not Permitted"),
		)

	if not applicant.resume_attachment or applicant.resume_attachment.startswith(("http://", "https://")):
		return {
			"applicant": applicant.name,
			"applicant_name": applicant.applicant_name,
			"text": None,
			"resume_link": applicant.resume_link or applicant.resume_attachment,
		}

	file_doc = get_resume_file(applicant.name, applicant.resume_attachment)
	from frappe.flow.knowledge.extract import extract_file

	return {
		"applicant": applicant.name,
		"applicant_name": applicant.applicant_name,
		"file_name": file_doc.file_name,
		"text": extract_file(file_doc, max_ocr_pages=MAX_OCR_PAGES),
	}


def can_read_resume(job_applicant: str, user: str) -> bool:
	if frappe.has_permission("Job Applicant", "read", job_applicant, user=user):
		return True

	interviews = frappe.get_all(
		"Interview", filters={"job_applicant": job_applicant, "docstatus": ["<", 2]}, pluck="name"
	)
	return bool(interviews) and bool(
		frappe.db.exists(
			"Interview Detail",
			{"parenttype": "Interview", "parent": ["in", interviews], "interviewer": user},
		)
	)


def get_resume_file(job_applicant: str, file_url: str):
	name = frappe.db.get_value(
		"File",
		{"file_url": file_url, "attached_to_doctype": "Job Applicant", "attached_to_name": job_applicant},
	)
	if not name:
		frappe.throw(
			_("No file {0} is attached to Job Applicant {1}.").format(file_url, job_applicant),
			title=_("Resume File Missing"),
		)
	return frappe.get_doc("File", name)


def agents() -> list[Agent]:
	from frappe.flow.assistant.assistant import (
		ASSISTANT_AGENT_NAME,
		ASSISTANT_INSTRUCTIONS,
		ASSISTANT_MAX_ITERATIONS,
	)
	from frappe.flow.knowledge import Knowledge
	from frappe.flow.tools.builtins import BUILTIN_TOOLS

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
			tools=[*BUILTIN_TOOLS, read_resume],
			knowledge=knowledge,
			skills=["frappe-hrms-recruitment"],
			max_iterations=ASSISTANT_MAX_ITERATIONS,
		)
	]
