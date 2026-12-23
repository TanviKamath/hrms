import json
from unittest.mock import patch

import frappe
from frappe.flow.assistant.assistant import ASSISTANT_AGENT_NAME, sync_builtin_assistant
from frappe.flow.daemon.callback import tool_callback
from frappe.flow.daemon.client import DaemonClient
from frappe.flow.doctype.flow_skill.flow_skill import sync_skills
from frappe.flow.knowledge import Knowledge
from frappe.flow.lib.agent import sync_agents
from frappe.flow.lib.session import new_session
from frappe.flow.tests.test_fake_daemon import FakeDaemon
from frappe.flow.tools.builtins import sync_builtin_tools
from frappe.utils import add_days, getdate

from hrms.recruitment.flow.agent import RECRUITMENT_ASSISTANT
from hrms.recruitment.flow.test_screening import MUST_HAVES
from hrms.tests.test_utils import create_job_applicant
from hrms.tests.utils import HRMSTestSuite, make_user

AGENT = f"hrms/{RECRUITMENT_ASSISTANT}"
MODEL = "Recruitment Test Model"


class TestRecruitmentAssistant(HRMSTestSuite):
	def setUp(self):
		sync_builtin_tools()
		sync_skills()
		self.enterContext(patch.dict(frappe.local.conf, {"flow_server_secret": "site-token"}))
		self.enterContext(patch("frappe.flow.lib.model.resolve_provider_credentials", return_value={}))
		self.enterContext(patch.object(DaemonClient, "for_site", return_value=FakeDaemon()))
		frappe.get_doc(
			{"doctype": "Flow Model", "title": MODEL, "model_id": "openai/gpt-4o-mini", "enabled": 1}
		).insert()
		frappe.db.set_single_value("Flow Settings", "default_model", MODEL)

		self.applicant = create_job_applicant(
			applicant_name="_Test Agent Applicant", email_id="agent_applicant@example.com"
		)
		resume = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "agent_applicant.txt",
				"is_private": 1,
				"attached_to_doctype": "Job Applicant",
				"attached_to_name": self.applicant.name,
				"attached_to_field": "resume_attachment",
				"content": "Backend developer with 4 years of Python and PostgreSQL.",
			}
		).insert(ignore_permissions=True)
		self.applicant.db_set("resume_attachment", resume.file_url)
		self.hr_user = make_user("agent_hr@example.com", "HR User")
		frappe.get_doc("User", self.hr_user).add_roles("Flow User")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def call(self, tool: str, args: dict, mode: str = "execute") -> dict:
		sync_agents()
		frappe.set_user(self.hr_user)
		session = new_session(AGENT, approval_mode="Ask")
		return tool_callback(session_id=session.name, tool=f"hrms__{tool}", args=args, mode=mode)

	def test_the_hook_syncs_the_recruitment_assistant(self):
		sync_agents()

		doc = frappe.get_doc("Flow Agent", AGENT)
		self.assertEqual((doc.enabled, doc.is_system_generated, doc.public), (1, 1, 0))
		self.assertFalse(doc.model, "the agent runs on the site's default model")
		tools = [row.tool for row in doc.tools]
		self.assertIn("hrms/read_resume", tools)
		self.assertIn("hrms/save_screening", tools)
		self.assertIn("hrms/find_interview_slots", tools)
		self.assertIn("hrms/summarise_feedback", tools)
		self.assertEqual([row.skill for row in doc.skills], ["hrms/frappe-hrms-recruitment"])
		self.assertIn("read_resume", doc.instructions)

	def test_it_shares_the_built_in_assistant_knowledge(self):
		frappe.db.set_single_value("Flow Knowledge Settings", "embedding_model", MODEL)
		sync_builtin_assistant()
		assistant = frappe.get_doc("Flow Agent", ASSISTANT_AGENT_NAME)
		assistant.append("knowledge_bases", {"knowledge_base": Knowledge("_Test Hiring Policy").name})
		assistant.save()

		sync_agents()

		knowledge = [row.knowledge_base for row in frappe.get_doc("Flow Agent", AGENT).knowledge_bases]
		self.assertEqual(knowledge, ["_Test Hiring Policy"])

	def test_read_resume_through_flow(self):
		reply = self.call("read_resume", {"job_applicant": self.applicant.name})

		self.assertFalse(reply["is_error"], reply["content"])
		self.assertIn("4 years of Python", json.loads(reply["content"])["text"])

	def test_save_screening_through_flow(self):
		reply = self.call(
			"save_screening",
			{
				"job_applicant": self.applicant.name,
				"score": 4,
				"reason": "4 yrs Python and PostgreSQL; REST APIs not shown.",
				"must_haves": MUST_HAVES,
			},
		)

		self.assertFalse(reply["is_error"], reply["content"])
		self.assertEqual(json.loads(reply["content"])["status"], "Open")
		self.assertEqual(frappe.db.get_value("Job Applicant", self.applicant.name, "applicant_rating"), 0.8)

	def test_find_interview_slots_through_flow(self):
		make_user("test_interviewer1@example.com", "Interviewer")
		day = str(add_days(getdate(), 10))

		reply = self.call(
			"find_interview_slots",
			{"interviewers": ["test_interviewer1@example.com"], "from_date": day, "to_date": day},
		)

		self.assertFalse(reply["is_error"], reply["content"])
		self.assertIn("Nothing is booked", json.loads(reply["content"])["note"])

	def test_flow_refuses_a_malformed_must_have_row(self):
		reply = self.call(
			"save_screening",
			{
				"job_applicant": self.applicant.name,
				"score": 4,
				"reason": "Short reason.",
				"must_haves": [{"must_have": "Strong SQL", "met": "maybe"}],
			},
		)

		self.assertTrue(reply["is_error"])
		self.assertFalse(frappe.db.get_value("Job Applicant", self.applicant.name, "applicant_rating"))

	def test_the_approval_card_builds_for_malformed_arguments(self):
		for args in ({}, {"job_applicant": ["!=", ""], "must_haves": "not a list"}):
			reply = self.call("save_screening", args, mode="confirm")

			self.assertIn("The status does not change.", reply["prompt"])
