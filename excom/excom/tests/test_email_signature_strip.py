"""JMAP mailboxes are signed by the mail server, so the composer's personal signature block is taken out."""

import unittest

from excom.excom.channels.email.outbound import strip_personal_signature as strip

SIG = '<div class="excom-signature"><p>Sagar Ratan Garg</p><div><b>Director</b></div></div>'


class TestStripPersonalSignature(unittest.TestCase):
	def test_composer_block_and_its_breaks_go(self):
		self.assertEqual(strip(f"<p>Hello</p><br><br>{SIG}"), "<p>Hello</p>")

	def test_body_without_signature_is_untouched(self):
		body = "<p>Hello<br><br>World</p>"
		self.assertEqual(strip(body), body)

	def test_only_the_signature_block_goes(self):
		out = strip(f"<p>Hi</p><div class=\"other\">keep</div><br><br>{SIG}")
		self.assertIn("keep", out); self.assertNotIn("Sagar", out); self.assertNotIn("Director", out)

	def test_empty(self):
		self.assertEqual(strip(""), "")
