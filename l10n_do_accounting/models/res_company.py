from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_do_dgii_start_date = fields.Date("Activities Start Date")
    l10n_do_ecf_issuer = fields.Boolean(
        "Is e-CF issuer",
        help="When activating this field, NCF issuance is disabled.",
    )
    l10n_do_ecf_deferred_submissions = fields.Boolean(
        "Deferred submissions",
        help="Identify taxpayers who have been previously authorized "
        "to have sales through offline mobile devices such as "
        "sales with Handheld, enter others.",
    )

    def _localization_use_documents(self):
        """Dominican localization uses documents"""
        self.ensure_one()
        return (
            True
            if self.country_id == self.env.ref("base.do")
            else super()._localization_use_documents()
        )

    def _l10n_do_get_itbis_tax_groups(self):
        """Grupos de impuesto ITBIS de la compañía.

        Odoo 20 dividió el grupo único ``tax_group_itbis`` de l10n_do en
        ``tax_group_itbis_18``, ``tax_group_itbis_16``, ``tax_group_itbis_tax_0`` y
        ``tax_group_itbis_0`` (Exento). Se incluye también el xmlid antiguo por si
        la base viene migrada de una versión anterior.
        """
        self.ensure_one()
        groups = self.env["account.tax.group"]
        for suffix in ("itbis", "itbis_18", "itbis_16", "itbis_tax_0", "itbis_0"):
            groups |= self.env.ref(
                "account.%s_tax_group_%s" % (self.id, suffix), raise_if_not_found=False
            ) or groups.browse()
        return groups

    def _l10n_do_get_itbis_withholding_tax_groups(self):
        """Grupos ITBIS más el de retenciones.

        En Odoo 20 los impuestos de retención de ITBIS están en ``tax_group_ret``.
        Se mantiene aparte de ``_l10n_do_get_itbis_tax_groups`` para no contar doble
        en l10n_do_accounting_plus.
        """
        self.ensure_one()
        groups = self._l10n_do_get_itbis_tax_groups()
        group_ret = self.env.ref(
            "account.%s_tax_group_ret" % self.id, raise_if_not_found=False
        )
        return groups | group_ret if group_ret else groups
