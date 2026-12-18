from odoo import models, api, fields, _
from odoo.exceptions import UserError


class AccountMoveReversal(models.TransientModel):
    _inherit = "account.move.reversal"

    @api.model
    def _get_l10n_do_refund_type_selection(self):
        selection = [
            ("full_refund", _("Full Refund")),
            ("percentage", _("Percentage")),
            ("fixed_amount", _("Amount")),
        ]

        return selection

    @api.model
    def _get_default_l10n_do_refund_type(self):
        return "full_refund"

    @api.model
    def _get_refund_action_selection(self):
        return [
            ("draft_refund", _("Partial Refund")),
            ("apply_refund", _("Full Refund")),
        ]

    @api.model
    def _default_account(self):
        move_type = self.env.context.get("move_type")
        journal = (
            self.env["account.move"]
            .with_context(
                default_type=move_type, default_company_id=self.env.company.id
            )
            ._get_default_journal()
        )
        if move_type in ("out_invoice", "in_refund"):
            return journal.default_credit_account_id.id
        return journal.default_debit_account_id.id

    country_code = fields.Char(
        related="company_id.country_code",
        help="Technical field used to hide/show fields regarding the localization",
    )
    l10n_do_refund_type = fields.Selection(
        selection=_get_l10n_do_refund_type_selection,
        default=_get_default_l10n_do_refund_type,
    )
    l10n_do_percentage = fields.Float("Percentage")
    l10n_do_amount = fields.Float("Amount")
    l10n_do_ecf_modification_code = fields.Selection(
        selection=lambda self: self.env[
            "account.move"
        ]._get_l10n_do_ecf_modification_code(),
        string="e-CF Modification Code",
        copy=False,
    )
    is_ecf_invoice = fields.Boolean(
        string="Is Electronic Invoice",
    )

    @api.depends(
        "l10n_latam_document_type_id", "country_code", "l10n_latam_use_documents"
    )
    def _compute_l10n_latam_manual_document_number(self):
        self.l10n_latam_manual_document_number = False
        l10n_do_recs = self.filtered(
            lambda r: r.move_ids
            and r.l10n_latam_use_documents
            and r.country_code == "DO"
        )
        for rec in l10n_do_recs:
            move = rec.move_ids[0]
            rec.l10n_latam_manual_document_number = (
                move.l10n_latam_manual_document_number
            )

        super(
            AccountMoveReversal, self - l10n_do_recs
        )._compute_l10n_latam_manual_document_number()

    # @api.onchange("l10n_do_refund_type")
    # def onchange_l10n_do_refund_type(self):
    #     if self.l10n_do_refund_type != "full_refund":
    #         self.refund_method = "refund"

    # @api.onchange("l10n_do_refund_action")
    # def onchange_refund_action(self):
    #     if self.l10n_do_refund_action == "apply_refund":
    #         self.refund_method = "cancel"
    #     else:
    #         self.refund_method = "refund"

    def _prepare_default_reversal(self, move):
        result = super(AccountMoveReversal, self)._prepare_default_reversal(move)

        if self.country_code == "DO":
            result.update(
                {
                    "l10n_do_ecf_modification_code": self.l10n_do_ecf_modification_code,
                    "l10n_latam_document_number": self.l10n_latam_document_number,
                    "l10n_do_origin_ncf": move.l10n_do_fiscal_number or move.ref,
                    "l10n_do_expense_type": move.l10n_do_expense_type,
                    "l10n_do_income_type": move.l10n_do_income_type,
                    "invoice_origin": move.name,
                }
            )

            if self.l10n_do_refund_type != "full_refund":
                result.update(
                    {
                        "l10n_latam_document_type_id": self.l10n_latam_document_type_id.id,
                        "line_ids": [(5, 0, 0)],
                    }
                )

                result["invoice_line_ids"] = self._l10n_do_get_partial_refund_lines(
                    move
                )

        return result

    def reverse_moves(self, is_modify=False):
        previous = self.move_ids.reversal_move_ids
        action = super().reverse_moves(is_modify=is_modify)
        if is_modify:
            # La nota se confirma dentro de _reverse_moves: la primera de un tipo
            # no tendría número (debe digitarse). Se excluyen los e-CF, que puede
            # numerar el proveedor después.
            for note in self.move_ids.reversal_move_ids - previous:
                if (
                    note.state == "posted"
                    and note.country_code == "DO"
                    and note.l10n_latam_use_documents
                    and note.l10n_latam_document_type_id
                    and note.move_type in ("out_refund", "in_refund")
                    and not note.is_ecf_invoice
                    and not note.l10n_latam_manual_document_number
                    and not note.l10n_do_fiscal_number
                ):
                    raise UserError(
                        _(
                            "The credit note cannot be created and confirmed in "
                            "one step: it is the first %(type)s document (or a new "
                            "expiration date was set), so its fiscal number must "
                            "be typed in. Use the \"Reverse\" button (it creates "
                            "a draft), type the number, confirm it and then "
                            "create the new invoice.",
                            type=note.l10n_latam_document_type_id.display_name,
                        )
                    )
        return action

    def _l10n_do_get_partial_refund_lines(self, move):
        """Líneas de la nota parcial: una por conjunto de impuestos de la factura.

        La base sale de price_unit * quantity * descuento y no de price_subtotal,
        para que valga también con impuestos incluidos en el precio.
        """
        bases = {}
        for line in move.invoice_line_ids.filtered(
            lambda l: l.display_type == "product"
        ):
            key = tuple(sorted(line.tax_ids.ids))
            bases[key] = bases.get(key, 0.0) + (
                line.price_unit * line.quantity * (1 - line.discount / 100)
            )
        if self.l10n_do_refund_type == "fixed_amount":
            ratio = (
                self.l10n_do_amount / move.amount_untaxed
                if move.amount_untaxed
                else 0.0
            )
        else:
            ratio = self.l10n_do_percentage / 100
        currency = move.currency_id
        amounts = {key: currency.round(base * ratio) for key, base in bases.items()}
        if amounts:
            # La diferencia de redondeo va a la última línea.
            last = list(amounts)[-1]
            amounts[last] = currency.round(
                amounts[last]
                + currency.round(sum(bases.values()) * ratio)
                - sum(amounts.values())
            )
        lines = {key: amount for key, amount in amounts.items() if amount}
        if not lines:
            key = list(amounts)[-1] if amounts else ()
            lines = {key: amounts.get(key, 0.0)}
        return [
            (
                0,
                0,
                {
                    "name": self.reason or _("Credit"),
                    "quantity": 1,
                    "price_unit": amount,
                    "tax_ids": [(6, 0, list(key))],
                },
            )
            for key, amount in lines.items()
        ]

    @api.depends("move_ids", "journal_id")
    def _compute_document_type(self):
        self.l10n_latam_available_document_type_ids = False
        self.l10n_latam_document_type_id = False
        self.l10n_latam_use_documents = False
        do_wizard = self.filtered(
            lambda w: w.journal_id
            and w.journal_id.l10n_latam_use_documents
            and w.country_code == "DO"
        )
        for record in do_wizard:
            if len(record.move_ids) > 1:
                move_ids_use_document = record.move_ids._origin.filtered(
                    lambda move: move.l10n_latam_use_documents
                )
                if move_ids_use_document:
                    raise UserError(
                        _(
                            "You can only reverse documents with legal invoicing documents from Latin America "
                            "one at a time.\nProblematic documents: %s"
                        )
                        % ", ".join(move_ids_use_document.mapped("name"))
                    )
            else:
                record.write(
                    {
                        "l10n_latam_use_documents": record.journal_id.l10n_latam_use_documents,
                        "is_ecf_invoice": record.company_id.l10n_do_ecf_issuer,
                    }
                )

            if record.l10n_latam_use_documents:
                refund = record.env["account.move"].new(
                    {
                        "move_type": record._reverse_type_map(
                            record.move_ids.move_type
                        ),
                        "journal_id": record.journal_id.id,
                        "partner_id": record.move_ids.partner_id.id,
                        "company_id": record.move_ids.company_id.id,
                    }
                )
                record.l10n_latam_document_type_id = refund.l10n_latam_document_type_id
                record.l10n_latam_available_document_type_ids = (
                    refund.l10n_latam_available_document_type_ids
                )
        super(AccountMoveReversal, self - do_wizard)._compute_document_type()
