import frappe
from frappe import _
from frappe.flow import ToolContext, tool
from frappe.utils import flt, getdate

from hrms.recruitment.flow.resume import ApplicantName, may_see_applicant

STARS = 5
DISAGREEMENT_STARS = 2


@tool(display_template="Summarising the interview feedback for {{ job_applicant }}")
def summarise_feedback(job_applicant: ApplicantName, *, ctx: ToolContext) -> dict:
	"""All interview feedback for a Job Applicant, round by round: each interviewer's ratings in stars,
	result and comment; each skill's average and the skills where interviewers differ by 2 stars or more;
	and who has not submitted yet. Only submitted feedback counts: drafts are listed apart. HR sees every
	round; an interviewer only the rounds they sit on."""
	if not frappe.db.exists("Job Applicant", job_applicant):
		frappe.throw(
			_("Job Applicant {0} not found.").format(job_applicant), title=_("Job Applicant Not Found")
		)
	if not may_see_applicant(job_applicant, ctx.user):
		frappe.throw(
			_("You cannot see the feedback for {0}: only HR and the applicant's interviewers can.").format(
				job_applicant
			),
			frappe.PermissionError,
			title=_("Feedback Not Permitted"),
		)

	interviews = frappe.get_all(
		"Interview",
		filters={"job_applicant": job_applicant, "docstatus": ["<", 2], "status": ["!=", "Cancelled"]},
		fields=["name", "interview_type", "scheduled_on", "status"],
		order_by="scheduled_on asc, from_time asc",
	)
	# another round's feedback can hold what stays with HR, such as the HR Round's salary talk
	is_hr = frappe.has_permission("Job Applicant", "read", job_applicant, user=ctx.user)
	rounds = []
	for interview in interviews:
		panel, feedback, ratings = load_round(interview.name)
		if is_hr or ctx.user in panel:
			rounds.append(summarise_round(interview, panel, feedback, ratings))
	add_names(rounds)
	return {
		"applicant": job_applicant,
		"rounds": rounds,
		"note": "Ratings are stars out of 5. Only submitted feedback counts; a draft can still change."
		if rounds
		else "No interviews yet.",
	}


def load_round(interview: str):
	panel = frappe.get_all(
		"Interview Detail",
		filters={"parenttype": "Interview", "parent": interview},
		pluck="interviewer",
		order_by="idx",
	)
	feedback = frappe.get_all(
		"Interview Feedback",
		filters={"interview": interview, "docstatus": ["<", 2]},
		fields=["name", "interviewer", "result", "feedback", "docstatus"],
		order_by="creation",
	)
	ratings = frappe.get_all(
		"Skill Assessment",
		filters={
			"parenttype": "Interview Feedback",
			"parent": ["in", [row.name for row in feedback] or [""]],
		},
		fields=["parent", "skill", "rating"],
		order_by="idx",
	)
	return panel, feedback, ratings


def summarise_round(interview, panel, feedback, ratings) -> dict:
	stars = {}
	for row in ratings:
		stars.setdefault(row.parent, {})[row.skill] = round(flt(row.rating) * STARS, 1)

	submitted = [row for row in feedback if row.docstatus == 1]
	drafts = {row.interviewer for row in feedback if row.docstatus == 0}
	done = {row.interviewer for row in submitted}
	waiting = [{"user": user, "has_draft": user in drafts} for user in panel if user not in done]

	return {
		"interview": interview.name,
		"interview_type": interview.interview_type,
		"scheduled_on": str(interview.scheduled_on),
		"status": interview.status,
		"submitted": [
			{
				"interviewer": row.interviewer,
				"result": row.result,
				"ratings": stars.get(row.name, {}),
				"comment": row.feedback,
			}
			for row in submitted
		],
		"skills": skill_spread([stars.get(row.name, {}) for row in submitted]),
		"results": {
			result: sum(1 for row in submitted if row.result == result) for result in ("Cleared", "Rejected")
		},
		"waiting_for": waiting,
		"overdue": bool(waiting) and getdate(interview.scheduled_on) < getdate(),
	}


def add_names(rounds: list[dict]) -> None:
	# new users have random IDs since Frappe v17, so an ID alone does not say who it is
	users = {row["interviewer"] for round_ in rounds for row in round_["submitted"]}
	users |= {row["user"] for round_ in rounds for row in round_["waiting_for"]}
	names = dict(
		frappe.get_all(
			"User", filters={"name": ["in", list(users) or [""]]}, fields=["name", "full_name"], as_list=True
		)
	)
	for round_ in rounds:
		for row in round_["submitted"]:
			row["interviewer_name"] = names.get(row["interviewer"])
		for row in round_["waiting_for"]:
			row["name"] = names.get(row["user"])


def skill_spread(per_interviewer: list[dict]) -> list[dict]:
	by_skill = {}
	for ratings in per_interviewer:
		for skill, value in ratings.items():
			by_skill.setdefault(skill, []).append(value)
	return [
		{
			"skill": skill,
			"average": round(sum(values) / len(values), 1),
			"low": min(values),
			"high": max(values),
			"disagreement": max(values) - min(values) >= DISAGREEMENT_STARS,
		}
		for skill, values in by_skill.items()
	]
