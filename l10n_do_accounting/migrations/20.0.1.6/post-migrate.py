import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """El grupo de campos fiscales de contactos ya no implica Contabilidad /
    Administrador. Como el registro es noupdate, hay que quitar el vínculo a mano.

    En Odoo 20 la pertenencia a grupos se calcula (all_group_ids): quien tenía
    Administrador solo por este grupo lo pierde. No se le reasigna; se registra
    en el log para que un administrador decida si lo necesita.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    fiscal_group = env.ref(
        "l10n_do_accounting.group_l10n_do_edit_fiscal_partner",
        raise_if_not_found=False,
    )
    manager_group = env.ref("account.group_account_manager", raise_if_not_found=False)
    if not fiscal_group or not manager_group:
        return

    users_before = env["res.users"].search([
        ("all_group_ids", "in", fiscal_group.ids),
        ("all_group_ids", "in", manager_group.ids),
    ])

    fiscal_group.implied_ids = [(3, manager_group.id)]

    env.invalidate_all()
    lost_users = users_before.filtered(
        lambda u: manager_group not in u.all_group_ids
    )
    if lost_users:
        _logger.warning(
            "Usuarios con 'Puede modificar campos fiscales de contactos' que "
            "perdieron Contabilidad / Administrador (lo tenían solo por ese "
            "grupo); reasignarlo si lo necesitan: %s",
            ", ".join(f"{u.login} (id {u.id})" for u in lost_users),
        )
