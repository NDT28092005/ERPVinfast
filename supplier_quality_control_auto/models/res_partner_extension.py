# -*- coding: utf-8 -*-
from odoo import models, fields, api


class ResPartnerExtension(models.Model):
    _inherit = 'res.partner'

    x_supplier_quality_rank = fields.Integer(
        string='⭐ Supplier Quality Rank',
        default=10,
        copy=False,
        store=True,
        tracking=True,
        help='Rank chất lượng của supplier (0-10). Rank cao hơn = supplier tốt hơn. '
             'Rank sẽ tự động giảm khi error rate > 10% trong quá trình nhận hàng. '
             'Field này riêng biệt với supplier_rank mặc định của Odoo.'
    )

