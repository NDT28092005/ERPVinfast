from odoo import models, fields, api


class FleetVehicle(models.Model):
    _inherit = 'fleet.vehicle'

    battery_policy_id = fields.Many2one(
        'vinfast.battery.policy',
        string='Battery Policy',
        help='Pricing policy used for IoT battery invoices.'
    )

    # Ensure license_plate field exists (it should be in fleet module, but adding as safety)
    # This field is defined in fleet module, but we ensure it exists here to avoid errors
    # if there are any module loading order issues
    license_plate = fields.Char(
        string='License Plate',
        tracking=True,
        help='License plate number of the vehicle.',
    )

    # Compatibility field to avoid "Unknown field mobility_card" errors
    # if some views/searches reference this field.
    mobility_card = fields.Char(
        string='Mobility Card',
        help='Identifier of the mobility card associated to this vehicle (compatibility field).',
    )

    # Compatibility field to avoid "Unknown field driver_employee_id" errors
    # if some views/searches reference this field (used when HR module is installed).
    driver_employee_id = fields.Many2one(
        'hr.employee',
        string='Driver Employee',
        compute='_compute_driver_employee_id',
        store=False,
        help='Employee assigned as driver (compatibility field - links driver_id to hr.employee if available).'
    )

    # Compatibility field to avoid "Unknown field future_driver_employee_id" errors
    # if some views/searches reference this field (used when HR module is installed).
    future_driver_employee_id = fields.Many2one(
        'hr.employee',
        string='Future Driver Employee',
        compute='_compute_future_driver_employee_id',
        store=False,
        help='Future employee assigned as driver (compatibility field - links future_driver_id to hr.employee if available).'
    )

    @api.depends('driver_id')
    def _compute_driver_employee_id(self):
        """Compute driver_employee_id from driver_id if HR module is available."""
        for vehicle in self:
            vehicle.driver_employee_id = False
            if vehicle.driver_id:
                try:
                    # Check if hr.employee model exists (HR module installed)
                    if 'hr.employee' in self.env.registry:
                        # Try to find employee linked to driver's partner
                        employee = self.env['hr.employee'].search([
                            ('work_contact_id', '=', vehicle.driver_id.id)
                        ], limit=1)
                        if employee:
                            vehicle.driver_employee_id = employee.id
                except Exception:
                    # If HR module not installed or any error, leave as False
                    pass

    @api.depends('future_driver_id')
    def _compute_future_driver_employee_id(self):
        """Compute future_driver_employee_id from future_driver_id if HR module is available."""
        for vehicle in self:
            vehicle.future_driver_employee_id = False
            # Check if future_driver_id field exists on the model
            if hasattr(vehicle, 'future_driver_id') and vehicle.future_driver_id:
                try:
                    # Check if hr.employee model exists (HR module installed)
                    if 'hr.employee' in self.env.registry:
                        # Try to find employee linked to future driver's partner
                        employee = self.env['hr.employee'].search([
                            ('work_contact_id', '=', vehicle.future_driver_id.id)
                        ], limit=1)
                        if employee:
                            vehicle.future_driver_employee_id = employee.id
                except Exception:
                    # If HR module not installed or any error, leave as False
                    pass

