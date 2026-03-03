from odoo import fields
from odoo.tests.common import TransactionCase


class TestVinfastApi(TransactionCase):

    def setUp(self):
        super().setUp()

        self.partner = self.env['res.partner'].create({
            'name': 'Test Partner',
            'email': 'test@example.com',
        })
        self.vehicle_model = self.env['fleet.vehicle.model'].create({
            'name': 'VF Test Model',
        })
        self.currency = self.env.company.currency_id
        self.policy = self.env['vinfast.battery.policy'].create({
            'name': 'Test Policy',
            'km_limit': 1000,
            'base_price': 2000000,
            'extra_price': 1000,
            'currency_id': self.currency.id,
        })
        self.vehicle = self.env['fleet.vehicle'].create({
            'name': 'Test Vehicle',
            'vin_sn': 'VIN_TEST_001',
            'model_id': self.vehicle_model.id,
            'battery_policy_id': self.policy.id,
            'driver_id': self.partner.id,
        })

    def test_log_processing_creates_invoice(self):
        log = self.env['vinfast.battery.log'].create({
            'vehicle_id': self.vehicle.id,
            'vin': 'VIN_TEST_001',
            'odo_reading': 1200,
            'payload': {'vin': 'VIN_TEST_001', 'odo': 1200},
            'log_date': fields.Datetime.now(),
        })

        self.env['vinfast.battery.log']._cron_process_logs()
        log.invalidate_cache()

        self.assertEqual(log.state, 'invoiced')
        self.assertTrue(log.invoice_id)
        expected_amount = 2000000 + 200 * 1000
        self.assertAlmostEqual(log.amount_total, expected_amount, delta=1)
        self.assertEqual(log.invoice_id.state, 'posted')

    def test_log_without_policy_goes_error(self):
        vehicle = self.env['fleet.vehicle'].create({
            'name': 'No Policy Vehicle',
            'vin_sn': 'VIN_TEST_002',
            'model_id': self.vehicle_model.id,
        })
        log = self.env['vinfast.battery.log'].create({
            'vehicle_id': vehicle.id,
            'vin': 'VIN_TEST_002',
            'odo_reading': 500,
            'payload': {'vin': 'VIN_TEST_002', 'odo': 500},
            'log_date': fields.Datetime.now(),
        })

        self.env['vinfast.battery.log']._cron_process_logs()
        log.invalidate_cache()

        self.assertEqual(log.state, 'error')
        self.assertTrue(log.error_message)
