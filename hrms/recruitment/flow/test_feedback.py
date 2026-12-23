import frappe
from frappe.flow import ToolContext
from frappe.utils import add_days, getdate

from hrms.hr.doctype.interview.test_interview import (
	create_interview_and_dependencies,
	create_interview_type,
)
from hrms.recruitment.flow.feedback import summarise_feedback
from hrms.tests.test_utils import create_job_applicant
from hrms.tests.utils import HRMSTestSuite, make_user

FIRST = "test_interviewer1@example.com"
SECOND = "test_interviewer2@example.com"


def give_feedback(interview, interviewer, python, js, submit=True):
	feedback = frappe.get_doc(
		{
			"doctype": "Interview Feedback",
			"interview": interview,
			"interviewer": interviewer,
			"result": "Cleared",
			"feedback": f"Feedback from {interviewer}",
			"skill_assessment": [{"skill": "Python", "rating": python}, {"skill": "JS", "rating": js}],
		}
	).insert()
	if submit:
		feedback.submit()
	return feedback


class TestSummariseFeedback(HRMSTestSuite):
	def setUp(self):
		self.hr_user = make_user("feedback_hr@example.com", "HR User")
		self.applicant = create_job_applicant(
			applicant_name="_Test Feedback Applicant", email_id="feedback_applicant@example.com"
		)
		self.interview = create_interview_and_dependencies(
			self.applicant.name, scheduled_on=add_days(getdate(), -1)
		)
		give_feedback(self.interview.name, FIRST, python=0.8, js=0.4)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def summarise(self, user=None):
		user = user or self.hr_user
		frappe.set_user(user)
		return summarise_feedback(
			job_applicant=self.applicant.name,
			ctx=ToolContext(session_id="test", agent="hrms/Recruitment Assistant", user=user),
		)

	def test_ratings_are_in_stars_and_drafts_do_not_count(self):
		give_feedback(self.interview.name, SECOND, python=0.4, js=0.6, submit=False)

		[round_] = self.summarise()["rounds"]

		self.assertEqual(round_["submitted"][0]["ratings"], {"Python": 4.0, "JS": 2.0})
		self.assertEqual(len(round_["submitted"]), 1)
		[waiting] = round_["waiting_for"]
		self.assertEqual((waiting["user"], waiting["has_draft"]), (SECOND, True))
		self.assertTrue(round_["overdue"])
		self.assertFalse(any(skill["disagreement"] for skill in round_["skills"]))

	def test_a_gap_of_two_stars_is_a_disagreement(self):
		give_feedback(self.interview.name, SECOND, python=0.4, js=0.6)

		[round_] = self.summarise()["rounds"]

		skills = {row["skill"]: row for row in round_["skills"]}
		self.assertEqual(
			skills["Python"],
			{"skill": "Python", "average": 3.0, "low": 2.0, "high": 4.0, "disagreement": True},
		)
		self.assertFalse(skills["JS"]["disagreement"])
		self.assertEqual(round_["results"], {"Cleared": 2, "Rejected": 0})
		self.assertEqual(round_["waiting_for"], [])
		self.assertFalse(round_["overdue"])

	def test_an_interviewer_on_the_panel_can_see_it(self):
		self.assertTrue(self.summarise(user=SECOND)["rounds"])

	def test_an_interviewer_not_on_the_panel_cannot(self):
		with self.assertRaises(frappe.PermissionError):
			self.summarise(user=make_user("feedback_other@example.com", "Interviewer"))

	def test_an_interviewer_sees_only_the_rounds_they_sit_on(self):
		hr_round = create_interview_type("_Test HR Round", ["Communication"], [SECOND])
		frappe.get_doc(
			{
				"doctype": "Interview",
				"interview_type": hr_round.name,
				"job_applicant": self.applicant.name,
				"scheduled_on": add_days(getdate(), -1),
				"from_time": "11:00:00",
				"to_time": "11:30:00",
				"interview_details": [{"interviewer": SECOND}],
			}
		).insert()

		self.assertEqual(len(self.summarise()["rounds"]), 2)
		[only_round] = self.summarise(user=FIRST)["rounds"]
		self.assertEqual(only_round["interview"], self.interview.name)

	def test_interviewers_come_with_their_names(self):
		[round_] = self.summarise()["rounds"]

		self.assertEqual(
			round_["submitted"][0]["interviewer_name"], frappe.db.get_value("User", FIRST, "full_name")
		)
		self.assertTrue(all(row["name"] for row in round_["waiting_for"]))

	def test_an_employee_cannot(self):
		with self.assertRaises(frappe.PermissionError):
			self.summarise(user=make_user("feedback_employee@example.com", "Employee"))

	def test_a_cancelled_interview_is_left_out(self):
		frappe.db.set_value("Interview", self.interview.name, "status", "Cancelled")

		result = self.summarise()

		self.assertEqual(result["rounds"], [])
		self.assertEqual(result["note"], "No interviews yet.")
