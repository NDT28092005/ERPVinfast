from odoo import api, models, fields
from odoo.exceptions import ValidationError

class VinfastBatteryPolicy(models.Model):
    _name = 'vinfast.battery.policy'
    _description = 'Battery Billing Policy'

    name = fields.Char(required=True)
    km_limit = fields.Float(
        string='Monthly Km quota',
        default=1500.0,
        help='Distance included in the base price each month.'
    )
    base_price = fields.Monetary(
        string='Base charge',
        currency_field='currency_id',
        required=True,
        help='Amount billed when the monthly distance stays below the quota.'
    )
    extra_price = fields.Monetary(
        string='Extra per km',
        currency_field='currency_id',
        required=True,
        help='Price charged for every km above the quota.'
    )
    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        required=True,
        default=lambda self: self.env.company.currency_id.id
    )

    @api.constrains('km_limit', 'base_price', 'extra_price')
    def _check_positive_values(self):
        for rec in self:
            if rec.km_limit < 0:
                raise ValidationError('Km quota must be positive.')
            if rec.base_price < 0 or rec.extra_price < 0:
                raise ValidationError('Pricing values must be positive.')

    def compute_amounts(self, km):
        """Return tuple (base_amount, extra_amount, total, km_excess)."""
        self.ensure_one()
        extra_km = max(km - self.km_limit, 0)
        base_amount = self.base_price
        extra_amount = extra_km * self.extra_price
        total = base_amount + extra_amount
        return base_amount, extra_amount, total, extra_km