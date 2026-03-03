import json
import logging

from odoo import models, fields, api
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class VinfastBatteryLog(models.Model):
    _name = 'vinfast.battery.log'
    _description = 'VinFast Battery ODO Log'
    _order = 'log_date desc, id desc'

    vehicle_id = fields.Many2one('fleet.vehicle', required=True, ondelete='cascade')
    vin = fields.Char(string='VIN', required=True, index=True)
    payload = fields.Json(string='Raw payload')
    odo_reading = fields.Float(required=True)
    previous_odo = fields.Float(string='Previous ODO', readonly=True)
    log_date = fields.Datetime(default=fields.Datetime.now, required=True, index=True)
    month_start = fields.Date(string='Period', compute='_compute_month_period', store=True)
    km_monthly = fields.Float(string='Km (period)', readonly=True)
    policy_id = fields.Many2one('vinfast.battery.policy', readonly=True)
    currency_id = fields.Many2one('res.currency', readonly=True)
    amount_base = fields.Monetary(currency_field='currency_id', readonly=True)
    amount_extra = fields.Monetary(currency_field='currency_id', readonly=True)
    amount_total = fields.Monetary(currency_field='currency_id', readonly=True)
    processed_date = fields.Datetime(readonly=True)
    invoice_id = fields.Many2one('account.move', readonly=True, copy=False)
    state = fields.Selection([
        ('draft', 'Received'),
        ('validated', 'Validated'),
        ('invoiced', 'Invoiced'),
        ('error', 'Error'),
    ], default='draft')
    error_message = fields.Char(string='Processing error')

    @api.onchange('vehicle_id')
    def _onchange_vehicle_id(self):
        if self.vehicle_id:
            self.vin = self.vehicle_id.vin_sn

    @api.depends('log_date')
    def _compute_month_period(self):
        for record in self:
            if record.log_date:
                dt_value = fields.Datetime.to_datetime(record.log_date)
                record.month_start = dt_value.date().replace(day=1)
            else:
                record.month_start = False

    @api.constrains('odo_reading')
    def _check_positive_odo(self):
        for rec in self:
            if rec.odo_reading < 0:
                raise ValidationError('ODO reading must be positive.')

    def _get_previous_valid_log(self):
        self.ensure_one()
        domain = [
            ('vehicle_id', '=', self.vehicle_id.id),
            ('id', '!=', self.id),
            ('state', 'in', ['validated', 'invoiced']),
        ]
        return self.search(domain, order='log_date desc, id desc', limit=1)

    def _get_last_invoiced_log(self):
        """Get the last invoiced log for this vehicle (to calculate km from that point)"""
        self.ensure_one()
        domain = [
            ('vehicle_id', '=', self.vehicle_id.id),
            ('id', '!=', self.id),
            ('state', '=', 'invoiced'),
            ('invoice_id', '!=', False),
        ]
        return self.search(domain, order='log_date desc, id desc', limit=1)

    def _get_total_km_since_last_invoice(self):
        """Calculate total km since last invoice (for the current period)"""
        self.ensure_one()
        last_invoiced = self._get_last_invoiced_log()
        
        if last_invoiced:
            # Calculate from last invoiced log's ODO
            start_odo = last_invoiced.odo_reading
        else:
            # No previous invoice in this period, get the first log in current month
            # to calculate total km from start of period
            period_start = self.month_start or fields.Datetime.to_datetime(self.log_date).date().replace(day=1)
            
            # Find first log in this period
            first_log_in_period = self.search([
                ('vehicle_id', '=', self.vehicle_id.id),
                ('month_start', '=', period_start),
                ('id', '!=', self.id),
            ], order='log_date asc, id asc', limit=1)
            
            if first_log_in_period:
                # Get the ODO before the first log in this period
                prev_log = first_log_in_period._get_previous_valid_log()
                start_odo = prev_log.odo_reading if prev_log else 0.0
            else:
                # This is the first log in this period
                prev_log = self._get_previous_valid_log()
                start_odo = prev_log.odo_reading if prev_log else 0.0
        
        # Current ODO minus start ODO = total km since last invoice
        total_km = max(self.odo_reading - start_odo, 0.0)
        return total_km

    def _prepare_invoice_vals(self, partner, description, amount):
        self.ensure_one()
        invoice_date = fields.Datetime.to_datetime(self.log_date).date() if self.log_date else fields.Date.context_today(self)
        return {
            'move_type': 'out_invoice',
            'invoice_origin': f'VF-IoT/{self.vin}',
            'invoice_date': invoice_date,
            'partner_id': partner.id,
            'invoice_line_ids': [(0, 0, {
                'name': description,
                'quantity': 1.0,
                'price_unit': amount,
            })],
        }

    def _process_single_log(self):
        self.ensure_one()
        vehicle = self.vehicle_id
        policy = vehicle.battery_policy_id

        if not policy:
            self.write({
                'state': 'error',
                'error_message': 'Vehicle has no battery policy.',
            })
            return

        partner = vehicle.driver_id or vehicle.partner_id or vehicle.company_id.partner_id
        if not partner:
            self.write({
                'state': 'error',
                'error_message': 'Vehicle has no partner to invoice.',
            })
            return

        # Calculate total km since last invoice
        total_km_since_last_invoice = self._get_total_km_since_last_invoice()

        # Check if threshold is reached
        km_limit = policy.km_limit
        threshold_reached = total_km_since_last_invoice >= km_limit

        prev_log = self._get_previous_valid_log()
        prev_odo = prev_log.odo_reading if prev_log else 0.0
        km_delta = max(self.odo_reading - prev_odo, 0.0)

        base_amt, extra_amt, total_amt, extra_km = policy.compute_amounts(total_km_since_last_invoice)

        # Description
        period_start = self.month_start or fields.Datetime.to_datetime(self.log_date).date().replace(day=1)
        description = (
            f'Battery rental - Period {period_start.strftime("%Y-%m")} - '
            f'Total: {total_km_since_last_invoice:.2f} km '
            f'(Limit: {km_limit:.2f} km, Extra: {extra_km:.2f} km)'
        )

        # Create the invoice
        invoice_vals = self._prepare_invoice_vals(partner, description, total_amt)
        invoice = self.env['account.move'].sudo().create(invoice_vals)
        invoice.action_post()
        invoice.message_post(body='VinFast IoT battery invoice generated automatically.')

        # Update log
        self.write({
            'policy_id': policy.id,
            'currency_id': policy.currency_id.id,
            'previous_odo': prev_odo,
            'km_monthly': total_km_since_last_invoice,
            'amount_base': base_amt,
            'amount_extra': extra_amt,
            'amount_total': total_amt,
            'processed_date': fields.Datetime.now(),
            'invoice_id': invoice.id,
            'state': 'invoiced',
            'error_message': False,
        })

        _logger.info(
            'VinFast log %s invoiced for %s (Total km: %s, Extra km: %s, Limit: %s)',
            self.id, total_amt, total_km_since_last_invoice, extra_km, km_limit
        )

    def action_validate(self):
        for rec in self:
            if rec.state != 'draft':
                continue
            rec.write({'state': 'validated'})

    def action_mark_error(self, message):
        self.write({
            'state': 'error',
            'error_message': message,
        })

    @api.model
    def _cron_process_logs(self, limit=200):
        logs = self.search([('state', '=', 'draft')], order='log_date asc, id asc', limit=limit)
        logs._process_batch()

    def _process_batch(self):
        for rec in self:
            try:
                rec._process_single_log()
            except Exception as exc:
                _logger.exception('Error while processing log %s', rec.id)
                rec.action_mark_error(str(exc))

    def create(self, vals):
        if vals.get('payload') and isinstance(vals['payload'], str):
            try:
                vals['payload'] = json.loads(vals['payload'])
            except Exception:
                # keep original string if it isn't valid JSON
                pass
        return super().create(vals)