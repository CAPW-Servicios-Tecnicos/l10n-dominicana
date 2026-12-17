import re
from werkzeug import urls

from odoo import models, fields, api, _
from odoo.exceptions import ValidationError, UserError, AccessError
from odoo.tools import SQL
from odoo.tools.sql import column_exists, create_column, drop_index, index_exists

# Compras cuyo NCF emite la propia compañía (no el proveedor): no se digitan.
L10N_DO_COMPANY_ISSUED_NCF_TYPES = (
    "minor",
    "e-minor",
    "informal",
    "e-informal",
    "exterior",
    "e-exterior",
)


class AccountMove(models.Model):
    _inherit = "account.move"
    _rec_names_search = ["name", "partner_id.name", "ref", "l10n_do_fiscal_number"]

    _l10n_do_sequence_field = "l10n_do_fiscal_number"
    _l10n_do_sequence_fixed_regex = r"^(?P<prefix1>.*?)(?P<seq>\d{0,8})$"

    def _get_l10n_do_cancellation_type(self):
        """Return the list of cancellation types required by DGII."""
        return [
            ("01", _("01 - Pre-printed Invoice Impairment")),
            ("02", _("02 - Printing Errors (Pre-printed Invoice)")),
            ("03", _("03 - Defective Printing")),
            ("04", _("04 - Correction of Product Information")),
            ("05", _("05 - Product Change")),
            ("06", _("06 - Product Return")),
            ("07", _("07 - Product Omission")),
            ("08", _("08 - NCF Sequence Errors")),
            ("09", _("09 - For Cessation of Operations")),
            ("10", _("10 - Lossing or Hurting Of Counterfoil")),
        ]

    def _get_l10n_do_ecf_modification_code(self):
        """Return the list of e-CF modification codes required by DGII."""
        return [
            ("1", _("01 - Total Cancellation")),
            ("2", _("02 - Text Correction")),
            ("3", _("03 - Amount correction")),
            ("4", _("04 - NCF replacement issued in contingency")),
            ("5", _("05 - Reference Electronic Consumer Invoice")),
        ]

    def _get_l10n_do_income_type(self):
        """Return the list of income types required by DGII."""
        return [
            ("01", _("01 - Operational Incomes")),
            ("02", _("02 - Financial Incomes")),
            ("03", _("03 - Extraordinary Incomes")),
            ("04", _("04 - Leasing Incomes")),
            ("05", _("05 - Income for Selling Depreciable Assets")),
            ("06", _("06 - Other Incomes")),
        ]

    l10n_do_expense_type = fields.Selection(
        selection=lambda self: self.env["res.partner"]._get_l10n_do_expense_type(),
        string="Cost & Expense Type",
    )

    l10n_do_cancellation_type = fields.Selection(
        selection="_get_l10n_do_cancellation_type",
        string="Cancellation Type",
        copy=False,
    )

    l10n_do_income_type = fields.Selection(
        selection="_get_l10n_do_income_type",
        string="Income Type",
        copy=False,
        default=lambda self: self.env.context.get("l10n_do_income_type", "01"),
    )

    l10n_do_origin_ncf = fields.Char(
        string="Modifies",
    )

    l10n_do_ncf_expiration_date = fields.Date(
        string="Valid until",
    )
    is_ecf_invoice = fields.Boolean(
        compute="_compute_is_ecf_invoice",
        store=True,
    )
    l10n_do_ecf_modification_code = fields.Selection(
        selection="_get_l10n_do_ecf_modification_code",
        string="e-CF Modification Code",
        copy=False,
    )
    l10n_do_ecf_security_code = fields.Char(string="e-CF Security Code", copy=False)
    l10n_do_ecf_sign_date = fields.Datetime(string="e-CF Sign Date", copy=False)
    l10n_do_electronic_stamp = fields.Char(
        string="Electronic Stamp",
        compute="_compute_l10n_do_electronic_stamp",
        store=True,
    )
    l10n_do_company_in_contingency = fields.Boolean(
        string="Company in contingency",
        compute="_compute_company_in_contingency",
    )
    l10n_do_sequence_prefix = fields.Char(compute="_compute_split_sequence", store=True)
    l10n_do_sequence_number = fields.Integer(
        compute="_compute_split_sequence", store=True
    )
    l10n_do_enable_first_sequence = fields.Boolean(
        string="Enable first fiscal sequence",
        compute="_compute_l10n_do_enable_first_sequence",
        help="Technical field that compute if internal generated fiscal sequence "
             "is enabled to be set manually.",
    )
    l10n_do_ecf_auto_number = fields.Boolean(
        string="Automatic e-NCF",
        compute="_compute_l10n_do_ecf_auto_number",
        help="Technical field: e-CF issued by the company. Its e-NCF is never "
             "required: it is assigned from the fiscal sequence when posting (the "
             "first one of a type starts at 1). Only the first document of a type "
             "(or of a new expiration date) may have it typed in.",
    )
    l10n_do_fiscal_number = fields.Char(
        "Fiscal Number",
        index="trigram",
        tracking=True,
        copy=False,
        help="Stored field equivalent of l10n_latam_document number",
    )
    l10n_do_ecf_edi_file = fields.Binary("ECF XML File", copy=False, readonly=True)
    l10n_do_ecf_edi_file_name = fields.Char(
        "ECF XML File Name", copy=False, readonly=True
    )
    l10n_latam_manual_document_number = fields.Boolean(store=True)
    l10n_do_show_expiration_date_msg = fields.Boolean(
        "Show Expiration Date Message",
        compute="_compute_l10n_do_show_expiration_date_msg",
        help="Technical field to hide/show message on invoice header that indicate fiscal number must be input "
             "manually because a new expiration date was set on journal",
    )

    # _sql_constraints = [
    #     (
    #         "unique_l10n_do_fiscal_number_sales",
    #         "",
    #         "Another document with the same fiscal number already exists.",
    #     ),
    #     (
    #         "unique_l10n_do_fiscal_number_purchase_manual",
    #         "",
    #         "Another document for the same partner with the same fiscal number already exists.",
    #     ),
    #     (
    #         "unique_l10n_do_fiscal_number_purchase_internal",
    #         "",
    #         "Another document for the same partner with the same fiscal number already exists.",
    #     ),
    # ]

    def _auto_init(self):
        res = super()._auto_init()
        cr = self.env.cr

        # If main index exists, assume everything is already installed
        if index_exists(cr, "account_move_unique_l10n_do_fiscal_number_sales"):
            return res

        # Clean old indexes (safe on upgrades)
        drop_index(cr, "account_move_unique_l10n_do_fiscal_number_purchase_manual", self._table)
        drop_index(cr, "account_move_unique_l10n_do_fiscal_number_purchase_internal", self._table)

        # Ensure needed columns exist with correct types
        if not column_exists(cr, "account_move", "l10n_do_fiscal_number"):
            create_column(cr, "account_move", "l10n_do_fiscal_number", "varchar")

        # IMPORTANT: boolean, not varchar
        if not column_exists(cr, "account_move", "l10n_latam_manual_document_number"):
            create_column(cr, "account_move", "l10n_latam_manual_document_number", "boolean")

        # Create partial unique indexes (the real "constraints" you need)
        cr.execute("""
                   CREATE UNIQUE INDEX IF NOT EXISTS account_move_unique_l10n_do_fiscal_number_sales
                       ON account_move (l10n_do_fiscal_number, company_id)
                       WHERE (l10n_latam_document_type_id IS NOT NULL
                       AND move_type NOT IN ('in_invoice', 'in_refund'))
                       AND l10n_do_fiscal_number IS NOT NULL
                       AND l10n_do_fiscal_number <> '';

                   CREATE UNIQUE INDEX IF NOT EXISTS account_move_unique_l10n_do_fiscal_number_purchase_manual
                       ON account_move (l10n_do_fiscal_number, commercial_partner_id, company_id)
                       WHERE (l10n_latam_document_type_id IS NOT NULL
                       AND move_type IN ('in_invoice', 'in_refund')
                       AND l10n_latam_manual_document_number IS TRUE)
                       AND l10n_do_fiscal_number IS NOT NULL
                       AND l10n_do_fiscal_number <> '';

                   CREATE UNIQUE INDEX IF NOT EXISTS account_move_unique_l10n_do_fiscal_number_purchase_internal
                       ON account_move (l10n_do_fiscal_number, company_id)
                       WHERE (l10n_latam_document_type_id IS NOT NULL
                       AND move_type IN ('in_invoice', 'in_refund', 'in_receipt')
                       AND l10n_latam_manual_document_number IS FALSE)
                       AND l10n_do_fiscal_number IS NOT NULL
                       AND l10n_do_fiscal_number <> '';
                   """)

        return res

    def _l10n_do_is_new_expiration_date(self):
        self.ensure_one()
        last_invoice = self.search(
            [
                ("company_id", "=", self.company_id.id),
                ("move_type", "=", self.move_type),
                (
                    "l10n_latam_document_type_id",
                    "=",
                    self.l10n_latam_document_type_id.id,
                ),
                ("posted_before", "=", True),
                ("id", "!=", self.id or self._origin.id),
                ("l10n_do_ncf_expiration_date", "!=", False),
            ],
            order="invoice_date desc, id desc",
            limit=1,
        )
        if not last_invoice:
            return False

        return (
                last_invoice.l10n_do_ncf_expiration_date < self.l10n_do_ncf_expiration_date
        )

    @api.depends("l10n_do_ncf_expiration_date", "journal_id")
    def _compute_l10n_do_show_expiration_date_msg(self):
        l10n_do_internal_invoices = self.filtered(
            lambda inv: inv.l10n_latam_use_documents
                        and inv.l10n_latam_document_type_id
                        and inv.country_code == "DO"
                        and not inv.l10n_latam_manual_document_number
                        and inv.l10n_do_ncf_expiration_date
        )
        for invoice in l10n_do_internal_invoices:
            invoice.l10n_do_show_expiration_date_msg = (
                invoice._l10n_do_is_new_expiration_date()
            )

        (self - l10n_do_internal_invoices).l10n_do_show_expiration_date_msg = False

    @api.depends(
        "journal_id.l10n_latam_use_documents",
        "l10n_latam_manual_document_number",
        "l10n_latam_document_type_id",
        "company_id",
    )
    def _compute_l10n_do_enable_first_sequence(self):
        """
        Enable first fiscal sequence manual input on internal generated documents
        if no invoice of same document type was posted before
        """
        l10n_do_internal_invoices = self.filtered(
            lambda inv: inv.l10n_latam_use_documents
                        and inv.l10n_latam_document_type_id
                        and inv.country_code == "DO"
                        and not inv.l10n_latam_manual_document_number
        )
        for invoice in l10n_do_internal_invoices:
            invoice.l10n_do_enable_first_sequence = (
                    not bool(
                        self.search_count(
                            [
                                ("company_id", "=", invoice.company_id.id),
                                ("move_type", "=", invoice.move_type),
                                (
                                    "l10n_latam_document_type_id",
                                    "=",
                                    invoice.l10n_latam_document_type_id.id,
                                ),
                                ("posted_before", "=", True),
                                ("id", "!=", invoice.id or invoice._origin.id),
                            ],
                        )
                    )
                    or invoice.l10n_do_show_expiration_date_msg
            )

        (self - l10n_do_internal_invoices).l10n_do_enable_first_sequence = False

    @api.depends(
        "country_code",
        "l10n_latam_use_documents",
        "is_ecf_invoice",
        "l10n_latam_manual_document_number",
    )
    def _compute_l10n_do_ecf_auto_number(self):
        """e-CF numbered by the company (sales, notes, E41/E43/E47).

        The first document of a type used to require its number in
        ``l10n_do_fiscal_number``, which is hidden on sales drafts: the first
        E31/E32 could not be saved. Its e-NCF is now optional and comes from
        the sequence, starting at 1.
        """
        for move in self:
            move.l10n_do_ecf_auto_number = bool(
                move.country_code == "DO"
                and move.l10n_latam_use_documents
                and move.is_ecf_invoice
                and not move.l10n_latam_manual_document_number
            )

    def _l10n_do_check_ecf_typed_number(self):
        """Checks the e-NCF typed in on an e-CF numbered by the company.

        Only the first document of a type (or of a new expiration date) may
        carry a typed number, which starts the sequence: it must belong to
        the document type and must not be used by another document. Once the
        type has posted documents the e-NCF always comes from the sequence.
        Context ``l10n_do_allow_manual_ecf_number`` bypasses the check (data
        migrations).
        """
        if self.env.context.get("l10n_do_allow_manual_ecf_number"):
            return
        for move in self:
            number = (move.l10n_latam_document_number or "").strip().upper()
            # Con código de seguridad el e-NCF ya lo asignó el proveedor e-CF
            # antes de confirmar: no es un número digitado.
            if not (
                number
                and move.state == "draft"
                and not move.posted_before
                and move.l10n_do_ecf_auto_number
                and not move.l10n_do_ecf_security_code
            ):
                continue
            doc_type = move.l10n_latam_document_type_id
            # l10n_do_enable_first_sequence puede venir siempre False (l10n_do_ecf):
            # solo se bloquea si de verdad existe otro documento publicado antes.
            if not move.l10n_do_enable_first_sequence and self.search_count([
                ("id", "!=", move.id),
                ("company_id", "=", move.company_id.id),
                ("move_type", "=", move.move_type),
                ("l10n_latam_document_type_id", "=", doc_type.id),
                ("posted_before", "=", True),
            ], limit=1):
                raise UserError(_(
                    "The e-NCF «%(number)s» was typed in, but %(type)s already "
                    "has posted documents: from now on the e-NCF is assigned "
                    "automatically from the fiscal sequence. Clear the document "
                    "number (and the Reference, if it carries an e-NCF) and "
                    "post again.",
                    number=number,
                    type=doc_type.display_name,
                ))
            prefix = (doc_type.doc_code_prefix or "").upper()
            if not re.fullmatch(r"E\d{12}", number) or not number.startswith(prefix):
                raise UserError(_(
                    "The e-NCF «%(number)s» is not valid for the document type "
                    "%(type)s: it must be %(prefix)s followed by 10 digits (for "
                    "example %(prefix)s0000000001). Leave it empty to assign the "
                    "next number of the sequence.",
                    number=number,
                    type=doc_type.display_name,
                    prefix=prefix or "E31",
                ))
            used = self.search([
                ("id", "!=", move.id),
                ("company_id", "=", move.company_id.id),
                ("move_type", "=", move.move_type),
                ("l10n_latam_document_type_id", "=", doc_type.id),
                ("l10n_do_fiscal_number", "=", number),
            ], limit=1)
            if used:
                raise UserError(_(
                    "The e-NCF «%(number)s» is already used by %(move)s. Type "
                    "another number or leave it empty to assign the next one of "
                    "the sequence.",
                    number=number,
                    move=used.display_name,
                ))

    def _get_l10n_do_amounts(self):
        """
        Method used to prepare dominican fiscal invoices amounts data. Widely used
        on reports and electronic invoicing.
        """
        self.ensure_one()

        return self.line_ids.filtered(
            lambda line: line.currency_id == self.currency_id
        )._get_l10n_do_line_amounts()

    @api.depends(
        "company_id",
        "l10n_latam_document_type_id",
    )
    def _compute_is_ecf_invoice(self):
        for invoice in self.filtered(lambda inv: inv.state == "draft"):
            invoice.is_ecf_invoice = (
                    invoice.company_id.country_id
                    and invoice.country_code == "DO"
                    and invoice.l10n_latam_document_type_id
                    and invoice.l10n_latam_document_type_id.l10n_do_ncf_type
                    and invoice.l10n_latam_document_type_id.l10n_do_ncf_type[:2] == "e-"
            )

    @api.depends("company_id", "company_id.l10n_do_ecf_issuer")
    def _compute_company_in_contingency(self):
        ecf_invoices = self.search(
            [
                ("is_ecf_invoice", "=", True),
            ],
            limit=1,
        ).filtered(lambda i: not i.l10n_latam_manual_document_number)

        # Campo no almacenado: se asigna directo (sin write) para no exigir
        # permiso de escritura en account.move al abrir la factura.
        for invoice in self:
            invoice.l10n_do_company_in_contingency = bool(
                invoice.state == "draft"
                and ecf_invoices
                and not invoice.company_id.l10n_do_ecf_issuer
            )

    @api.depends("l10n_do_ecf_security_code", "l10n_do_ecf_sign_date", "invoice_date")
    def _compute_l10n_do_electronic_stamp(self):
        l10n_do_ecf_invoice = self.filtered(
            lambda i: i.is_ecf_invoice
                      and not i.l10n_latam_manual_document_number
                      and i.l10n_do_ecf_security_code
                      and i.state == "posted"
        )

        for invoice in l10n_do_ecf_invoice:
            if hasattr(invoice.company_id, "l10n_do_ecf_service_env"):
                ecf_service_env = invoice.company_id.l10n_do_ecf_service_env
            else:
                ecf_service_env = "TesteCF"

            doc_code_prefix = invoice.l10n_latam_document_type_id.doc_code_prefix
            is_rfc = (  # Es un Resumen Factura Consumo
                    doc_code_prefix == "E32" and invoice.amount_total_signed < 250000
            )

            qr_string = "https://%s.dgii.gov.do/%s/ConsultaTimbre%s?" % (
                "fc" if is_rfc else "ecf",
                ecf_service_env,
                "FC" if is_rfc else "",
            )
            qr_string += "RncEmisor=%s&" % invoice.company_id.vat or ""
            if not is_rfc:
                qr_string += (
                    "RncComprador=%s&" % invoice.commercial_partner_id.vat
                    if invoice.l10n_latam_document_type_id.doc_code_prefix[1:]
                       not in ("43", "47")
                    else ""
                )
            qr_string += "ENCF=%s&" % invoice.l10n_do_fiscal_number or ""
            if not is_rfc:
                qr_string += "FechaEmision=%s&" % (
                        invoice.invoice_date or fields.Date.today()
                ).strftime("%d-%m-%Y")

            total_field = "l10n_do_invoice_total"
            if invoice.currency_id != invoice.company_id.currency_id:
                total_field += "_currency"
            l10n_do_total = invoice._get_l10n_do_amounts()[total_field]

            qr_string += "MontoTotal=%s&" % ("%f" % l10n_do_total).rstrip("0").rstrip(
                "."
            )
            if not is_rfc:
                qr_string += "FechaFirma=%s&" % invoice.l10n_do_ecf_sign_date.strftime(
                    "%d-%m-%Y %H:%M:%S"
                )

            special_chars = " !#$&'()*+,/:;=?@[]\"-.<>\\^_`"
            security_code = "".join(
                c.replace(c, "%" + c.encode("utf-8").hex()).upper()
                if c in special_chars
                else c
                for c in invoice.l10n_do_ecf_security_code or ""
            )
            qr_string += "CodigoSeguridad=%s" % security_code

            invoice.l10n_do_electronic_stamp = urls.url_quote_plus(qr_string, safe="%")

        (self - l10n_do_ecf_invoice).l10n_do_electronic_stamp = False

    # @api.constrains(
    #     "l10n_do_fiscal_number", "partner_id", "company_id", "posted_before"
    # )
    # def _l10n_do_check_unique_vendor_number(self):
    #     for rec in self.filtered(
    #             lambda inv: inv.l10n_do_fiscal_number
    #                         and inv.country_code == "DO"
    #                         and inv.l10n_latam_use_documents
    #                         and inv.is_purchase_document()
    #                         and inv.commercial_partner_id
    #     ):
    #         domain = [
    #             ("move_type", "=", rec.move_type),
    #             ("l10n_do_fiscal_number", "=", rec.l10n_do_fiscal_number),
    #             ("company_id", "=", rec.company_id.id),
    #             ("id", "!=", rec.id),
    #             ("commercial_partner_id", "=", rec.commercial_partner_id.id),
    #             ("state", "!=", "cancel"),
    #         ]
    #         if rec.search_count(domain):
    #             raise ValidationError(
    #                 _(
    #                     "Vendor bill Fiscal Number must be unique per vendor and company."
    #                 )
    #             )

    @api.depends("l10n_do_fiscal_number")
    def _compute_l10n_latam_document_number(self):
        l10n_do_recs = self.filtered(
            lambda x: x.country_code == "DO" and x.l10n_latam_use_documents
        )
        for rec in l10n_do_recs:
            rec.l10n_latam_document_number = rec.l10n_do_fiscal_number

        super(AccountMove, self - l10n_do_recs)._compute_l10n_latam_document_number()

    def button_cancel(self):
        fiscal_invoice = self.filtered(
            lambda inv: inv.country_code == "DO"
                        and inv.move_type[-6:] in ("nvoice", "refund")
                        and inv.l10n_latam_use_documents
        )
        not_ecf_fiscal_invoice = fiscal_invoice.filtered(lambda i: not i.is_ecf_invoice)

        if len(fiscal_invoice) > 1:
            raise ValidationError(
                _("You cannot cancel multiple fiscal invoices at a time.")
            )

        if not_ecf_fiscal_invoice and not self.env.user.has_group(
                "l10n_do_accounting.group_l10n_do_fiscal_invoice_cancel"
        ):
            raise AccessError(_("You are not allowed to cancel Fiscal Invoices"))

        if fiscal_invoice and not fiscal_invoice.posted_before:
            raise ValidationError(
                _(
                    "You cannot cancel a fiscal document that has not been posted before."
                )
            )

        if not_ecf_fiscal_invoice and not self.env.context.get(
                "skip_cancel_wizard", False
        ):
            action = (
                self.env.ref("l10n_do_accounting.action_account_move_cancel")
                .sudo()
                .read()[0]
            )
            action["context"] = {"default_move_id": fiscal_invoice.id}
            return action

        if fiscal_invoice:
            fiscal_invoice.button_draft()

        return super(AccountMove, self).button_cancel()

    def action_reverse(self):
        fiscal_invoice = self.filtered(
            lambda inv: inv.country_code == "DO"
                        and inv.move_type[-6:] in ("nvoice", "refund")
        )
        if fiscal_invoice and not self.env.user.has_group(
                "l10n_do_accounting.group_l10n_do_fiscal_credit_note"
        ):
            raise AccessError(_("You are not allowed to issue Fiscal Credit Notes"))

        return super(AccountMove, self).action_reverse()

    @api.onchange("l10n_latam_document_type_id", "l10n_latam_document_number")
    def _inverse_l10n_latam_document_number(self):
        for rec in self.filtered("l10n_latam_document_type_id"):
            if not rec.l10n_latam_document_number:
                rec.l10n_do_fiscal_number = ""
            else:
                document_type_id = rec.l10n_latam_document_type_id
                if document_type_id.l10n_do_ncf_type:
                    document_number = document_type_id._format_document_number(
                        rec.l10n_latam_document_number
                    )
                else:
                    document_number = rec.l10n_latam_document_number

                if rec.l10n_latam_document_number != document_number:
                    rec.l10n_latam_document_number = document_number
                rec.l10n_do_fiscal_number = document_number
        super(
            AccountMove, self.filtered(lambda m: m.country_code != "DO")
        )._inverse_l10n_latam_document_number()

    @api.model
    def _l10n_do_detect_document_type_from_number(self, raw_number):
        """Detecta el tipo de comprobante dominicano a partir de un NCF/e-NCF.

        Devuelve (tipo, número normalizado) o (vacío, False).
        """
        document_types = self.env["l10n_latam.document.type"]
        normalized_number = re.sub(r"[^A-Z0-9]", "", (raw_number or "").upper())
        ncf_match = re.search(
            r"(?:"
            r"E(?:31|32|33|34|41|43|44|45|46|47)\d{10}"
            r"|"
            r"B(?:01|02|03|04|11|12|13|14|15|16|17)\d{8}"
            r")(?!\d)",
            normalized_number,
        )
        if not ncf_match:
            return document_types, False
        detected_number = ncf_match.group(0)
        # El l10n_do del core trae E31-E34 sin l10n_do_ncf_type que duplican los
        # de este módulo: se excluyen.
        document_type = document_types.search(
            [
                ("country_id", "=", self.env.ref("base.do").id),
                ("doc_code_prefix", "=", detected_number[:3]),
                ("l10n_do_ncf_type", "!=", False),
            ],
            limit=1,
        )
        return document_type, (detected_number if document_type else False)

    def _l10n_do_get_detected_document_type(self, raw_number):
        """Tipo y NCF detectados para una compra en borrador cuyo NCF emite el
        proveedor; (vacío, False) si no aplica.

        Nunca aplica a ventas: una referencia de cliente no puede convertirse en
        el NCF de la compañía.
        """
        self.ensure_one()
        no_type = (self.env["l10n_latam.document.type"], False)
        if not (
            self.move_type in ("in_invoice", "in_refund")
            and self.state == "draft"
            and self.l10n_latam_use_documents
            and self.country_code == "DO"
        ):
            return no_type
        document_type, number = self._l10n_do_detect_document_type_from_number(
            raw_number
        )
        if (
            not document_type
            or document_type.l10n_do_ncf_type in L10N_DO_COMPANY_ISSUED_NCF_TYPES
            # nota de crédito solo en in_refund; factura/nota de débito en in_invoice
            or (document_type.internal_type == "credit_note")
            != (self.move_type == "in_refund")
        ):
            return no_type
        return document_type, number

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        for move in moves:
            if move.l10n_do_fiscal_number or not move.ref:
                continue
            document_type, number = move._l10n_do_get_detected_document_type(move.ref)
            if document_type:
                move.with_context(skip_l10n_do_ncf_detection=True).write({
                    "l10n_latam_document_type_id": document_type.id,
                    "l10n_latam_document_number": number,
                })
        return moves

    def write(self, vals):
        if self.env.context.get("skip_l10n_do_ncf_detection"):
            return super().write(vals)
        number_keys = {"l10n_latam_document_number", "l10n_do_fiscal_number"} & set(vals)
        if number_keys:
            raw_number = vals.get("l10n_latam_document_number") or vals.get(
                "l10n_do_fiscal_number"
            )
        else:
            raw_number = vals.get("ref")
        if not raw_number:
            return super().write(vals)

        # super().write ejecuta el inverse del número con el tipo ACTUAL y fallaría
        # por prefijo: el tipo detectado se añade a vals antes, no después.
        to_fix = {}
        detected_number = False
        for move in self:
            if not number_keys and move.l10n_latam_document_number:
                continue
            document_type, number = move._l10n_do_get_detected_document_type(
                raw_number
            )
            if not document_type or (
                number_keys and document_type == move.l10n_latam_document_type_id
            ):
                continue
            detected_number = number
            to_fix[document_type] = to_fix.get(document_type, self.browse()) | move
        if not to_fix:
            return super().write(vals)

        res = True
        fixed = self.browse()
        for document_type, moves in to_fix.items():
            fixed |= moves
            fixed_vals = dict(
                vals,
                l10n_latam_document_type_id=document_type.id,
                l10n_latam_document_number=detected_number,
            )
            if "l10n_do_fiscal_number" in number_keys:
                fixed_vals["l10n_do_fiscal_number"] = detected_number
            # El contexto evita re-detectar en las escrituras internas del inverse.
            res &= super(AccountMove, moves.with_context(
                skip_l10n_do_ncf_detection=True
            )).write(fixed_vals)
        rest = self - fixed
        if rest:
            res &= super(AccountMove, rest).write(vals)
        return res

    # Antes del inverse por orden alfabético: el tipo debe corregirse antes de que
    # el inverse valide el prefijo del número con el tipo anterior.
    @api.onchange("ref", "l10n_latam_document_number")
    def _detect_l10n_do_document_type_onchange(self):
        for move in self:
            raw_number = move.l10n_latam_document_number or move.ref
            if not raw_number:
                continue
            document_type, number = move._l10n_do_get_detected_document_type(
                raw_number
            )
            if not document_type:
                continue
            if document_type != move.l10n_latam_document_type_id:
                move.l10n_latam_document_type_id = document_type
            if move.l10n_latam_document_number != number:
                move.l10n_latam_document_number = number

    def _get_l10n_latam_documents_domain(self):
        self.ensure_one()
        if not (
                self.journal_id.l10n_latam_use_documents
                and self.journal_id.company_id.country_id == self.env.ref("base.do")
        ):
            return super()._get_l10n_latam_documents_domain()

        internal_types = ["debit_note"]
        if self.move_type in ["out_refund", "in_refund"]:
            internal_types.append("credit_note")
        else:
            internal_types.append("invoice")

        domain = [
            ("internal_type", "in", internal_types),
            ("country_id", "=", self.company_id.country_id.id),
        ]
        ncf_types = self.journal_id._get_journal_ncf_types(
            counterpart_partner=self.partner_id.commercial_partner_id, invoice=self
        )
        domain += [
            "|",
            ("l10n_do_ncf_type", "=", False),
            ("l10n_do_ncf_type", "in", ncf_types),
        ]
        codes = self.journal_id._get_journal_codes()
        if codes:
            domain.append(("code", "in", codes))
        # Odoo 20: l10n_do (core) trae sus propios tipos e-CF (l10n_do.ecf_31..34) sin
        # l10n_do_ncf_type, que duplican los de este módulo; se excluyen.
        core_types = self.env["ir.model.data"].sudo().search([
            ("module", "=", "l10n_do"),
            ("model", "=", "l10n_latam.document.type"),
        ]).mapped("res_id")
        if core_types:
            domain.append(("id", "not in", core_types))
        return domain

    # @api.constrains("move_type", "l10n_latam_document_type_id")
    # def _check_invoice_type_document_type(self):
    #     l10n_do_invoices = self.filtered(
    #         lambda inv: inv.country_code == "DO"
    #                     and inv.l10n_latam_use_documents
    #                     and inv.l10n_latam_document_type_id
    #                     and inv.state == "posted"
    #     )
    #     for rec in l10n_do_invoices:
    #         has_vat = bool(rec.partner_id.vat and bool(rec.partner_id.vat.strip()))
    #         l10n_latam_document_type = rec.l10n_latam_document_type_id
    #         if not has_vat and (
    #                 rec.amount_untaxed_signed >= 250000
    #                 or (
    #                         l10n_latam_document_type.is_vat_required
    #                         and rec.commercial_partner_id.l10n_do_dgii_tax_payer_type
    #                         != "non_payer"
    #                 )
    #         ):
    #             raise ValidationError(
    #                 _(
    #                     "A VAT is mandatory for this type of NCF. "
    #                     "Please set the current VAT of this client"
    #                 )
    #             )
    #     super(AccountMove, self - l10n_do_invoices)._check_invoice_type_document_type()


    @api.onchange("partner_id")


    def _onchange_partner_id(self):
        try:
            res = super(AccountMove, self)._onchange_partner_id()
        except TypeError as e:
            if "unhashable type: 'dict'" not in str(e):
                raise
            res = {}

        do_country = self.env.ref("base.do", raise_if_not_found=False)

        for move in self:
            if (
                    do_country
                    and self.env.company.country_id == do_country
                    and move.l10n_latam_document_type_id
                    and move.move_type == "in_invoice"
                    and move.partner_id
            ):
                move.l10n_do_expense_type = (
                    move.partner_id.l10n_do_expense_type
                    if not move.l10n_do_expense_type
                    else move.l10n_do_expense_type
                )

        return res


    def _reverse_move_vals(self, default_values, cancel=True):
        ctx = self.env.context
        amount = ctx.get("amount")
        percentage = ctx.get("percentage")
        refund_type = ctx.get("refund_type")
        reason = ctx.get("reason")
        l10n_do_ecf_modification_code = ctx.get("l10n_do_ecf_modification_code")

        res = super(AccountMove, self)._reverse_move_vals(
            default_values=default_values, cancel=cancel
        )
        if self.country_code != "DO":
            return res

        if self.country_code == "DO":
            res["l10n_do_origin_ncf"] = self.l10n_do_fiscal_number or self.ref
            res["l10n_do_ecf_modification_code"] = l10n_do_ecf_modification_code

        if refund_type in ("percentage", "fixed_amount"):
            price_unit = (
                amount
                if refund_type == "fixed_amount"
                else self.amount_untaxed * (percentage / 100)
            )
            res["line_ids"] = False
            res["invoice_line_ids"] = [
                (0, 0, {"name": reason or _("Refund"), "price_unit": price_unit})
            ]
        return res


    @api.depends("l10n_latam_document_type_id", "journal_id")
    def _compute_l10n_latam_manual_document_number(self):
        l10n_do_recs_with_journal_id = self.filtered(
            lambda x: x.journal_id
                      and x.journal_id.l10n_latam_use_documents
                      and x.l10n_latam_document_type_id
                      and x.country_code == "DO"
        )
        for move in l10n_do_recs_with_journal_id:
            move.l10n_latam_manual_document_number = (
                move._is_l10n_do_manual_document_number()
            )

            move.l10n_do_ncf_expiration_date = (
                move.journal_id.l10n_do_document_type_ids.filtered(
                    lambda doc: doc.l10n_latam_document_type_id
                                == move.l10n_latam_document_type_id
                ).l10n_do_ncf_expiration_date
            )

        super(
            AccountMove, self - l10n_do_recs_with_journal_id
        )._compute_l10n_latam_manual_document_number()


    def _is_l10n_do_manual_document_number(self):
        self.ensure_one()

        if self.reversed_entry_id:
            return self.reversed_entry_id.l10n_latam_manual_document_number

        return self.move_type in (
            "in_invoice",
            "in_refund",
        ) and (
            self.l10n_latam_document_type_id.l10n_do_ncf_type
            not in L10N_DO_COMPANY_ISSUED_NCF_TYPES
        )


    def _get_debit_line_tax(self, debit_date):
        if self.move_type == "out_invoice":
            return (
                self.company_id.account_sale_tax_id
                or self.env.ref("account.%s_tax_18_sale" % self.company_id.id)
                if (debit_date - self.invoice_date).days <= 30
                   and self.partner_id.l10n_do_dgii_tax_payer_type != "special"
                else self.env.ref("account.%s_tax_0_sale" % self.company_id.id) or False
            )
        else:
            return self.company_id.account_purchase_tax_id or self.env.ref(
                "account.%s_tax_0_purch" % self.company_id.id
            )


    def _post(self, soft=True):
        self._l10n_do_check_ecf_typed_number()
        res = super()._post(soft)

        l10n_do_invoices = self.filtered(
            lambda inv: inv.company_id.country_id == self.env.ref("base.do")
                        and inv.l10n_latam_use_documents
        )

        for invoice in l10n_do_invoices.filtered(
                lambda inv: inv.l10n_latam_document_type_id
        ):
            if not invoice.amount_total:
                raise UserError(_("Fiscal invoice cannot be posted with amount zero."))

        non_payer_type_invoices = l10n_do_invoices.filtered(
            lambda inv: not inv.partner_id.l10n_do_dgii_tax_payer_type
        )
        if non_payer_type_invoices:
            raise ValidationError(_("Fiscal invoices require partner fiscal type"))

        return res


    def _l10n_do_get_formatted_sequence(self):
        self.ensure_one()
        if not self.env.context.get("is_l10n_do_seq", False):
            starting_sequence = "%s/%04d/0000" % (
                self.journal_id.code,
                self.date.year,
            )
            if self.journal_id.refund_sequence and self.move_type in (
                    "out_refund",
                    "in_refund",
            ):
                starting_sequence = "R" + starting_sequence
            return starting_sequence

        document_type_id = self.l10n_latam_document_type_id
        return "%s%s" % (
            document_type_id.doc_code_prefix,
            "".zfill(
                10 if str(document_type_id.l10n_do_ncf_type).startswith("e-") else 8
            ),
        )


    def _get_starting_sequence(self):
        if (
                self.journal_id.l10n_latam_use_documents
                and self.country_code == "DO"
        ):
            return self._l10n_do_get_formatted_sequence()

        return super()._get_starting_sequence()


    def _get_last_sequence_domain(self, relaxed=False):
        # Odoo 20: el dominio es un objeto SQL (antes tupla where_string/params).
        self.ensure_one()
        if not self.env.context.get("is_l10n_do_seq", False):
            if self.l10n_latam_use_documents and self.country_code == "DO":
                # Equivale a quitar "sequence_prefix !~ anti_regex" del dominio base
                return super(
                    AccountMove, self.with_context(no_anti_regex=True)
                )._get_last_sequence_domain(relaxed)
            return super()._get_last_sequence_domain(relaxed)

        # Secuencia fiscal (NCF): sin filtro de diario; por tipo de documento y
        # compañía. El reinicio es "never", por lo que no aplica rango de fechas.
        if not self.date or not self.journal_id:
            return SQL("FALSE")
        condition = SQL(
            "name != '/' AND l10n_latam_document_type_id = %s AND company_id = %s"
            " AND l10n_do_sequence_prefix != '' AND l10n_do_sequence_prefix IS NOT NULL",
            self.l10n_latam_document_type_id.id or 0,
            self.company_id.id or False,
        )
        if self.journal_id.refund_sequence:
            if self.move_type in ("out_refund", "in_refund"):
                condition = SQL("%s AND move_type IN ('out_refund', 'in_refund')", condition)
            else:
                condition = SQL("%s AND move_type NOT IN ('out_refund', 'in_refund')", condition)
        elif self.journal_id.payment_sequence:
            if self.origin_payment_id or self.env.context.get("is_payment"):
                condition = SQL("%s AND origin_payment_id IS NOT NULL", condition)
            else:
                condition = SQL("%s AND origin_payment_id IS NULL", condition)
        if (
                not self.l10n_latam_manual_document_number
                and self.move_type != "in_refund"
        ):
            condition = SQL("%s AND move_type = %s", condition, self.move_type)
        else:
            condition = SQL("%s AND l10n_latam_manual_document_number = 'f'", condition)
        return condition


    @api.depends(lambda self: [self._l10n_do_sequence_field])
    def _compute_split_sequence(self):
        super(AccountMove, self)._compute_split_sequence()
        for record in self:
            sequence = record[record._l10n_do_sequence_field] or ""
            regex = re.sub(
                r"\?P<\w+>",
                "?:",
                record._l10n_do_sequence_fixed_regex.replace(r"?P<seq>", ""),
            )
            matching = re.match(regex, sequence)
            record.l10n_do_sequence_prefix = sequence[:3]
            record.l10n_do_sequence_number = (
                int(matching.group(1) or 0) if matching else 0
            )


    def _get_last_sequence(self, relaxed=False, with_prefix=None):
        if not self.env.context.get("is_l10n_do_seq", False):
            return super(AccountMove, self)._get_last_sequence(
                relaxed=relaxed, with_prefix=with_prefix
            )

        self.ensure_one()
        if (
                self._l10n_do_sequence_field not in self._fields
                or not self._fields[self._l10n_do_sequence_field].store
        ):
            raise ValidationError(
                _("%s is not a stored field", self._l10n_do_sequence_field)
            )
        condition = self._get_last_sequence_domain(relaxed)
        if self._origin.id:
            condition = SQL("%s AND id != %s", condition, self._origin.id)

        # Odoo 20: consulta con SQL (antes cadena formateada + diccionario de params)
        table = SQL.identifier(self._table)
        query = SQL(
            """
                UPDATE %(table)s SET write_date = write_date WHERE id = (
                    SELECT id FROM %(table)s
                    WHERE %(condition)s
                    AND l10n_do_sequence_prefix = (
                    SELECT l10n_do_sequence_prefix
                    FROM %(table)s WHERE %(condition)s
                    ORDER BY id DESC LIMIT 1)
                    ORDER BY l10n_do_sequence_number DESC
                    LIMIT 1
                )
                RETURNING %(field)s
            """,
            table=table,
            condition=condition,
            field=SQL.identifier(self._l10n_do_sequence_field),
        )

        self.flush_model(
            [
                self._l10n_do_sequence_field,
                "l10n_do_sequence_number",
                "l10n_do_sequence_prefix",
            ]
        )
        self.env.cr.execute(query)
        return (self.env.cr.fetchone() or [None])[0]


    def _get_sequence_format_param(self, previous):
        if not self.env.context.get("is_l10n_do_seq", False):
            if not previous and self.country_code == "DO":
                previous = self._get_starting_sequence()
            return super(AccountMove, self)._get_sequence_format_param(previous)

        regex = self._l10n_do_sequence_fixed_regex

        previous = previous or self._get_starting_sequence()
        match = re.match(regex, previous)
        if not match:
            match = re.match(regex, self._get_starting_sequence())
        format_values = match.groupdict()
        format_values["seq_length"] = len(format_values["seq"])
        format_values["seq"] = int(format_values.get("seq") or 0)

        placeholders = re.findall(r"(prefix\d|seq\d?)", regex)
        format = "".join(
            "{seq:0{seq_length}d}" if s == "seq" else "{%s}" % s for s in placeholders
        )
        return format, format_values


    def _set_next_sequence(self):
        self.ensure_one()

        if not self.env.context.get("is_l10n_do_seq", False):
            return super(AccountMove, self)._set_next_sequence()

        last_sequence = self._get_last_sequence()
        new = not last_sequence
        if new:
            last_sequence = (
                    self._get_last_sequence(relaxed=True) or self._get_starting_sequence()
            )

        format, format_values = self._get_sequence_format_param(last_sequence)
        if new:
            format_values["seq"] = 0
        format_values["seq"] = format_values["seq"] + 1

        if (
                self.env.context.get("prefetch_seq")
                or self.state != "draft"
                and not self[self._l10n_do_sequence_field]
        ):
            self[
                self._l10n_do_sequence_field
            ] = self.l10n_latam_document_type_id._format_document_number(
                format.format(**format_values)
            )
        self._compute_split_sequence()

    def _get_name_invoice_report(self):
        self.ensure_one()


        if self.country_code == "DO" and self.move_type in ("out_invoice", "out_refund"):
            return "l10n_do_accounting.report_invoice_document_inherited"

        return super()._get_name_invoice_report()


    # TODO: handle l10n_latam_invoice_document _compute_name() inheritance shit

    def unlink(self):
        if self.filtered(
                lambda inv: inv.is_purchase_document()
                            and inv.country_code == "DO"
                            and inv.l10n_latam_use_documents
                            and inv.posted_before
        ):
            raise UserError(
                _("You cannot delete fiscal invoice which have been posted before")
            )
        return super(AccountMove, self).unlink()


    # Extension of the _deduce_sequence_number_reset function to compute the `name` field according to the invoice
    # date and prevent the `l10n_latam_document_number` field from being reset
    @api.model
    def _deduce_sequence_number_reset(self, name):
        if (
                self.l10n_latam_use_documents
                and self.company_id.country_id.code == "DO"
                and self.posted_before
                and not self.env.context.get("is_l10n_do_seq", False)
        ):
            return "year"
        elif self.env.context.get("is_l10n_do_seq", False):
            return "never"
        else:
            "never"
        return super(AccountMove, self)._deduce_sequence_number_reset(name)
