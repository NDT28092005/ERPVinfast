from odoo import models, fields, api

class ResUsers(models.Model):
    _inherit = 'res.users'

    employee_cars_count = fields.Integer(
        string="Employee Cars Count",
        compute="_compute_employee_cars_count",
        store=False,
        help="Number of vehicles assigned to this user (compatibility field)."
    )

    @api.depends('partner_id')
    def _compute_employee_cars_count(self):
        for user in self:
            if user.partner_id:
                # Count vehicles where driver_id matches user's partner_id
                user.employee_cars_count = self.env['fleet.vehicle'].search_count([
                    ('driver_id', '=', user.partner_id.id)
                ])
            else:
                user.employee_cars_count = 0