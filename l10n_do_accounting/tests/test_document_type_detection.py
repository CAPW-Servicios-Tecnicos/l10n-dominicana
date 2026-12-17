from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestDocumentTypeDetection(TransactionCase):
    """Tipo de comprobante detectado por el NCF de la referencia (digitalización)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        if cls.company.country_id.code != "DO":
            cls.skipTest(cls, "The company is not Dominican.")
        cls.Type = env["l10n_latam.document.type"]
        cls.journal_in = env["account.journal"].search([
            ("type", "=", "purchase"),
            ("l10n_latam_use_documents", "=", True),
            ("company_id", "=", cls.company.id),
        ], limit=1)
        cls.journal_out = env["account.journal"].search([
            ("type", "=", "sale"),
            ("l10n_latam_use_documents", "=", True),
            ("company_id", "=", cls.company.id),
        ], limit=1)
        cls.partner = env["res.partner"].search([
            ("vat", "!=", False),
            ("l10n_do_dgii_tax_payer_type", "=", "taxpayer"),
        ], limit=1)
        if not (cls.journal_in and cls.journal_out and cls.partner):
            cls.skipTest(cls, "Missing purchase/sales journal with documents or taxpayer.")

    def _type(self, prefix):
        return self.Type.search([
            ("doc_code_prefix", "=", prefix),
            ("country_id.code", "=", "DO"),
            ("l10n_do_ncf_type", "!=", False),
        ], limit=1)

    def _move(self, move_type, ref=False):
        journal = self.journal_in if move_type.startswith("in_") else self.journal_out
        vals = {
            "move_type": move_type,
            "partner_id": self.partner.id,
            "journal_id": journal.id,
            "invoice_line_ids": [(0, 0, {"name": "Test", "quantity": 1, "price_unit": 100})],
        }
        if ref:
            vals["ref"] = ref
        return self.env["account.move"].create(vals)

    def test_purchase_ref_b01_takes_type_and_number(self):
        move = self._move("in_invoice", "B0100000001")
        self.assertEqual(move.l10n_latam_document_type_id, self._type("B01"))
        self.assertEqual(move.l10n_latam_document_number, "B0100000001")
        self.assertEqual(move.l10n_do_fiscal_number, "B0100000001")

    def test_purchase_ref_e31_takes_module_type_not_core(self):
        move = self._move("in_invoice", "E310000000001")
        e31 = self._type("E31")
        self.assertTrue(e31.l10n_do_ncf_type)
        self.assertEqual(move.l10n_latam_document_type_id, e31)
        self.assertEqual(move.l10n_do_fiscal_number, "E310000000001")

    def test_purchase_write_ref_detects(self):
        move = self._move("in_invoice")
        self.assertFalse(move.l10n_do_fiscal_number)
        move.write({"ref": "B0100000002"})
        self.assertEqual(move.l10n_latam_document_type_id, self._type("B01"))
        self.assertEqual(move.l10n_do_fiscal_number, "B0100000002")

    def test_purchase_write_number_fixes_type_first(self):
        move = self._move("in_invoice")
        move.l10n_latam_document_type_id = self._type("B02")
        move.write({"l10n_latam_document_number": "B0100000003"})
        self.assertEqual(move.l10n_latam_document_type_id, self._type("B01"))
        self.assertEqual(move.l10n_do_fiscal_number, "B0100000003")

    def test_sale_ref_is_not_an_ncf(self):
        control = self._move("out_invoice")
        move = self._move("out_invoice", "B0100000001")
        self.assertFalse(move.l10n_do_fiscal_number)
        self.assertEqual(
            move.l10n_latam_document_type_id, control.l10n_latam_document_type_id
        )

    def test_purchase_invoice_ref_credit_note_is_ignored(self):
        control = self._move("in_invoice")
        move = self._move("in_invoice", "B0400000001")
        self.assertFalse(move.l10n_do_fiscal_number)
        self.assertEqual(
            move.l10n_latam_document_type_id, control.l10n_latam_document_type_id
        )

    def test_company_issued_type_ref_is_ignored(self):
        """B11 lo emite la propia compañía: no se toma de la referencia."""
        control = self._move("in_invoice")
        move = self._move("in_invoice", "B1100000001")
        self.assertFalse(move.l10n_do_fiscal_number)
        self.assertEqual(
            move.l10n_latam_document_type_id, control.l10n_latam_document_type_id
        )
