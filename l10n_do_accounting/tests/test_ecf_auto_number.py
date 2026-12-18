from unittest.mock import patch

from psycopg2 import IntegrityError

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged("post_install", "-at_install")
class TestEcfAutoNumber(TransactionCase):
    """e-NCF of the e-CF numbered by the company.

    The first one of a type is not required (it used to be, in a field hidden
    on sales drafts) and comes from the sequence starting at 1; only that
    first one may be typed in, and the sequence continues from it.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        if cls.company.country_id.code != "DO":
            cls.skipTest(cls, "The company is not Dominican.")
        Type = env["l10n_latam.document.type"]
        # El l10n_do del core 20 trae E31-E34 sin l10n_do_ncf_type: se filtra por él.
        cls.e31 = Type.search([
            ("doc_code_prefix", "=", "E31"),
            ("country_id.code", "=", "DO"),
            ("l10n_do_ncf_type", "=", "e-fiscal"),
        ], limit=1)
        b01 = Type.search([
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
        if not (cls.e31 and b01 and cls.journal and cls.partner):
            cls.skipTest(cls, "Missing E31 type, sales journal or taxpayer.")
        # Like a company that never issued an E31 (rolled back with the test).
        env.cr.execute(
            "UPDATE account_move SET l10n_latam_document_type_id = %s"
            " WHERE l10n_latam_document_type_id = %s AND company_id = %s",
            (b01.id, cls.e31.id, cls.company.id),
        )
        env.invalidate_all()
        # Con l10n_do_ecf cada línea de un e-CF exige impuesto y producto.
        cls.tax = env["account.tax"].search([
            ("type_tax_use", "=", "sale"),
            ("amount_type", "=", "percent"),
            ("amount", "=", 18),
            ("company_id", "=", cls.company.id),
        ], limit=1)
        if not cls.tax:
            cls.skipTest(cls, "Missing 18% sales tax.")
        cls.product = env["product.product"].create({"name": "Test", "type": "consu"})
        Move = env["account.move"]
        for method in ("_vmax_effective_autosend", "_enqueue_ecf_send"):
            if hasattr(Move, method):
                # Never submit to an e-CF provider from these tests.
                cls.startClassPatcher(
                    patch.object(type(Move), method, lambda self, *a, **k: False))

    def _draft(self, number=False):
        vals = {
            "move_type": "out_invoice",
            "partner_id": self.partner.id,
            "journal_id": self.journal.id,
            "l10n_latam_document_type_id": self.e31.id,
            "invoice_line_ids": [(0, 0, {
                "product_id": self.product.id,
                "name": "Test",
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, self.tax.ids)],
            })],
        }
        if number:
            vals["l10n_latam_document_number"] = number
        move = self.env["account.move"].create(vals)
        if not move.is_ecf_invoice:
            self.skipTest("E31 is not an electronic document type here.")
        return move

    def test_first_ecf_is_not_required_and_starts_at_one(self):
        move = self._draft()
        self.assertTrue(move.l10n_do_ecf_auto_number)
        move.action_post()
        self.assertEqual(move.l10n_do_fiscal_number, "E310000000001")
        second = self._draft()
        second.action_post()
        self.assertEqual(second.l10n_do_fiscal_number, "E310000000002")

    def test_first_ecf_typed_in_starts_the_sequence(self):
        first = self._draft("E310000000050")
        first.action_post()
        self.assertEqual(first.l10n_do_fiscal_number, "E310000000050")
        second = self._draft()
        second.action_post()
        self.assertEqual(second.l10n_do_fiscal_number, "E310000000051")

    def test_typed_ecf_blocked_once_the_type_has_documents(self):
        self._draft().action_post()
        move = self._draft("E310000000090")
        with self.assertRaises(UserError) as ctx:
            move.action_post()
        self.assertIn("E310000000090", str(ctx.exception))

    def test_typed_ecf_already_used_is_blocked(self):
        self._draft("E310000000070")
        # El índice único rechaza el duplicado ya al volcar el segundo borrador
        # (en create o en action_post), antes del chequeo del módulo.
        with self.assertRaises((UserError, IntegrityError)) as ctx, \
                mute_logger("odoo.sql_db"):
            self._draft("E310000000070").action_post()
        self.assertIn("E310000000070", str(ctx.exception))

    def test_security_code_skips_typed_check(self):
        """Con código de seguridad el e-NCF lo asignó el proveedor e-CF: no se bloquea."""
        self._draft().action_post()
        move = self._draft("E310000000090")
        with self.assertRaises(UserError):
            move._l10n_do_check_ecf_typed_number()
        move.l10n_do_ecf_security_code = "ABC123"
        move._l10n_do_check_ecf_typed_number()

    def test_bypass_context(self):
        self._draft().action_post()
        move = self._draft("E310000000090").with_context(
            l10n_do_allow_manual_ecf_number=True)
        move.action_post()
        self.assertEqual(move.l10n_do_fiscal_number, "E310000000090")
