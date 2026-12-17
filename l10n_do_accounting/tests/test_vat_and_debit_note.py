from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestVatAndDebitNote(TransactionCase):
    """RNC obligatorio al publicar y nota de débito desde el asistente."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        if cls.company.country_id.code != "DO":
            cls.skipTest(cls, "The company is not Dominican.")
        cls.b01 = env["l10n_latam.document.type"].search([
            ("doc_code_prefix", "=", "B01"),
            ("country_id.code", "=", "DO"),
            ("l10n_do_ncf_type", "=", "fiscal"),
        ], limit=1)
        cls.journal = env["account.journal"].search([
            ("type", "=", "sale"),
            ("l10n_latam_use_documents", "=", True),
            ("company_id", "=", cls.company.id),
        ], limit=1)
        cls.partner = env["res.partner"].search([
            ("vat", "!=", False),
            ("l10n_do_dgii_tax_payer_type", "=", "taxpayer"),
        ], limit=1)
        if not (cls.b01 and cls.journal and cls.partner):
            cls.skipTest(cls, "Missing B01 type, sales journal or taxpayer.")
        Move = env["account.move"]
        for method in ("_vmax_effective_autosend", "_enqueue_ecf_send"):
            if hasattr(Move, method):
                # Nunca enviar a un proveedor e-CF desde estas pruebas.
                cls.startClassPatcher(
                    patch.object(type(Move), method, lambda self, *a, **k: False))

    def _invoice(self, partner):
        return self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": partner.id,
            "journal_id": self.journal.id,
            "l10n_latam_document_type_id": self.b01.id,
            "invoice_line_ids": [(0, 0, {"name": "Test", "quantity": 1, "price_unit": 100})],
        })

    def test_b01_without_vat_cannot_be_posted(self):
        partner = self.env["res.partner"].create({
            "name": "Taxpayer without VAT",
            "country_id": self.env.ref("base.do").id,
            "l10n_do_dgii_tax_payer_type": "taxpayer",
        })
        invoice = self._invoice(partner)
        if not self.b01.is_vat_required:
            self.skipTest("B01 does not require VAT here.")
        with self.assertRaises(ValidationError) as ctx:
            invoice.action_post()
        self.assertIn("VAT", str(ctx.exception))

    def test_debit_note_wizard(self):
        self.env.user.group_ids = [
            (4, self.env.ref("l10n_do_accounting.group_l10n_do_debit_note").id)
        ]
        invoice = self._invoice(self.partner)
        invoice.action_post()
        wizard = self.env["account.debit.note"].with_context(
            active_model="account.move", active_ids=invoice.ids
        ).create({
            "l10n_do_debit_type": "percentage",
            "l10n_do_percentage": 10,
        })
        wizard._onchange_move_id()
        if not wizard.l10n_latam_document_type_id:
            self.skipTest("No debit note document type for the journal.")
        self.assertEqual(wizard.l10n_latam_document_type_id.internal_type, "debit_note")
        action = wizard.create_debit()
        debit = self.env["account.move"].browse(action["res_id"])
        self.assertEqual(debit.l10n_latam_document_type_id.internal_type, "debit_note")
        self.assertEqual(debit.debit_origin_id, invoice)
        self.assertNotEqual(debit.l10n_do_fiscal_number, invoice.name)
