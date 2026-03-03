from odoo import models, api
import logging
import requests

_logger = logging.getLogger(__name__)

class TelegramAlert(models.AbstractModel):
    _name = "telegram.alert"
    _description = "Telegram Alert Service"

    @api.model
    def send_wc_alert(self, wc, loss_name=None, productivity_description=None):
        params = self.env['ir.config_parameter'].sudo()
        bot_token = params.get_param('telegram.bot_token')
        chat_id = params.get_param('telegram.chat_id')

        if not bot_token or not chat_id:
            return False

        wc_name = wc.name or "WorkCenter không có tên"
        # Thông tin tổn thất (loss) và mô tả chi tiết
        loss_text = loss_name or "Không có mã tổn thất"
        reason = (
            productivity_description
            or getattr(wc, 'note', '')
            or getattr(wc, 'description', '')
            or "Không có mô tả"
        )
        message = (
            "CẢNH BÁO SỰ CỐ\n"
            f"WorkCenter: {wc_name}\n"
            f"Loss: {loss_text}\n"
            "Trạng thái: BỊ CHẶN (BLOCKED)\n"
            f"Lý do: {reason}\n"
            "Đội kỹ thuật kiểm tra ngay!"
        )

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            'chat_id': chat_id,
            'text': message,
        }

        try:
            response = requests.post(url, json=payload, timeout=5)
            if not response.ok:
                _logger.error(
                    "Telegram Alert: gửi tin nhắn thất bại. "
                    "Status: %s, Response: %s",
                    response.status_code,
                    response.text,
                )
                return False
        except Exception as e:
            _logger.exception("Telegram Alert: lỗi khi gọi API: %s", e)
            return False

        _logger.info("Telegram Alert: đã gửi cảnh báo cho workcenter %s", wc_name)
        return True
