from typing import Annotated

import frappe
from frappe import _
from frappe.flow import ToolContext, tool

MAX_OCR_PAGES = 20

ApplicantName = Annotated[str, "The Job Applicant's name, such as neha.kulkarni@example.com."]


@tool(display_template="Reading the resume of {{ job_applicant }}")
def read_resume(job_applicant: ApplicantName, *, ctx: ToolContext) -> dict:
	"""Return the text of a Job Applicant's resume file (PDF, DOCX, text or an image). HR can read any
	applicant's resume; an interviewer only the resume of an applicant whose interview they are on."""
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

	if not may_see_applicant(applicant.name, ctx.user):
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


def may_see_applicant(job_applicant: str, user: str) -> bool:
	# HR, or an interviewer on one of the applicant's interviews: who may see a resume or its feedback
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
