import json

import frappe
from frappe.flow import ToolContext
from frappe.utils import add_days, getdate

from erpnext.setup.doctype.employee.test_employee import make_employee

from hrms.hr.doctype.interview.test_interview import create_interview_and_dependencies
from hrms.recruitment.flow.interviews import find_interview_slots
from hrms.tests.test_utils import create_job_applicant
from hrms.tests.utils import HRMSTestSuite, make_user

PANEL = "test_interviewer1@example.com"
OTHER = "test_interviewer2@example.com"


def next_weekday(weekday: int, after_days: int = 7):
	day = add_days(getdate(), after_days)
	return add_days(day, (weekday - day.weekday()) % 7)


class TestFindInterviewSlots(HRMSTestSuite):
	def setUp(self):
		self.monday = next_weekday(0)
		self.hr_user = make_user("slots_hr@example.com", "HR User")
		self.applicant = create_job_applicant(
			applicant_name="_Test Slots Applicant", email_id="slots_applicant@example.com"
		)
		create_interview_and_dependencies(
			self.applicant.name, scheduled_on=self.monday, from_time="14:00:00", to_time="15:00:00"
		)
		self.employee = make_employee(PANEL, company="_Test Company")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def find(self, user=None, **overrides):
		user = user or self.hr_user
		frappe.set_user(user)
		args = {
			"interviewers": [PANEL],
			"from_date": str(self.monday),
			"to_date": str(self.monday),
			"duration_minutes": 60,
			"day_start": "10:30",
			"day_end": "18:00",
			**overrides,
		}
		return find_interview_slots(
			**args, ctx=ToolContext(session_id="test", agent="hrms/Recruitment Assistant", user=user)
		)

	def starts(self, result, day):
		return [slot["from_time"] for slot in result["slots"] if slot["date"] == str(day)]

	def test_slots_fit_the_working_day_and_skip_an_existing_interview(self):
		starts = self.starts(self.find(), self.monday)

		self.assertEqual(starts[0], "10:30")
		self.assertEqual(starts[-1], "17:00")
		for clash in ("13:30", "14:00", "14:30"):
			self.assertNotIn(clash, starts)
		self.assertIn("13:00", starts)
		self.assertIn("15:00", starts)

	def test_a_slot_is_free_for_every_interviewer(self):
		make_employee(OTHER, company="_Test Company")
		other_applicant = create_job_applicant(
			applicant_name="_Test Slots Other", email_id="slots_other@example.com"
		)
		interview = create_interview_and_dependencies(
			other_applicant.name,
			scheduled_on=self.monday,
			from_time="11:00:00",
			to_time="12:00:00",
			save=False,
		)
		interview.set("interview_details", [{"interviewer": OTHER}])
		interview.save()

		starts = self.starts(self.find(interviewers=[PANEL, OTHER]), self.monday)

		self.assertNotIn("11:00", starts)
		self.assertNotIn("14:00", starts)
		self.assertIn("12:00", starts)

	def test_a_holiday_blocks_the_day(self):
		sunday = add_days(self.monday, 6)
		holidays = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "_Test Slots Holidays",
				"from_date": self.monday,
				"to_date": add_days(self.monday, 13),
				"weekly_off": "Sunday",
			}
		)
		holidays.get_weekly_off_dates()
		holidays.insert()
		frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": self.employee,
				"holiday_list": holidays.name,
				"from_date": self.monday,
			}
		).submit()

		result = self.find(from_date=str(sunday), to_date=str(sunday))

		self.assertEqual(result["slots"], [])
		self.assertEqual(result["blocked_days"], [{"date": str(sunday), "unavailable": {PANEL: "holiday"}}])

	def test_approved_leave_shows_only_as_unavailable(self):
		frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": "_Test Leave Type",
				"from_date": self.monday,
				"to_date": self.monday,
				"posting_date": getdate(),
				"company": "_Test Company",
				"status": "Approved",
				"docstatus": 1,
			}
		).db_insert()

		result = self.find()

		self.assertEqual(result["slots"], [])
		self.assertEqual(result["blocked_days"][0]["unavailable"], {PANEL: "unavailable"})
		self.assertNotIn("leave", json.dumps(result["blocked_days"]).lower())

	def test_the_daily_limit_blocks_the_day(self):
		result = self.find(max_per_day=1)

		self.assertEqual(result["slots"], [])
		self.assertEqual(result["blocked_days"][0]["unavailable"], {PANEL: "daily limit"})

	def test_past_days_are_skipped(self):
		result = self.find(from_date=str(add_days(getdate(), -3)), to_date=str(add_days(getdate(), 1)))

		self.assertTrue(all(getdate(slot["date"]) >= getdate() for slot in result["slots"]))

	def test_the_note_says_earlier_times_today_are_past(self):
		today = str(getdate())

		result = self.find(from_date=today, to_date=today)

		self.assertIn("earlier times are past, not busy", result["note"])

	def test_the_note_says_a_cut_list_is_not_the_end(self):
		result = self.find(to_date=str(add_days(self.monday, 4)))

		self.assertTrue(result["more_slots"])
		self.assertEqual(len(result["slots"]), 20)
		self.assertIn("later times may be free too", result["note"])

	def test_a_user_with_a_random_id_can_be_named_by_email(self):
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": "slots_random_id@example.com",
				"first_name": "Random",
				"send_welcome_email": 0,
				"roles": [{"role": "Interviewer"}],
			}
		)
		user.flags.random_id = True
		user.insert()
		self.assertNotEqual(user.name, user.email)
		other_applicant = create_job_applicant(
			applicant_name="_Test Slots Random", email_id="slots_random_applicant@example.com"
		)
		interview = create_interview_and_dependencies(
			other_applicant.name,
			scheduled_on=self.monday,
			from_time="11:00:00",
			to_time="12:00:00",
			save=False,
		)
		interview.set("interview_details", [{"interviewer": user.name}])
		interview.save()

		result = self.find(interviewers=["slots_random_id@example.com"])

		self.assertEqual(
			result["interviewers"], [{"user": user.name, "email": "slots_random_id@example.com"}]
		)
		self.assertNotIn("11:00", self.starts(result, self.monday))

	def test_refuses_more_than_10_interviewers(self):
		with self.assertRaises(frappe.ValidationError):
			self.find(interviewers=[f"panel{n}@example.com" for n in range(11)])

	def test_refuses_more_than_31_days(self):
		with self.assertRaises(frappe.ValidationError):
			self.find(to_date=str(add_days(self.monday, 31)))

	def test_refuses_an_unknown_interviewer(self):
		with self.assertRaises(frappe.ValidationError):
			self.find(interviewers=["nobody@example.com"])

	def test_interviewer_can_search_but_an_employee_cannot(self):
		self.assertTrue(self.find(user=OTHER)["slots"])

		with self.assertRaises(frappe.PermissionError):
			self.find(user=make_user("slots_employee@example.com", "Employee"))
