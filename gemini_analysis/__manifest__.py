{
    'name': 'Gemini AI Analysis',
    'version': '1.0.0',
    'summary': 'Tích hợp Gemini AI để phân tích phản hồi khách hàng',
    'description': """
        Module thêm chức năng gọi Google Gemini AI, phân tích phản hồi khách hàng,
        ghi kết quả vào chatter và tự động đánh dấu ưu tiên.
    """,
    'author': 'Nguyen Dai Tung',
    'depends': ['mail','highland_helpdesk','base'],
    'data': ["views/gemini_analysis_view.xml"],
    'installable': True,
    'application': False,
}