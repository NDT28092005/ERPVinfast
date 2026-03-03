import os
import pickle
import logging
import math
from datetime import date, timedelta, datetime
from calendar import monthrange

import numpy as np

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class RevenueForecastConfig(models.TransientModel):
    _name = "vinfast.revenue.forecast.wizard"
    _description = "Wizard du doan doanh thu Vinfast"

    horizon_type = fields.Selection(
        [
            ("day", "Theo ngày"),
            ("month", "Theo tháng"),
            ("year", "Theo năm"),
        ],
        string="Kiểu dự đoán",
        default="day",
        required=True,
    )
    horizon_value = fields.Integer(
        string="Số bước dự đoán",
        default=7,
        help="Ví dụ: 7 ngày, 6 tháng, 3 năm tùy theo kiểu dự đoán",
        required=True,
    )

    @api.constrains('horizon_value')
    def _check_horizon_value(self):
        for record in self:
            if record.horizon_value <= 0:
                raise UserError(_("Số bước dự đoán phải lớn hơn 0"))
            if record.horizon_value > 1000:
                raise UserError(_("Số bước dự đoán không được vượt quá 1000"))

    @api.model
    def _load_model(self):
        """Load model từ file pickle đã được train sẵn.
        
        Hỗ trợ cả 2 định dạng:
        - Model object trực tiếp
        - Dictionary chứa model (ví dụ: {'xgb_model': XGBRegressor, 'scaler_y': ..., 'features': ..., ...})
        
        Returns: dict với keys: 'model', 'scaler_y', 'features', 'holiday_list'
        """
        # Lấy đường dẫn module (thư mục vinfast_revenue_forecast)
        module_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        
        # Thử tìm file với các tên có thể
        possible_names = [
            "total_forecast_xgb_model_2.pickle",
            "forecast_ensemble_model.pickle",
            "forecast_model.pickle"
        ]
        
        model_path = None
        for name in possible_names:
            path = os.path.join(module_path, name)
            if os.path.exists(path):
                model_path = path
                break
        
        if not model_path:
            # Nếu không tìm thấy, dùng tên đầu tiên để hiển thị lỗi
            model_path = os.path.join(module_path, possible_names[0])

        if not os.path.exists(model_path):
            raise UserError(
                _(
                    "Không tìm thấy file model pickle tại đường dẫn:\n%s\n"
                    "Hãy đảm bảo file total_forecast_xgb_model_2.pickle có trong thư mục module."
                )
                % model_path
            )

        try:
            with open(model_path, "rb") as f:
                loaded_data = pickle.load(f)
            
            result = {
                'model': None,
                'scaler_y': None,
                'features': None,
                'holiday_list': []
            }
            
            # Kiểm tra xem là dictionary hay model object
            if isinstance(loaded_data, dict):
                # Nếu là dictionary, tìm key chứa model
                # Thử các key phổ biến: 'xgb_model', 'model', 'regressor', 'estimator'
                possible_keys = ['xgb_model', 'model', 'regressor', 'estimator', 'xgb']
                for key in possible_keys:
                    if key in loaded_data and loaded_data[key] is not None:
                        result['model'] = loaded_data[key]
                        _logger.info("Đã load model từ dictionary với key: %s", key)
                        break
                
                if result['model'] is None:
                    # Nếu không tìm thấy key, thử lấy phần tử đầu tiên có method predict
                    for value in loaded_data.values():
                        if value is not None and hasattr(value, 'predict'):
                            result['model'] = value
                            _logger.info("Đã tìm thấy model object trong dictionary")
                            break
                    
                    if result['model'] is None:
                        raise UserError(
                            _("Không tìm thấy model trong dictionary. "
                              "Các keys có sẵn: %s") % list(loaded_data.keys())
                        )
                
                # Lấy scaler_y nếu có
                if 'scaler_y' in loaded_data:
                    result['scaler_y'] = loaded_data['scaler_y']
                    _logger.info("Đã load scaler_y")
                
                # Lấy features list nếu có
                if 'features' in loaded_data:
                    result['features'] = loaded_data['features']
                    _logger.info("Đã load features list: %s", result['features'])
                
                # Lấy holiday_list nếu có
                if 'holiday_list' in loaded_data:
                    result['holiday_list'] = loaded_data['holiday_list']
                    _logger.info("Đã load holiday_list")
            else:
                # Nếu là model object trực tiếp
                result['model'] = loaded_data
                _logger.info("Đã load model object trực tiếp")
            
            # Kiểm tra model có method predict không
            if not hasattr(result['model'], 'predict'):
                raise UserError(
                    _("Object được load không phải là model (không có method predict). "
                      "Kiểu: %s") % type(result['model'])
                )
            
            _logger.info("Đã load model thành công từ %s", model_path)
        except UserError:
            raise
        except Exception as e:
            _logger.exception("Lỗi khi load model pickle")
            raise UserError(_("Không thể load model pickle: %s") % e)

        return result

    @api.model
    def _get_historical_revenue_data(self, end_date=None, days_back=30):
        """
        Lấy dữ liệu doanh thu thực tế từ Odoo theo ngày.
        Ưu tiên lấy từ account.move (invoice), nếu không có thì lấy từ sale.order.
        
        Returns: dict {date: revenue_amount}
        """
        if end_date is None:
            end_date = date.today()
        
        start_date = end_date - timedelta(days=days_back)
        revenue_dict = {}
        
        # Thử lấy từ account.move (invoice) trước
        if 'account.move' in self.env:
            invoices = self.env['account.move'].search([
                ('move_type', 'in', ['out_invoice', 'out_refund']),
                ('state', '=', 'posted'),
                ('invoice_date', '>=', start_date),
                ('invoice_date', '<=', end_date),
            ])
            
            for inv in invoices:
                inv_date = inv.invoice_date
                if inv_date:
                    amount = inv.amount_total_signed if inv.move_type == 'out_invoice' else -inv.amount_total_signed
                    revenue_dict[inv_date] = revenue_dict.get(inv_date, 0.0) + amount
        
        # Nếu không có invoice, lấy từ sale.order
        if not revenue_dict and 'sale.order' in self.env:
            orders = self.env['sale.order'].search([
                ('state', 'in', ['sale', 'done']),
                ('date_order', '>=', start_date),
                ('date_order', '<=', end_date),
            ])
            
            for order in orders:
                order_date = order.date_order.date() if isinstance(order.date_order, datetime) else order.date_order
                if order_date:
                    revenue_dict[order_date] = revenue_dict.get(order_date, 0.0) + order.amount_total
        
        # Nếu vẫn không có, thử từ sale.report
        if not revenue_dict and 'sale.report' in self.env:
            self.env.cr.execute("""
                SELECT date::date, SUM(price_total) as total
                FROM sale_report
                WHERE date >= %s AND date <= %s
                GROUP BY date::date
                ORDER BY date::date
            """, (start_date, end_date))
            
            for row in self.env.cr.fetchall():
                revenue_dict[row[0]] = row[1] or 0.0
        
        _logger.info("Đã lấy %d ngày có dữ liệu doanh thu từ %s đến %s", 
                     len(revenue_dict), start_date, end_date)
        return revenue_dict

    @api.model
    def _get_lag_value(self, target_date, lag_days, historical_data, prev_predictions):
        """Lấy giá trị lag cho một số ngày cụ thể."""
        lag_date = target_date - timedelta(days=lag_days)
        
        # Ưu tiên dữ liệu thực tế
        if lag_date in historical_data:
            return historical_data[lag_date]
        
        # Nếu không có, dùng dự đoán
        if len(prev_predictions) >= lag_days:
            return prev_predictions[-lag_days]
        elif len(prev_predictions) > 0:
            return prev_predictions[-1]  # Dùng giá trị gần nhất
        
        return 0.0
    
    @api.model
    def _get_rolling_mean(self, window, historical_data, prev_predictions):
        """Tính rolling mean cho window ngày."""
        values = []
        # Lấy từ historical_data (theo thứ tự ngày)
        sorted_dates = sorted(historical_data.keys())
        for d in sorted_dates[-window:]:
            values.append(historical_data[d])
        # Thêm từ prev_predictions
        if len(prev_predictions) >= window:
            values.extend(prev_predictions[-window:])
        else:
            values.extend(prev_predictions)
        
        if len(values) >= window:
            return sum(values[-window:]) / window
        elif len(values) > 0:
            return sum(values) / len(values)
        return 0.0
    
    @api.model
    def _get_rolling_std(self, window, historical_data, prev_predictions):
        """Tính rolling std cho window ngày."""
        values = []
        # Lấy từ historical_data
        sorted_dates = sorted(historical_data.keys())
        for d in sorted_dates[-window:]:
            values.append(historical_data[d])
        # Thêm từ prev_predictions
        if len(prev_predictions) >= window:
            values.extend(prev_predictions[-window:])
        else:
            values.extend(prev_predictions)
        
        if len(values) >= window:
            window_values = values[-window:]
            mean = sum(window_values) / len(window_values)
            variance = sum((x - mean) ** 2 for x in window_values) / len(window_values)
            return math.sqrt(variance)
        elif len(values) > 1:
            mean = sum(values) / len(values)
            variance = sum((x - mean) ** 2 for x in values) / len(values)
            return math.sqrt(variance)
        return 0.0
    
    @api.model
    def _get_pct_change(self, target_date, period, historical_data, prev_predictions):
        """Tính phần trăm thay đổi so với period ngày trước."""
        # Lấy giá trị hiện tại (ngày trước target_date 1 ngày, hoặc prediction gần nhất)
        lag1_date = target_date - timedelta(days=1)
        if lag1_date in historical_data:
            current = historical_data[lag1_date]
        elif len(prev_predictions) > 0:
            current = prev_predictions[-1]
        elif historical_data:
            # Lấy giá trị gần nhất
            sorted_dates = sorted(historical_data.keys())
            if sorted_dates:
                current = historical_data[sorted_dates[-1]]
            else:
                return 0.0
        else:
            return 0.0
        
        # Lấy giá trị period ngày trước
        previous = self._get_lag_value(target_date, period, historical_data, prev_predictions)
        
        if abs(previous) < 1e-9:
            return 0.0
        
        return (current - previous) / abs(previous)

    def action_forecast(self):
        """Tạo bản ghi dự đoán và mở tree view kết quả."""
        self.ensure_one()

        artifacts = self._load_model()
        model = artifacts['model']
        scaler_y = artifacts.get('scaler_y')
        features_list = artifacts.get('features')
        holiday_list = artifacts.get('holiday_list', [])
        
        # Lấy dữ liệu doanh thu thực tế từ Odoo (ít nhất 60 ngày để tính rolling features)
        today = date.today()
        historical_data = self._get_historical_revenue_data(end_date=today, days_back=60)
        historical_data = dict(sorted(historical_data.items()))
        
        # Nếu không có dữ liệu lịch sử, cảnh báo nhưng vẫn tiếp tục
        if not historical_data:
            _logger.warning("Không tìm thấy dữ liệu doanh thu lịch sử. Dự đoán có thể không chính xác.")
        
        # Chuẩn bị holiday dates
        try:
            from datetime import datetime as dt
            holiday_dates = set(dt.strptime(h, "%Y-%m-%d").date() for h in holiday_list if h)
        except Exception:
            holiday_dates = set()
            _logger.warning("Không thể parse holiday_list, bỏ qua holidays")
        
        # Tính trend base (số ngày từ ngày đầu tiên trong historical_data)
        trend_base = len(historical_data) if historical_data else 0

        # Tạo bucket dự đoán theo horizon
        buckets = []
        date_bucket_map = {}

        if self.horizon_type == "day":
            for i in range(1, self.horizon_value + 1):
                target_date = today + timedelta(days=i)
                bucket = {
                    "start": target_date,
                    "end": target_date,
                    "label": target_date.strftime("%Y-%m-%d"),
                }
                buckets.append(bucket)
                date_bucket_map[target_date] = len(buckets) - 1
        elif self.horizon_type == "month":
            base_month = today.month
            base_year = today.year
            for i in range(1, self.horizon_value + 1):
                year = base_year
                month = base_month + i
                while month > 12:
                    month -= 12
                    year += 1
                month_start = date(year, month, 1)
                last_day = monthrange(year, month)[1]
                month_end = date(year, month, last_day)
                bucket = {
                    "start": month_start,
                    "end": month_end,
                    "label": month_start.strftime("%Y-%m"),
                }
                buckets.append(bucket)
                current = month_start
                while current <= month_end:
                    date_bucket_map[current] = len(buckets) - 1
                    current += timedelta(days=1)
        else:  # year
            base_year = today.year
            for i in range(1, self.horizon_value + 1):
                year = base_year + i
                year_start = date(year, 1, 1)
                year_end = date(year, 12, 31)
                bucket = {
                    "start": year_start,
                    "end": year_end,
                    "label": str(year),
                }
                buckets.append(bucket)
                current = year_start
                while current <= year_end:
                    date_bucket_map[current] = len(buckets) - 1
                    current += timedelta(days=1)

        if not buckets:
            raise UserError(_("Không xác định được giai đoạn dự đoán."))

        final_end_date = buckets[-1]["end"]

        # Kiểm tra số features model cần
        try:
            if hasattr(model, 'n_features_in_'):
                n_features_required = model.n_features_in_
            elif hasattr(model, 'get_booster'):
                n_features_required = model.get_booster().num_features()
            else:
                n_features_required = None
        except Exception as e:
            _logger.warning("Lỗi khi kiểm tra số features: %s", e)
            n_features_required = None
        
        # Nếu có features_list từ artifacts, dùng nó
        if features_list:
            expected_features = features_list
            _logger.info("Sử dụng features list từ model: %s", expected_features)
        else:
            # Default features theo openFile.py
            expected_features = [
                'day', 'month', 'year', 'dayofweek', 'is_weekend', 'is_holiday',
                'trend',
                'lag1', 'lag7', 'lag14', 'lag30',
                'roll7_mean', 'roll14_mean', 'roll30_mean',
                'roll7_std', 'roll14_std',
                'pct_change_1', 'pct_change_7'
            ]
        
        # Dự đoán tuần tự (vì lag features phụ thuộc vào các dự đoán trước)
        forecast_lines_vals = []
        prev_predictions = []  # Lưu giá trị unscaled
        prev_predictions_scaled = []  # Lưu giá trị scaled (nếu có scaler)
        bucket_totals = [0.0 for _ in buckets]
        
        # Scale historical_data nếu có scaler_y
        if scaler_y and historical_data:
            try:
                sorted_items = list(historical_data.items())
                historical_values = [value for _, value in sorted_items]
                historical_scaled = scaler_y.transform(np.array(historical_values).reshape(-1, 1)).flatten()
                historical_data_scaled = {
                    d: scaled for (d, _), scaled in zip(sorted_items, historical_scaled)
                }
            except Exception as e:
                _logger.warning("Không thể scale historical data: %s", e)
                historical_data_scaled = {}
        else:
            historical_data_scaled = {}
        
        current_date = today + timedelta(days=1)

        while current_date <= final_end_date:
            dayofweek = current_date.weekday()  # 0=Monday, 6=Sunday
            is_weekend = 1 if dayofweek in [5, 6] else 0
            is_holiday = 1 if current_date in holiday_dates else 0
            trend = trend_base + (current_date - today).days
            
            # Tính lag features (dùng scaled nếu có scaler)
            lag1 = self._get_lag_value(current_date, 1, 
                                      historical_data_scaled if scaler_y else historical_data,
                                      prev_predictions_scaled if scaler_y else prev_predictions)
            lag7 = self._get_lag_value(current_date, 7,
                                      historical_data_scaled if scaler_y else historical_data,
                                      prev_predictions_scaled if scaler_y else prev_predictions)
            lag14 = self._get_lag_value(current_date, 14,
                                       historical_data_scaled if scaler_y else historical_data,
                                       prev_predictions_scaled if scaler_y else prev_predictions)
            lag30 = self._get_lag_value(current_date, 30,
                                       historical_data_scaled if scaler_y else historical_data,
                                       prev_predictions_scaled if scaler_y else prev_predictions)
            
            # Tính rolling means (dùng scaled nếu có scaler)
            roll7_mean = self._get_rolling_mean(7,
                                               historical_data_scaled if scaler_y else historical_data,
                                               prev_predictions_scaled if scaler_y else prev_predictions)
            roll14_mean = self._get_rolling_mean(14,
                                                 historical_data_scaled if scaler_y else historical_data,
                                                 prev_predictions_scaled if scaler_y else prev_predictions)
            roll30_mean = self._get_rolling_mean(30,
                                                historical_data_scaled if scaler_y else historical_data,
                                                prev_predictions_scaled if scaler_y else prev_predictions)
            
            # Tính rolling stds
            roll7_std = self._get_rolling_std(7,
                                             historical_data_scaled if scaler_y else historical_data,
                                             prev_predictions_scaled if scaler_y else prev_predictions)
            roll14_std = self._get_rolling_std(14,
                                              historical_data_scaled if scaler_y else historical_data,
                                              prev_predictions_scaled if scaler_y else prev_predictions)
            
            # Tính pct_change (dùng scaled nếu có scaler)
            pct_change_1 = self._get_pct_change(current_date, 1,
                                                historical_data_scaled if scaler_y else historical_data,
                                                prev_predictions_scaled if scaler_y else prev_predictions)
            pct_change_7 = self._get_pct_change(current_date, 7,
                                               historical_data_scaled if scaler_y else historical_data,
                                               prev_predictions_scaled if scaler_y else prev_predictions)
            
            # Chuẩn bị input features theo đúng thứ tự trong expected_features
            feature_dict = {
                'day': current_date.day,
                'month': current_date.month,
                'year': current_date.year,
                'dayofweek': dayofweek,
                'is_weekend': is_weekend,
                'is_holiday': is_holiday,
                'trend': trend,
                'lag1': lag1,
                'lag7': lag7,
                'lag14': lag14,
                'lag30': lag30,
                'roll7_mean': roll7_mean,
                'roll14_mean': roll14_mean,
                'roll30_mean': roll30_mean,
                'roll7_std': roll7_std,
                'roll14_std': roll14_std,
                'pct_change_1': pct_change_1,
                'pct_change_7': pct_change_7
            }
            
            # Tạo X_input theo đúng thứ tự
            X_input = [[feature_dict[f] for f in expected_features]]

            try:
                # Predict (model đã được train trên scaled target nếu có scaler_y)
                y_pred_scaled = model.predict(X_input)[0]
                
                # Inverse transform nếu có scaler_y
                if scaler_y:
                    y_pred = scaler_y.inverse_transform(np.array([[y_pred_scaled]])).flatten()[0]
                    prev_predictions_scaled.append(y_pred_scaled)
                else:
                    y_pred = y_pred_scaled
                
                y_pred = max(0.0, float(y_pred))  # Đảm bảo không âm
            except ValueError as e:
                if "Feature shape mismatch" in str(e):
                    _logger.exception("Lỗi feature shape mismatch cho ngày %s", current_date)
                    raise UserError(
                        _(
                            "Lỗi: Model được train với số features khác với code hiện tại.\n"
                            "Model cần: %s features\n"
                            "Code đang truyền: %s features\n"
                            "Expected features: %s"
                        )
                        % (n_features_required or "không xác định", len(X_input[0]), expected_features)
                    )
                else:
                    raise
            except Exception as e:
                _logger.exception("Lỗi khi dự đoán cho ngày %s", current_date)
                raise UserError(
                    _(
                        "Lỗi khi gọi model.predict cho ngày %s. "
                        "Chi tiết: %s"
                    )
                    % (current_date.strftime("%d/%m/%Y"), e)
                )

            # Lưu giá trị dự đoán để dùng cho lag features của các ngày sau
            prev_predictions.append(y_pred)
            
            # Cập nhật historical_data với giá trị dự đoán để dùng cho các ngày sau
            historical_data[current_date] = y_pred
            if scaler_y:
                historical_data_scaled[current_date] = y_pred_scaled

            bucket_index = date_bucket_map.get(current_date)
            if bucket_index is not None:
                bucket_totals[bucket_index] += y_pred

            current_date += timedelta(days=1)

        for idx, bucket in enumerate(buckets):
            forecast_lines_vals.append(
                (
                    0,
                    0,
                    {
                        "forecast_date": bucket["start"],
                        "horizon_type": self.horizon_type,
                        "revenue_predicted": bucket_totals[idx],
                    },
                )
            )

        result = self.env["vinfast.revenue.forecast"].create(
            {
                "name": _("Dự đoán doanh thu %s - %s") % (
                    self.horizon_type,
                    today.strftime("%d/%m/%Y")
                ),
                "forecast_line_ids": forecast_lines_vals,
            }
        )

        action = self.env["ir.actions.act_window"]._for_xml_id(
            "vinfast_revenue_forecast.action_vinfast_revenue_forecast"
        )
        action["res_id"] = result.id
        action["views"] = [(False, "form")]
        return action


