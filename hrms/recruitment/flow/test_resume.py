import frappe
from frappe.flow import ToolContext

from hrms.hr.doctype.interview.test_interview import create_interview_and_dependencies
from hrms.recruitment.flow.resume import read_resume
from hrms.tests.test_utils import create_job_applicant
from hrms.tests.utils import HRMSTestSuite, make_user

RESUME_TEXT = "Backend developer with 4 years of Python, FastAPI and PostgreSQL."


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
