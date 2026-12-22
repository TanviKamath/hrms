from typing import Any

from pydantic import BaseModel

import frappe
from frappe import _
from frappe.flow import Agent, ToolContext, tool
from frappe.utils import escape_html

RECRUITMENT_ASSISTANT = "Recruitment Assistant"
MAX_OCR_PAGES = 20
MAX_SCORE = 5

RECRUITMENT_INSTRUCTIONS = (
	"\n\nYou are the Recruitment Assistant of Frappe HR. Load the frappe-hrms-recruitment skill before any "
	"hiring request. Read a Job Applicant's resume with read_resume, never by another route. Save a "
	"screening only with save_screening, and only when the user asks to save it."
)


class MustHave(BaseModel):
	must_have: str
	met: bool
	evidence: str = ""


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


def screening_prompt(args: dict[str, Any]) -> str:
	job_applicant = args.get("job_applicant")
	lines = [
		_("Save the screening of {0}: {1} of {2}").format(job_applicant, args.get("score"), MAX_SCORE),
		_("Notes: {0}").format(args.get("reason")),
	]
	current = (
		frappe.db.get_value("Job Applicant", job_applicant, ["applicant_rating", "notes"], as_dict=True)
		if isinstance(job_applicant, str) and frappe.has_permission("Job Applicant", "read", job_applicant)
		else None
	)
	if current and (current.applicant_rating or current.notes):
		lines.append(
			_("Replaces: {0} of {1}. Notes: {2}").format(
				round((current.applicant_rating or 0) * MAX_SCORE), MAX_SCORE, current.notes or _("none")
			)
		)
	for row in args.get("must_haves") or []:
		status = _("met") if row.get("met") else _("not met")
		lines.append(f"- {row.get('must_have')}: {status}. {row.get('evidence') or ''}".rstrip())
	lines.extend(_("Flag: {0}").format(flag) for flag in args.get("flags") or [])
	lines.append(_("The status does not change."))
	return "\n".join(lines)


@tool(
	requires_confirmation=True,
	confirm_prompt=screening_prompt,
	display_template="Saving the screening of {{ job_applicant }}",
)
def save_screening(
	job_applicant: str,
	score: int,
	reason: str,
	must_haves: list[MustHave],
	flags: list[str] | None = None,
	*,
	ctx: ToolContext,
) -> dict:
	"""Save a screening of a Job Applicant you scored against the opening: `score` from 1 to 5 by the
	hiring policy, a one-line `reason` for Notes, one `must_haves` row per must-have of the opening (met
	or not, with the resume fact as `evidence`), and `flags` for HR such as a salary above the range. It
	sets Applicant Rating and Notes and adds the evidence as a comment. It never changes the status."""
	doc = frappe.get_doc("Job Applicant", job_applicant)
	doc.check_permission("write")

	reason = (reason or "").strip()
	validate_screening(score, reason, must_haves)

	doc.applicant_rating = score / MAX_SCORE
	doc.notes = reason
	doc.save()
	comment = doc.add_comment("Comment", screening_comment(score, reason, must_haves, flags or []))
	return {
		"applicant": doc.name,
		"score": score,
		"applicant_rating": doc.applicant_rating,
		"notes": doc.notes,
		"comment": comment.name,
		"status": doc.status,
	}


def validate_screening(score: int, reason: str, must_haves: list[MustHave]) -> None:
	if not 1 <= score <= MAX_SCORE:
		frappe.throw(
			_("Score must be from 1 to {0}, not {1}.").format(MAX_SCORE, score), title=_("Invalid Score")
		)

	notes_length = frappe.get_meta("Job Applicant").get_field("notes").length or 140
	if not reason or "\n" in reason or len(reason) > notes_length:
		frappe.throw(
			_("Reason must be one line of 1 to {0} characters, not {1}.").format(notes_length, len(reason)),
			title=_("Invalid Screening Reason"),
		)

	if not must_haves:
		frappe.throw(_("List every must-have of the opening."), title=_("Missing Must-Haves"))

	unproven = [row.must_have for row in must_haves if row.met and not row.evidence.strip()]
	if unproven:
		frappe.throw(
			_("A met must-have needs the resume fact that proves it: {0}.").format(", ".join(unproven)),
			title=_("Missing Evidence"),
		)


def screening_comment(score: int, reason: str, must_haves: list[MustHave], flags: list[str]) -> str:
	rows = "".join(
		f"<li><b>{escape_html(row.must_have)}</b>: {_('met') if row.met else _('not met')}. "
		f"{escape_html(row.evidence)}</li>"
		for row in must_haves
	)
	flag_rows = "".join(f"<li>{escape_html(flag)}</li>" for flag in flags)
	parts = [
		f"<p><b>{_('Screening')}</b>: {score} / {MAX_SCORE}. {escape_html(reason)}</p>",
		f"<ul>{rows}</ul>",
	]
	if flag_rows:
		parts.append(f"<p><b>{_('Flags for HR')}</b></p><ul>{flag_rows}</ul>")
	parts.append(f"<p><i>{_('Screened with the Recruitment Assistant.')}</i></p>")
	return "".join(parts)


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
			tools=[*BUILTIN_TOOLS, read_resume, save_screening],
			knowledge=knowledge,
			skills=["frappe-hrms-recruitment"],
			max_iterations=ASSISTANT_MAX_ITERATIONS,
		)
	]
