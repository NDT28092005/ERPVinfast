{
    'name': 'Supplier Quality Control Automation',
    'version': '1.0.1',
    'summary': 'Auto create credit note, notify supplier and adjust supplier rank on scrap/return',
    'category': 'Inventory',
    'author': 'Nhóm 1',
    'license': 'LGPL-3',
    'depends': ['stock', 'purchase', 'account', 'mail'],
    'data': [
        'views/stock_picking_views.xml',
        'views/res_partner_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
}
