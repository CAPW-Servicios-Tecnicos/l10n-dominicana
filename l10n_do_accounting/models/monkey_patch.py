from odoo import models, api


class AccountMove(models.Model):
    _inherit = "account.move"

    @api.depends(
        "posted_before", "state", "journal_id", "date", "move_type", "origin_payment_id"
    )
    def _compute_name(self):
        # Solo los asientos de compañías dominicanas usan la numeración fiscal
        # de RD; el resto conserva la numeración nativa de Odoo 19 (que no
        # numera definitivamente los borradores).
        do_moves = self.filtered(lambda m: m.country_code == "DO")
        other_moves = self - do_moves
        # El núcleo ordena por fecha: con asientos con y sin fecha mezclados
        # lanzaría TypeError (bool < date), por eso se delegan por separado.
        other_dated = other_moves.filtered("date")
        other_undated = other_moves - other_dated
        if other_undated:
            super(AccountMove, other_undated)._compute_name()
        if other_dated:
            super(AccountMove, other_dated)._compute_name()
        if not do_moves:
            return

        # Bypass para IDs temporales (NewId) - No pueden generar secuencias fiscales
        # ya que los métodos SQL posteriores requieren IDs enteros reales
        do_moves = do_moves.filtered(lambda m: isinstance(m.id, int))
        # Un asiento sin fecha no puede compararse con los que sí la tienen
        # (TypeError bool < date): se procesan aparte, al principio.
        dated_moves = do_moves.filtered("date")
        undated_moves = do_moves - dated_moves
        self = undated_moves + dated_moves.sorted(
            lambda m: (m.date, m.ref or "", m._origin.id or 0)
        )

        for move in self:
            if move.state == "cancel":
                continue

            move_has_name = move.name and move.name != "/"
            if move_has_name or move.state != "posted":
                if not move.posted_before and not move._sequence_matches_date():
                    if move._get_last_sequence():
                        move.name = False
                        continue
                else:
                    if (
                        move_has_name
                        and move.posted_before
                        or not move_has_name
                        and move._get_last_sequence()
                    ):
                        continue
            if move.date and (not move_has_name or not move._sequence_matches_date()):
                move._set_next_sequence()

        self.filtered(lambda m: not m.name and not m.quick_edit_mode).name = "/"
        self._inverse_name()

        for move in self.filtered(
            lambda x: x.country_code == "DO"
            # No numerar asientos de conciliación bancaria
            and x.move_type in ("out_invoice", "out_refund", "in_invoice", "in_refund")
            and x.l10n_latam_use_documents
            and x.l10n_latam_document_type_id
            and not x.l10n_latam_manual_document_number
            # e-CF que numera la compañía: el primero vacío también se asigna
            and (not x.l10n_do_enable_first_sequence or x.l10n_do_ecf_auto_number)
            and x.state == "posted"
            and not x.l10n_do_fiscal_number
        ):
            move.with_context(is_l10n_do_seq=True)._set_next_sequence()