class RevenueForecast(models.Model):
    _name = "vinfast.revenue.forecast"
    _description = "Kết quả dự đoán doanh thu Vinfast"
    _order = "create_date desc"

    name = fields.Char(string="Tên", required=True)
    forecast_line_ids = fields.One2many(
        "vinfast.revenue.forecast.line", "forecast_id", string="Chi tiết dự đoán"
    )
    total_revenue = fields.Float(
        string="Tổng doanh thu dự đoán",
        compute="_compute_total_revenue",
        store=False,
    )
    line_count = fields.Integer(
        string="Số lượng dự đoán",
        compute="_compute_line_count",
        store=False,
    )

    @api.depends("forecast_line_ids.revenue_predicted")
    def _compute_total_revenue(self):
        for record in self:
            record.total_revenue = sum(record.forecast_line_ids.mapped("revenue_predicted"))

    @api.depends("forecast_line_ids")
    def _compute_line_count(self):
        for record in self:
            record.line_count = len(record.forecast_line_ids)


class RevenueForecastLine(models.Model):
    _name = "vinfast.revenue.forecast.line"
    _description = "Chi tiết dự đoán doanh thu"
    _order = "forecast_date asc"

    forecast_id = fields.Many2one(
        "vinfast.revenue.forecast", string="Dự đoán", ondelete="cascade"
    )
    forecast_date = fields.Date(string="Ngày dự đoán", required=True)
    horizon_type = fields.Selection(
        [
            ("day", "Ngày"),
            ("month", "Tháng"),
            ("year", "Năm"),
        ],
        string="Kiểu dự đoán",
        required=True,
    )
    revenue_predicted = fields.Float(string="Doanh thu dự đoán")


