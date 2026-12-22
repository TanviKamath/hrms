import frappe
from frappe.flow import ToolContext

from hrms.hr.doctype.interview.test_interview import create_interview_and_dependencies
from hrms.recruitment.flow import read_resume, save_screening, screening_prompt
from hrms.tests.test_utils import create_job_applicant
from hrms.tests.utils import HRMSTestSuite, make_user

RESUME_TEXT = "Backend developer with 4 years of Python, FastAPI and PostgreSQL."
MUST_HAVES = [
	{"must_have": "3+ years of Python backend", "met": True, "evidence": "4 years of Python and FastAPI"},
	{"must_have": "Strong SQL", "met": True, "evidence": "PostgreSQL query tuning"},
	{"must_have": "REST APIs", "met": False, "evidence": ""},
]


class TestSaveScreening(HRMSTestSuite):
	def setUp(self):
		self.applicant = create_job_applicant(
			applicant_name="_Test Screening Applicant", email_id="screening_applicant@example.com"
		)
		self.hr_user = make_user("screening_hr@example.com", "HR User")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def save_as(self, user, **overrides):
		frappe.set_user(user)
		args = {
			"job_applicant": self.applicant.name,
			"score": 4,
			"reason": "4 yrs Python and PostgreSQL; REST APIs not shown.",
			"must_haves": MUST_HAVES,
			"flags": ["Expected salary above the range"],
			**overrides,
		}
		return save_screening(
			**args, ctx=ToolContext(session_id="test", agent="hrms/Recruitment Assistant", user=user)
		)

	def test_saves_rating_notes_and_evidence_without_changing_status(self):
		result = self.save_as(self.hr_user)

		applicant = frappe.get_doc("Job Applicant", self.applicant.name)
		self.assertEqual(applicant.applicant_rating, 0.8)
		self.assertEqual(applicant.notes, "4 yrs Python and PostgreSQL; REST APIs not shown.")
		self.assertEqual(applicant.status, "Open")
		comment = frappe.db.get_value("Comment", result["comment"], "content")
		self.assertIn("PostgreSQL query tuning", comment)
		self.assertIn("Expected salary above the range", comment)

	def test_comment_escapes_applicant_written_text(self):
		result = self.save_as(self.hr_user, flags=["<script>alert(1)</script>"])

		comment = frappe.db.get_value("Comment", result["comment"], "content")
		self.assertNotIn("<script>", comment)
		self.assertIn("&lt;script&gt;", comment)

	def test_interviewer_cannot_save(self):
		with self.assertRaises(frappe.PermissionError):
			self.save_as(make_user("screening_interviewer@example.com", "Interviewer"))

	def test_refuses_score_out_of_range(self):
		with self.assertRaises(frappe.ValidationError):
			self.save_as(self.hr_user, score=6)

	def test_refuses_reason_longer_than_notes(self):
		with self.assertRaises(frappe.ValidationError):
			self.save_as(self.hr_user, reason="x" * 141)

	def test_keeps_a_status_other_than_open(self):
		self.applicant.db_set("status", "Hold")

		self.save_as(self.hr_user)

		self.assertEqual(frappe.db.get_value("Job Applicant", self.applicant.name, "status"), "Hold")

	def test_refuses_reason_on_two_lines(self):
		with self.assertRaises(frappe.ValidationError):
			self.save_as(self.hr_user, reason="Strong Python.\nWeak SQL.")

	def test_approval_card_shows_what_it_replaces(self):
		interviewer = make_user("screening_interviewer@example.com", "Interviewer")
		self.applicant.db_set({"applicant_rating": 0.6, "notes": "HR's own note"})
		args = {
			"job_applicant": self.applicant.name,
			"score": 4,
			"reason": "New reason",
			"must_haves": MUST_HAVES,
		}

		frappe.set_user(self.hr_user)
		self.assertIn("Replaces: 3 of 5. Notes: HR's own note", screening_prompt(args))

		frappe.set_user(interviewer)
		self.assertNotIn("HR's own note", screening_prompt(args))

	def test_refuses_met_must_have_without_evidence(self):
		rows = [{"must_have": "Strong SQL", "met": True, "evidence": " "}]

		with self.assertRaises(frappe.ValidationError):
			self.save_as(self.hr_user, must_haves=rows)

		self.assertEqual(frappe.db.get_value("Job Applicant", self.applicant.name, "applicant_rating"), 0)


class TestReadResume(HRMSTestSuite):
	def setUp(self):
		self.applicant = create_job_applicant(
			applicant_name="_Test Resume Applicant", email_id="resume_applicant@example.com"
		)
		resume = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "resume_applicant.txt",
				"is_private": 1,
				"attached_to_doctype": "Job Applicant",
				"attached_to_name": self.applicant.name,
				"attached_to_field": "resume_attachment",
				"content": RESUME_TEXT,
			}
		).insert(ignore_permissions=True)
		self.applicant.db_set("resume_attachment", resume.file_url)
		create_interview_and_dependencies(self.applicant.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def read_as(self, user):
		frappe.set_user(user)
		return read_resume(
			job_applicant=self.applicant.name,
			ctx=ToolContext(session_id="test", agent="hrms/Recruitment Assistant", user=user),
		)

	def test_hr_user_reads_resume_text(self):
		result = self.read_as(make_user("resume_hr@example.com", "HR User"))

		self.assertEqual(result["applicant"], self.applicant.name)
		self.assertIn("4 years of Python", result["text"])

	def test_interviewer_on_panel_reads_resume_text(self):
		result = self.read_as("test_interviewer1@example.com")

		self.assertIn("4 years of Python", result["text"])

	def test_interviewer_not_on_panel_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.read_as(make_user("resume_other_interviewer@example.com", "Interviewer"))

	def test_employee_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.read_as(make_user("resume_employee@example.com", "Employee"))

	def test_cancelled_interview_gives_no_access(self):
		frappe.db.set_value("Interview", {"job_applicant": self.applicant.name}, "docstatus", 2)

		with self.assertRaises(frappe.PermissionError):
			self.read_as("test_interviewer1@example.com")

	def test_file_attached_elsewhere_is_not_read(self):
		other = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "not_a_resume.txt",
				"is_private": 1,
				"attached_to_doctype": "Interview Type",
				"attached_to_name": "Technical Round",
				"content": "Confidential: not part of any application.",
			}
		).insert(ignore_permissions=True)
		self.applicant.db_set("resume_attachment", other.file_url)

		with self.assertRaises(frappe.ValidationError) as raised:
			self.read_as(make_user("resume_hr@example.com", "HR User"))
		self.assertNotIn("Confidential", str(raised.exception))

	def test_resume_link_is_returned_when_there_is_no_file(self):
		self.applicant.db_set({"resume_attachment": None, "resume_link": "https://example.com/cv"})

		result = self.read_as(make_user("resume_hr@example.com", "HR User"))

		self.assertIsNone(result["text"])
		self.assertEqual(result["resume_link"], "https://example.com/cv")
