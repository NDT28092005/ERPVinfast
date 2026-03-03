from odoo import models, fields, api

class MrpWorkorder(models.Model):
    _inherit = "mrp.workorder"

    wc_state = fields.Selection(
        related="workcenter_id.working_state",
        store=True,
        string="Workcenter Status"
    )
