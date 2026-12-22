from datetime import date
from typing import Annotated

import frappe
from frappe import _
from frappe.flow import ToolContext, tool
from frappe.utils import add_days, date_diff, get_time, getdate, now_datetime

MAX_DAYS = 31
MAX_SLOTS = 20
MAX_INTERVIEWERS = 10
SLOT_STEP_MINUTES = 30


@tool(display_template="Finding interview slots for {{ interviewers }}")
def find_interview_slots(
	interviewers: Annotated[
		list[str], "The panel's users, by user ID or email. Pass the returned user IDs to schedule_interview."
	],
	from_date: Annotated[str, "The first day to search, as YYYY-MM-DD."],
	to_date: Annotated[str, f"The last day to search, as YYYY-MM-DD, at most {MAX_DAYS} days on."],
	duration_minutes: Annotated[int, "The interview's length in minutes."] = 60,
	day_start: Annotated[str, "The earliest start, as HH:MM, from the hiring policy."] = "09:00",
	day_end: Annotated[str, "The latest end, as HH:MM, from the hiring policy."] = "18:00",
	max_per_day: Annotated[
		int | None, "The most interviews one interviewer may have a day, from the hiring policy."
	] = None,
	*,
	ctx: ToolContext,
) -> dict:
	"""Find times when every interviewer on a panel is free: inside the working day, not on a holiday
	or approved leave, not overlapping their other interviews, and under their daily limit. It reads
	only; book a slot with schedule_interview."""
	frappe.has_permission("Interview", "create", throw=True)
	return SlotSearch(
		interviewers, from_date, to_date, duration_minutes, day_start, day_end, max_per_day
	).run()


def minutes(value) -> int:
	at = get_time(value)
	return at.hour * 60 + at.minute


def clock(total: int) -> str:
	return f"{total // 60:02d}:{total % 60:02d}"


