from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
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
        cls.tax = env["account.tax"].search([
            ("type_tax_use", "=", "sale"),
            ("amount_type", "=", "percent"),
            ("amount", "=", 18),
            ("company_id", "=", cls.company.id),
        ], limit=1)
        cls.product = env["product.product"].create({"name": "Test", "type": "consu"})
        Move = env["account.move"]
        for method in ("_vmax_effective_autosend", "_enqueue_ecf_send"):
            if hasattr(Move, method):
                # Nunca enviar a un proveedor e-CF desde estas pruebas.
                cls.startClassPatcher(
                    patch.object(type(Move), method, lambda self, *a, **k: False))

    def _invoice(self, partner, lines=None):
        return self.env["account.move"].create({
            "move_type": "out_invoice",
            "partner_id": partner.id,
            "journal_id": self.journal.id,
            "l10n_latam_document_type_id": self.b01.id,
            "invoice_line_ids": [
                (0, 0, {"name": "Test", "quantity": 1, "price_unit": 100})
            ] if lines is None else [
                (0, 0, {
                    "product_id": self.product.id,
                    "name": "Test",
                    "quantity": 1,
                    "price_unit": price,
                    "tax_ids": [(6, 0, taxes.ids)],
                }) for price, taxes in lines
            ],
        })

    def _posted_invoice(self, lines):
        if not self.tax:
            self.skipTest("Missing 18% sales tax.")
        self.env.user.group_ids = [
            (4, self.env.ref("l10n_do_accounting.group_l10n_do_debit_note").id),
            (4, self.env.ref("l10n_do_accounting.group_l10n_do_fiscal_credit_note").id),
        ]
        invoice = self._invoice(self.partner, lines)
        invoice.action_post()
        return invoice

    def _reversal_wizard(self, invoice, **vals):
        return self.env["account.move.reversal"].with_context(
            active_model="account.move", active_ids=invoice.ids
        ).create(dict(vals, journal_id=invoice.journal_id.id))

    def _credit_note(self, invoice, **vals):
        wizard = self._reversal_wizard(invoice, **vals)
        return self.env["account.move"].browse(wizard.refund_moves()["res_id"])

    def _debit_wizard(self, invoice, debit_type, **vals):
        return self.env["account.debit.note"].with_context(
            active_model="account.move", active_ids=invoice.ids
        ).create(dict(
            vals,
            l10n_do_debit_type="percentage",
            l10n_do_percentage=10,
            l10n_latam_document_type_id=debit_type.id,
        ))

    def test_partial_credit_note_keeps_taxes_per_group(self):
        invoice = self._posted_invoice([(1000, self.tax), (500, self.env["account.tax"])])
        credit = self._credit_note(
            invoice, l10n_do_refund_type="percentage", l10n_do_percentage=10)
        self.assertEqual(len(credit.invoice_line_ids), 2)
        self.assertEqual(credit.amount_untaxed, 150)
        self.assertEqual(credit.amount_tax, 18)

    def test_fixed_amount_credit_note_keeps_taxes(self):
        invoice = self._posted_invoice([(1000, self.tax)])
        credit = self._credit_note(
            invoice, l10n_do_refund_type="fixed_amount", l10n_do_amount=50)
        self.assertEqual(len(credit.invoice_line_ids), 1)
        self.assertEqual(credit.amount_untaxed, 50)
        self.assertEqual(credit.amount_tax, 9)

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
        result = wizard._onchange_move_id()
        if not wizard.l10n_latam_document_type_id:
            self.skipTest("No debit note document type for the journal.")
        self.assertEqual(wizard.l10n_latam_document_type_id.internal_type, "debit_note")
        self.assertEqual(
            result["domain"]["l10n_latam_document_type_id"][0][2][0],
            wizard.l10n_latam_document_type_id.id,
        )
        action = wizard.create_debit()
        debit = self.env["account.move"].browse(action["res_id"])
        self.assertEqual(debit.l10n_latam_document_type_id.internal_type, "debit_note")
        self.assertEqual(debit.debit_origin_id, invoice)
        self.assertNotEqual(debit.l10n_do_fiscal_number, invoice.name)

    def test_debit_onchange_returns_debit_note_domain(self):
        invoice = self._posted_invoice([(1000, self.tax)])
        wizard = self._debit_wizard(invoice, self.env["l10n_latam.document.type"])
        ids = wizard._onchange_move_id()["domain"]["l10n_latam_document_type_id"][0][2]
        if not ids:
            self.skipTest("No debit note document type for the journal.")
        types = self.env["l10n_latam.document.type"].browse(ids)
        self.assertEqual(set(types.mapped("internal_type")), {"debit_note"})

    def test_apply_debit_requires_typed_first_number(self):
        invoice = self._posted_invoice([(1000, self.tax)])
        wizard = self._debit_wizard(invoice, self.env["l10n_latam.document.type"])
        wizard._onchange_move_id()
        debit_type = wizard.l10n_latam_document_type_id
        if not debit_type or debit_type.l10n_do_ncf_type.startswith("e-"):
            self.skipTest("No paper debit note type for the journal.")
        # Como una compañía que nunca emitió ese tipo (se revierte con la prueba).
        self.env.cr.execute(
            "UPDATE account_move SET l10n_latam_document_type_id = %s"
            " WHERE l10n_latam_document_type_id = %s AND company_id = %s",
            (self.b01.id, debit_type.id, self.company.id),
        )
        self.env.invalidate_all()
        Move = self.env["account.move"]

        with self.assertRaises(UserError):
            self._debit_wizard(
                invoice, debit_type, l10n_do_debit_action="apply_debit"
            ).create_debit()
        self.assertFalse(Move.search([("debit_origin_id", "=", invoice.id)]))

        number = debit_type.doc_code_prefix + "00000001"
        action = self._debit_wizard(
            invoice, debit_type,
            l10n_do_debit_action="draft_debit", l10n_latam_document_number=number,
        ).create_debit()
        first = Move.browse(action["res_id"])
        first.action_post()
        self.assertEqual(first.l10n_do_fiscal_number, number)

        action = self._debit_wizard(
            invoice, debit_type, l10n_do_debit_action="apply_debit"
        ).create_debit()
        self.assertEqual(
            Move.browse(action["res_id"]).l10n_do_fiscal_number,
            debit_type.doc_code_prefix + "00000002",
        )

    def test_modify_moves_does_not_leave_unnumbered_first_credit_note(self):
        invoice = self._posted_invoice([(1000, self.tax)])
        credit_type = self._reversal_wizard(invoice).l10n_latam_document_type_id
        if (
            credit_type.l10n_do_ncf_type != "credit_note"
            or self.company.l10n_do_ecf_issuer
        ):
            self.skipTest("No paper credit note type for the journal.")
        # Como una compañía que nunca emitió ese tipo (se revierte con la prueba).
        self.env.cr.execute(
            "UPDATE account_move SET l10n_latam_document_type_id = %s"
            " WHERE l10n_latam_document_type_id = %s AND company_id = %s",
            (self.b01.id, credit_type.id, self.company.id),
        )
        self.env.invalidate_all()
        Move = self.env["account.move"]

        with self.assertRaises(UserError):
            self._reversal_wizard(invoice).modify_moves()
        self.assertFalse(Move.search([("reversed_entry_id", "=", invoice.id)]))

        note = Move.browse(self._reversal_wizard(invoice).refund_moves()["res_id"])
        self.assertEqual(note.state, "draft")
        number = credit_type.doc_code_prefix + "00000001"
        note.l10n_latam_document_number = number
        note.action_post()
        self.assertEqual(note.l10n_do_fiscal_number, number)

        other = self._posted_invoice([(1000, self.tax)])
        self._reversal_wizard(other).modify_moves()
        second = Move.search([("reversed_entry_id", "=", other.id)])
        self.assertEqual(second.state, "posted")
        self.assertEqual(
            second.l10n_do_fiscal_number, credit_type.doc_code_prefix + "00000002")
