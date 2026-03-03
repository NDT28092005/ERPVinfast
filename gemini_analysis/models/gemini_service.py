import requests
import json
from odoo import models, fields

class GeminiService(models.Model):
    _inherit = "highlands.helpdesk.ticket"

    # Field HTML để hiển thị kết quả AI
    analysis_result = fields.Html(string="Kết quả phân tích AI")

    def run_gemini_analysis(self):
        """
        Gửi phản hồi khách hàng sang Gemini để phân tích,
        sau đó ghi kết quả vào field HTML.
        """

        API_KEY = "AIzaSyA2JBKZpXDQWwXGuNPwLb940Y1dcJgnCn8"

        # Sử dụng các model mới nhất với fallback mechanism
        # Thử v1beta trước với các model mới, sau đó fallback sang v1
        api_configs = [
            {"version": "v1beta", "models": ["gemini-2.5-flash", "gemini-2.0-flash-exp", "gemini-1.5-flash-001"]},
            {"version": "v1", "models": ["gemini-1.5-flash-latest", "gemini-1.5-pro-latest"]},
        ]

        for record in self:

            # Lấy nội dung feedback
            customer_feedback = (
                record.message_content
                or record.name
                or "Khách hàng không để lại mô tả"
            )

            # Tạo prompt
            prompt_text = f"""
Bạn là chuyên gia CSKH của VinFast. Hãy phân tích phản hồi sau của khách hàng:

"{customer_feedback}"

Trả về theo định dạng:
- Tóm tắt vấn đề:
- Cảm xúc khách hàng:
- Mức độ ưu tiên:
- Khuyến nghị xử lý:
"""

            payload = {
                "contents": [{
                    "parts": [{"text": prompt_text}]
                }]
            }

            headers = {"Content-Type": "application/json"}

            try:
                last_error = None
                success = False
                
                # Thử từng API version và model
                for api_config in api_configs:
                    api_version = api_config["version"]
                    models_to_try = api_config["models"]
                    
                    for model in models_to_try:
                        URL = (
                            f"https://generativelanguage.googleapis.com/{api_version}/"
                            f"models/{model}:generateContent?key={API_KEY}"
                        )

                        try:
                            response = requests.post(
                                URL,
                                headers=headers,
                                data=json.dumps(payload),
                                timeout=30,
                            )
                            
                            if response.status_code == 200:
                                result = response.json()
                                ai_reply = result["candidates"][0]["content"]["parts"][0]["text"]

                                # Định dạng HTML
                                safe_reply = ai_reply.replace("\n", "<br/>")

                                # Ghi vào field HTML
                                record.analysis_result = (
                                    f"<h3>🤖 GEMINI AI PHÂN TÍCH</h3><p>{safe_reply}</p>"
                                )
                                success = True
                                break
                            else:
                                # Lưu lỗi để hiển thị nếu tất cả đều fail
                                error_data = response.json() if response.text else {}
                                last_error = error_data.get("error", {}).get("message", response.text)
                                
                        except requests.exceptions.RequestException as e:
                            last_error = f"Lỗi kết nối: {str(e)}"
                            continue
                        except (KeyError, IndexError) as e:
                            last_error = f"Lỗi định dạng response: {str(e)}"
                            continue
                        except Exception as e:
                            last_error = f"Lỗi không xác định: {str(e)}"
                            continue
                    
                    if success:
                        break

                if not success and last_error:
                    record.analysis_result = (
                        "<b>❌ Lỗi Gemini API:</b><br/>"
                        f"Không thể kết nối với bất kỳ model nào.<br/>"
                        f"Lỗi cuối cùng: {last_error}<br/>"
                        f"<small>Vui lòng kiểm tra API key và kết nối mạng.</small>"
                    )

            except Exception as e:
                record.analysis_result = (
                    "<b>❌ Lỗi kết nối:</b><br/>" + str(e)
                )