class SlotSearch:
	def __init__(self, interviewers, from_date, to_date, duration_minutes, day_start, day_end, max_per_day):
		self.interviewers = self.resolve_users(interviewers)
		self.from_date = max(getdate(from_date), getdate())
		self.to_date = getdate(to_date)
		self.duration = duration_minutes
		self.day_start = minutes(day_start)
		self.day_end = minutes(day_end)
		self.max_per_day = max_per_day
		self.validate()
		self.employees = {
			user: frappe.db.get_value("Employee", {"user_id": user, "status": "Active"})
			for user in self.interviewers
		}

	@staticmethod
	def resolve_users(given: list[str]) -> list[str]:
		# a user's ID is their email only for users made before Frappe v17; links hold the ID
		if not given:
			frappe.throw(_("Name at least one interviewer."), title=_("No Interviewers"))
		if len(set(given)) > MAX_INTERVIEWERS:
			frappe.throw(
				_("A panel can have at most {0} interviewers.").format(MAX_INTERVIEWERS),
				title=_("Too Many Interviewers"),
			)
		users, unknown = set(), []
		for value in set(given):
			user = frappe.db.get_value("User", {"name": value, "enabled": 1}) or frappe.db.get_value(
				"User", {"email": value, "enabled": 1}
			)
			if user:
				users.add(user)
			else:
				unknown.append(value)
		if unknown:
			frappe.throw(
				_("These interviewers are not active users: {0}.").format(", ".join(sorted(unknown))),
				title=_("Unknown Interviewers"),
			)
		return sorted(users)

	def validate(self) -> None:
		if self.to_date < self.from_date or date_diff(self.to_date, self.from_date) >= MAX_DAYS:
			frappe.throw(
				_("Search from today on, and at most {0} days at a time.").format(MAX_DAYS),
				title=_("Invalid Date Range"),
			)
		if not 15 <= self.duration <= 8 * 60:
			frappe.throw(_("The interview must last 15 minutes to 8 hours."), title=_("Invalid Duration"))
		if self.day_start + self.duration > self.day_end:
			frappe.throw(
				_("The working day must be at least as long as the interview."),
				title=_("Invalid Working Hours"),
			)
		if self.max_per_day is not None and self.max_per_day < 1:
			frappe.throw(_("The daily limit must be at least 1."), title=_("Invalid Daily Limit"))

	def run(self) -> dict:
		busy = self.get_interviews()
		days_off = self.get_days_off()
		slots, blocked, more = [], [], False
		day = self.from_date
		while day <= self.to_date and not more:
			reasons = {**days_off.get(day, {}), **self.over_limit(busy, day)}
			if reasons:
				blocked.append({"date": str(day), "unavailable": reasons})
			else:
				for start in self.free_starts(busy, day):
					if len(slots) == MAX_SLOTS:
						more = True
						break
					slots.append(
						{"date": str(day), "from_time": clock(start), "to_time": clock(start + self.duration)}
					)
			day = add_days(day, 1)
		notes = ["Nothing is booked. Offer these times; book the chosen one with schedule_interview."]
		now = now_datetime()
		if self.from_date == now.date():
			notes.append(f"Today was searched from {now:%H:%M}: earlier times are past, not busy.")
		if more:
			notes.append(f"The list stops at {MAX_SLOTS} slots: later times may be free too.")
		emails = dict(
			frappe.get_all(
				"User", filters={"name": ["in", self.interviewers]}, fields=["name", "email"], as_list=True
			)
		)
		return {
			"interviewers": [{"user": user, "email": emails.get(user)} for user in self.interviewers],
			"slots": slots,
			"more_slots": more,
			"blocked_days": blocked,
			"no_employee_record": [user for user, employee in self.employees.items() if not employee],
			"note": " ".join(notes),
		}

	def get_interviews(self) -> dict[tuple[str, date], list[tuple[int, int]]]:
		interviews = {
			interview.name: interview
			for interview in frappe.get_all(
				"Interview",
				filters={
					"scheduled_on": ["between", [self.from_date, self.to_date]],
					"docstatus": ["<", 2],
					"status": ["!=", "Cancelled"],
				},
				fields=["name", "scheduled_on", "from_time", "to_time"],
			)
		}
		if not interviews:
			return {}

		busy = {}
		for row in frappe.get_all(
			"Interview Detail",
			filters={
				"parenttype": "Interview",
				"parent": ["in", list(interviews)],
				"interviewer": ["in", self.interviewers],
			},
			fields=["parent", "interviewer"],
		):
			interview = interviews[row.parent]
			busy.setdefault((row.interviewer, getdate(interview.scheduled_on)), []).append(
				(minutes(interview.from_time), minutes(interview.to_time))
			)
		return busy

	def get_days_off(self) -> dict[date, dict[str, str]]:
		from hrms.hr.utils import get_holidays_for_employee

		days_off = {}
		for user, employee in self.employees.items():
			if not employee:
				continue
			for holiday in get_holidays_for_employee(
				employee, self.from_date, self.to_date, raise_exception=False
			):
				days_off.setdefault(getdate(holiday.holiday_date), {})[user] = "holiday"
			for leave in frappe.get_all(
				"Leave Application",
				filters={
					"employee": employee,
					"status": "Approved",
					"docstatus": 1,
					"from_date": ["<=", self.to_date],
					"to_date": [">=", self.from_date],
				},
				fields=["from_date", "to_date"],
			):
				day = max(getdate(leave.from_date), self.from_date)
				while day <= min(getdate(leave.to_date), self.to_date):
					# the reason stays private: a colleague's leave shows only as unavailable
					days_off.setdefault(day, {}).setdefault(user, "unavailable")
					day = add_days(day, 1)
		return days_off

	def over_limit(self, busy, day: date) -> dict[str, str]:
		if self.max_per_day is None:
			return {}
		return {
			user: "daily limit"
			for user in self.interviewers
			if len(busy.get((user, day), [])) >= self.max_per_day
		}

	def free_starts(self, busy, day: date):
		now = now_datetime()
		earliest = now.hour * 60 + now.minute if day == now.date() else -1
		for start in range(self.day_start, self.day_end - self.duration + 1, SLOT_STEP_MINUTES):
			end = start + self.duration
			if start <= earliest:
				continue
			if any(
				start < taken_end and taken_start < end
				for user in self.interviewers
				for taken_start, taken_end in busy.get((user, day), [])
			):
				continue
			yield start
