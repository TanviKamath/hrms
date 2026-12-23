from typing import Annotated, Any

from pydantic import BaseModel, Field

import frappe
from frappe import _
from frappe.flow import ToolContext, tool
from frappe.utils import escape_html

from hrms.recruitment.flow.resume import ApplicantName

MAX_SCORE = 5


class MustHave(BaseModel):
	must_have: str = Field(description="The must-have, worded as the opening or the hiring policy words it.")
	met: bool = Field(description="Whether the resume proves it.")
	evidence: str = Field("", description="The resume fact that proves it. Required when met.")


def screening_prompt(args: dict[str, Any]) -> str:
	# a prompt that raises breaks the approval card, so every argument is checked before use
	job_applicant = args.get("job_applicant")
	must_haves = args.get("must_haves") if isinstance(args.get("must_haves"), list) else []
	flags = args.get("flags") if isinstance(args.get("flags"), list) else []

	lines = [
		_("Save the screening of {0}: {1} of {2}").format(job_applicant, args.get("score"), MAX_SCORE),
		_("Notes: {0}").format(args.get("reason")),
	]
	if current := current_screening(job_applicant):
		lines.append(
			_("Replaces: {0} of {1}. Notes: {2}").format(
				round((current.applicant_rating or 0) * MAX_SCORE), MAX_SCORE, current.notes or _("none")
			)
		)
	for row in must_haves:
		if not isinstance(row, dict):
			continue
		status = _("met") if row.get("met") else _("not met")
		lines.append(f"- {row.get('must_have')}: {status}. {row.get('evidence') or ''}".rstrip())
	lines.extend(_("Flag: {0}").format(flag) for flag in flags)
	lines.append(_("The status does not change."))
	return "\n".join(lines)


def current_screening(job_applicant: Any) -> frappe._dict | None:
	if not (
		isinstance(job_applicant, str)
		and frappe.db.exists("Job Applicant", job_applicant)
		and frappe.has_permission("Job Applicant", "read", job_applicant)
	):
		return None
	current = frappe.db.get_value("Job Applicant", job_applicant, ["applicant_rating", "notes"], as_dict=True)
	return current if current.applicant_rating or current.notes else None


@tool(
	requires_confirmation=True,
	confirm_prompt=screening_prompt,
	display_template="Saving the screening of {{ job_applicant }}",
)
def save_screening(
	job_applicant: ApplicantName,
	score: Annotated[int, "1 to 5, by the hiring policy's scale."],
	reason: Annotated[str, "One line for Notes, at most 140 characters."],
	must_haves: Annotated[list[MustHave], "One row for each must-have of the opening."],
	flags: Annotated[
		list[str] | None, "Points for HR that do not lower the score, such as a salary above the range."
	] = None,
	*,
	ctx: ToolContext,
) -> dict:
	"""Save a screening you scored against the opening: Applicant Rating, Notes, and the evidence for
	each must-have as a comment. It never changes the status."""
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
		"note": "The status is unchanged: shortlisting and rejecting are HR's decisions.",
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
