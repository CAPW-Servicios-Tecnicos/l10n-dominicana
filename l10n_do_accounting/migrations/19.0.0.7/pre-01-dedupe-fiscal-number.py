"""Free duplicated NCF held by cancelled invoices before the unique indexes exist.

In 17.0 the partial unique indexes on ``l10n_do_fiscal_number`` were disabled, so
databases may contain the same NCF on a cancelled invoice and on the invoice
that replaced it. ``AccountMove._auto_init`` creates those indexes in 19.0 and
the upgrade fails with a UniqueViolation.

For every group that would violate one of the indexes, the NCF is removed only
from cancelled invoices (keeping the oldest one if the whole group is
cancelled). The original NCF is kept in the invoice chatter. Groups with more
than one non-cancelled invoice are not touched: they need a manual review.
"""
import logging

_logger = logging.getLogger(__name__)

# Same partitions and conditions as the indexes created in AccountMove._auto_init
INDEX_GROUPS = {
    "sales": (
        "l10n_do_fiscal_number, company_id",
        "move_type NOT IN ('in_invoice', 'in_refund')",
    ),
    "purchase_manual": (
        "l10n_do_fiscal_number, commercial_partner_id, company_id",
        "move_type IN ('in_invoice', 'in_refund') "
        "AND l10n_latam_manual_document_number IS TRUE",
    ),
    "purchase_internal": (
        "l10n_do_fiscal_number, company_id",
        "move_type IN ('in_invoice', 'in_refund', 'in_receipt') "
        "AND l10n_latam_manual_document_number IS FALSE",
    ),
}


def _column_exists(cr, table, column):
    cr.execute(
        """
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = %s AND column_name = %s
        """,
        (table, column),
    )
    return bool(cr.fetchone())


def migrate(cr, version):
    if not version:
        return
    for column in ("l10n_do_fiscal_number", "l10n_latam_manual_document_number"):
        if not _column_exists(cr, "account_move", column):
            return
    cr.execute(
        "SELECT 1 FROM pg_indexes WHERE indexname = 'account_move_unique_l10n_do_fiscal_number_sales'"
    )
    if cr.fetchone():
        return

    for key, (partition, condition) in INDEX_GROUPS.items():
        cr.execute(
            f"""
            WITH dup AS (
                SELECT id, state, l10n_do_fiscal_number,
                       COUNT(*) OVER w AS total,
                       COUNT(*) FILTER (WHERE state != 'cancel') OVER w AS active,
                       ROW_NUMBER() OVER (PARTITION BY {partition} ORDER BY id) AS rn
                  FROM account_move
                 WHERE l10n_latam_document_type_id IS NOT NULL
                   AND {condition}
                   AND l10n_do_fiscal_number IS NOT NULL
                   AND l10n_do_fiscal_number <> ''
                WINDOW w AS (PARTITION BY {partition})
            )
            SELECT id, l10n_do_fiscal_number, active
              FROM dup
             WHERE total > 1
               AND state = 'cancel'
               AND (active > 0 OR rn > 1)
            """
        )
        rows = cr.fetchall()
        if not rows:
            continue
        ids = [r[0] for r in rows]
        _logger.warning(
            "l10n_do_accounting: freeing duplicated NCF (%s) on cancelled moves %s",
            key, [(r[0], r[1]) for r in rows],
        )
        cr.execute(
            """
            INSERT INTO mail_message (model, res_id, message_type, body, date,
                                      create_uid, write_uid, create_date, write_date)
            SELECT 'account.move', id, 'notification',
                   '<p>Migración a 19.0: se liberó el NCF duplicado <b>'
                   || l10n_do_fiscal_number || '</b> de esta factura cancelada.</p>',
                   now() at time zone 'UTC', 1, 1,
                   now() at time zone 'UTC', now() at time zone 'UTC'
              FROM account_move WHERE id = ANY(%s)
            """,
            (ids,),
        )
        cr.execute(
            "UPDATE account_move SET l10n_do_fiscal_number = NULL WHERE id = ANY(%s)",
            (ids,),
        )

    # Report what is left, so a failing upgrade points to the records to review
    for key, (partition, condition) in INDEX_GROUPS.items():
        cr.execute(
            f"""
            SELECT {partition}, array_agg(id ORDER BY id)
              FROM account_move
             WHERE l10n_latam_document_type_id IS NOT NULL
               AND {condition}
               AND l10n_do_fiscal_number IS NOT NULL
               AND l10n_do_fiscal_number <> ''
             GROUP BY {partition}
            HAVING COUNT(*) > 1
            """
        )
        for row in cr.fetchall():
            _logger.error(
                "l10n_do_accounting: duplicated NCF (%s) needs manual review: %s", key, row
            )
