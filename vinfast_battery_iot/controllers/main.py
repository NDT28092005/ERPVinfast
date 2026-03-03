from odoo import http, fields
from odoo.http import request
import json

class VinFastIoTController(http.Controller):

    def _get_response_headers(self):
        """Return common headers including CORS"""
        return [
            ('Content-Type', 'application/json'),
            ('Access-Control-Allow-Origin', '*'),
            ('Access-Control-Allow-Methods', 'POST, OPTIONS'),
            ('Access-Control-Allow-Headers', 'Content-Type'),
        ]
    @http.route(
        '/api/vinfast/odo',
        type='http',
        auth='public',
        methods=['POST', 'OPTIONS'],
        csrf=False
    )
    def receive_odo(self, **kwargs):
        # Handle CORS preflight request
        if request.httprequest.method == 'OPTIONS':
            return request.make_response(
                '',
                headers=self._get_response_headers(),
                status=200
            )

        try:
            # Parse JSON from request body - similar to ORM_API module
            # Try different methods to get data
            raw_data = request.httprequest.data
            if not raw_data:
                raw_data = b'{}'
            
            # Handle bytes
            if isinstance(raw_data, bytes):
                raw_data = raw_data.decode('utf-8')
            
            # If empty string, use empty dict
            if not raw_data or raw_data == '':
                raw_data = '{}'
            
            data = json.loads(raw_data)
        except Exception as e:
            return request.make_response(
                json.dumps({'status': 'error', 'msg': f'Invalid JSON format: {str(e)}'}),
                headers=self._get_response_headers(),
                status=400
            )

        vin = data.get('vin')
        odo = data.get('odo')
        token = data.get('token')

        if not vin or odo is None:
            return request.make_response(
                json.dumps({'status': 'error', 'msg': 'Missing VIN or ODO'}),
                headers=self._get_response_headers(),
                status=400
            )

        system_token = request.env['ir.config_parameter'].sudo().get_param('vinfast.api_token')
        if system_token and token != system_token:
            return request.make_response(
                json.dumps({'status': 'error', 'msg': 'Invalid Token'}),
                headers=self._get_response_headers(),
                status=401
            )

        vehicle = request.env['fleet.vehicle'].sudo().search([('vin_sn', '=', vin)], limit=1)
        if not vehicle:
            return request.make_response(
                json.dumps({'status': 'error', 'msg': 'Vehicle Not Found'}),
                headers=self._get_response_headers(),
                status=404
            )

        # Create the log entry
        log = request.env['vinfast.battery.log'].sudo().create({
            'vehicle_id': vehicle.id,
            'vin': vin,
            'odo_reading': float(odo),
            'log_date': fields.Datetime.now(),
            'state': 'draft',
            'payload': str(data),
        })

        # Automatically process the log to check threshold and create invoice if needed
        try:
            log._process_single_log()
            invoice_created = log.state == 'invoiced'
            
            if invoice_created:
                return request.make_response(
                    json.dumps({
                        'status': 'success', 
                        'msg': 'Data Received and Invoice Created',
                        'invoice_id': log.invoice_id.id if log.invoice_id else None,
                        'total_km': log.km_monthly,
                        'threshold_reached': True
                    }),
                    headers=self._get_response_headers(),
                    status=200
                )
            else:
                return request.make_response(
                    json.dumps({
                        'status': 'success', 
                        'msg': 'Data Received - Threshold not reached yet',
                        'total_km': log.km_monthly,
                        'threshold_reached': False,
                        'km_limit': vehicle.battery_policy_id.km_limit if vehicle.battery_policy_id else None
                    }),
                    headers=self._get_response_headers(),
                    status=200
                )
        except Exception as e:
            # If processing fails, still return success but log the error
            return request.make_response(
                json.dumps({
                    'status': 'success', 
                    'msg': 'Data Received but processing failed',
                    'error': str(e)
                }),
                headers=self._get_response_headers(),
                status=200
            )
