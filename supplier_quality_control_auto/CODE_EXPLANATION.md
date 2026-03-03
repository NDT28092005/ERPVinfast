# Giải Thích Code: stock_picking_extension.py

## Tổng Quan

File `stock_picking_extension.py` là module mở rộng cho model `stock.picking` trong Odoo, tự động xử lý phạt chất lượng khi nhận hàng từ supplier có sản phẩm hỏng hoặc trả lại.

## Cấu Trúc Code

### 1. Import và Khai Báo

```python
import logging
from dateutil.relativedelta import relativedelta
from odoo import models, fields, api
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)
```

- **logging**: Ghi log để debug và tracking
- **relativedelta**: Tính toán ngày tháng (dùng để tìm lỗi trong 90 ngày gần đây)
- **models, fields, api**: Framework Odoo
- **UserError**: Exception để hiển thị lỗi cho user

### 2. Class StockPickingExtension

```python
class StockPickingExtension(models.Model):
    _inherit = 'stock.picking'
```

Kế thừa model `stock.picking` để mở rộng chức năng.

### 3. Field Mở Rộng

```python
x_supplier_risk = fields.Boolean(
    string='⚠️ Supplier Risk Flag',
    copy=False,
    default=False,
    tracking=True,
    help='Đánh dấu tự động khi supplier có error rate > 10%. '
         'Trường này được cập nhật tự động khi xử lý phạt chất lượng.'
)
```

**Mục đích**: Đánh dấu picking có supplier risk (error rate > 10%)

**Thuộc tính**:
- `copy=False`: Không copy khi duplicate picking
- `tracking=True`: Theo dõi thay đổi trong chatter
- `default=False`: Mặc định là False

---

## Các Method Chính

### 1. `action_handle_quality_penalty_batch()`

**Mục đích**: Xử lý batch cho automation rules

**Logic**:
- Lặp qua tất cả pickings trong recordset
- Gọi `action_handle_quality_penalty()` cho mỗi picking
- Xử lý exception riêng cho từng picking (không ảnh hưởng đến các picking khác)

**Sử dụng**: Automation rule có thể gọi method này để xử lý nhiều pickings cùng lúc.

---

### 2. `action_handle_quality_penalty()` - Method Chính

Đây là method chính xử lý toàn bộ logic phạt chất lượng. Được chia thành 10 bước:

#### **STEP 1: Kiểm Tra Điều Kiện**

```python
# Chỉ xử lý picking nhập kho (incoming)
if self.picking_type_id.code != 'incoming':
    return False

# Chỉ xử lý khi picking đã done
if self.state != 'done':
    return False
```

**Điều kiện**:
- Picking phải là incoming (nhập kho từ supplier)
- Picking phải ở trạng thái `done` (đã validate)

#### **STEP 2: Tìm Tất Cả Scrap**

```python
scraps = self.env['stock.scrap'].search([
    ('picking_id', '=', self.id),
    ('state', '=', 'done')
])

# Nhóm scrap theo product
scrap_by_product = {}
for scrap in scraps:
    product = scrap.product_id
    if product not in scrap_by_product:
        scrap_by_product[product] = 0.0
    scrap_by_product[product] += scrap.scrap_qty
```

**Logic**:
- Tìm tất cả scrap records liên quan đến picking này
- Chỉ tính scrap đã done
- Nhóm theo product và tính tổng quantity

**Kết quả**: Dictionary `scrap_by_product` với key là product, value là tổng scrap quantity

#### **STEP 3: Tìm Tất Cả Return Moves**

```python
return_by_product = {}

for move in self.move_ids:
    if move.state == 'done':
        # Tìm return moves liên quan
        returned_moves = self.env['stock.move'].search([
            ('origin_returned_move_id', 'in', move.ids),
            ('state', '=', 'done')
        ])
        
        for returned_move in returned_moves:
            # Kiểm tra xem có phải return về supplier không
            is_purchase_return = False
            
            # Cách 1: Kiểm tra location
            if (returned_move.location_dest_id and 
                returned_move.location_dest_id.usage == 'supplier'):
                is_purchase_return = True
            
            # Cách 2: Kiểm tra method _is_purchase_return
            elif hasattr(returned_move, '_is_purchase_return'):
                try:
                    is_purchase_return = returned_move._is_purchase_return()
                except Exception:
                    pass
            
            # Cách 3: Kiểm tra purchase_line_id
            elif (returned_move.purchase_line_id and 
                  returned_move.origin_returned_move_id):
                is_purchase_return = True
            
            if is_purchase_return:
                product = returned_move.product_id
                if product not in return_by_product:
                    return_by_product[product] = 0.0
                return_qty = sum(returned_move.move_line_ids.mapped('quantity')) or 0.0
                return_by_product[product] += return_qty
```

**Logic**:
- Tìm tất cả moves trong picking
- Với mỗi move, tìm return moves liên quan (qua `origin_returned_move_id`)
- Kiểm tra 3 cách để xác định có phải return về supplier:
  1. Location destination là 'supplier'
  2. Có method `_is_purchase_return()` (nếu module khác có)
  3. Có `purchase_line_id` và `origin_returned_move_id`
- Nhóm theo product và tính tổng return quantity

**Kết quả**: Dictionary `return_by_product` với key là product, value là tổng return quantity

#### **STEP 4: Tính Toán Error Lines**

```python
products_with_error = set()
products_with_error.update(scrap_by_product.keys())
products_with_error.update(return_by_product.keys())

for product in products_with_error:
    scrap_qty = scrap_by_product.get(product, 0.0)
    return_qty = return_by_product.get(product, 0.0)
    total_qty_error = scrap_qty + return_qty

    if total_qty_error > 0:
        # Tính quantity received cho sản phẩm này
        product_received = 0.0
        for move in self.move_ids:
            if (move.state == 'done' and 
                move.product_id == product and
                move.location_dest_id.usage in ('internal', 'transit')):
                qty_done = sum(move.move_line_ids.mapped('quantity')) or 0.0
                product_received += qty_done
        
        # Lấy unit cost
        unit_cost = 0.0
        product_moves = self.move_ids.filtered(
            lambda m: m.product_id == product and m.state == 'done' and m.purchase_line_id
        )
        if product_moves:
            unit_cost = product_moves[0].purchase_line_id.price_unit or 0.0
        elif product:
            unit_cost = product.standard_price or 0.0

        line_cost = total_qty_error * unit_cost

        error_lines.append({
            'product': product,
            'scrap_qty': scrap_qty,
            'return_qty': return_qty,
            'total_qty': total_qty_error,
            'received_qty': product_received,
            'unit_cost': unit_cost,
            'cost': line_cost,
        })

        total_error_cost += line_cost
        total_received += product_received
```

**Logic**:
- Tạo set tất cả products có error (scrap hoặc return)
- Với mỗi product có error:
  - Tính `product_received`: Tổng quantity nhận được (chỉ tính moves incoming)
  - Lấy `unit_cost`: Từ purchase line (ưu tiên) hoặc standard price
  - Tính `line_cost` = `total_qty_error * unit_cost`
  - Thêm vào `error_lines` list
  - Cộng vào `total_error_cost` và `total_received`

**Lưu ý quan trọng**:
- Chỉ tính `total_received` cho các sản phẩm có error (để tính error rate chính xác)
- Tránh duplicate: Mỗi product chỉ có 1 error line

#### **STEP 5: Kiểm Tra Có Lỗi**

```python
if not error_lines:
    _logger.info("No errors found for picking %s", self.name)
    return False
```

Nếu không có lỗi, dừng xử lý.

#### **STEP 6: Tìm Purchase Order và Supplier**

```python
po = None
if self.origin:
    po = self.env['purchase.order'].search([
        ('name', '=', self.origin)
    ], limit=1)

# Tìm supplier theo thứ tự ưu tiên:
# 1. Từ Purchase Order
# 2. Từ partner_id của picking
# 3. Từ purchase lines của moves

partner = None
if po:
    partner = po.partner_id
elif self.partner_id:
    partner = self.partner_id
else:
    purchase_partners = self.move_ids.mapped('purchase_line_id.order_id.partner_id')
    if purchase_partners:
        partner = purchase_partners[0]

if not partner:
    raise UserError("Không tìm thấy supplier...")
```

**Logic**: Tìm supplier theo thứ tự ưu tiên, nếu không tìm thấy thì raise error.

#### **STEP 7: Tìm Purchase Journal**

```python
purchase_journal = self.env['account.journal'].sudo().search([
    ('type', '=', 'purchase'),
    ('company_id', '=', self.company_id.id)
], limit=1)

if not purchase_journal:
    raise UserError("Không tìm thấy Purchase Journal!...")
```

**Mục đích**: Tìm journal để tạo Vendor Credit Note. Nếu không có thì raise error.

#### **STEP 8: Tạo Vendor Credit Note**

```python
invoice_lines = []
for error_line in error_lines:
    product = error_line['product']
    qty = error_line['total_qty']
    unit_cost = error_line['unit_cost']
    
    # Tạo description
    desc_parts = []
    if error_line['scrap_qty'] > 0:
        desc_parts.append(f"Scrap: {error_line['scrap_qty']}")
    if error_line['return_qty'] > 0:
        desc_parts.append(f"Return: {error_line['return_qty']}")
    
    description = f"Credit for {', '.join(desc_parts)} - {product.display_name}"

    invoice_lines.append((0, 0, {
        'product_id': product.id,
        'name': description,
        'quantity': qty,
        'price_unit': unit_cost,
        'product_uom_id': product.uom_id.id,
    }))

invoice_vals = {
    'move_type': 'in_refund',  # Vendor Credit Note
    'partner_id': partner.id,
    'invoice_origin': self.name,
    'invoice_date': fields.Date.context_today(self),
    'journal_id': purchase_journal.id,
    'invoice_line_ids': invoice_lines,
    'company_id': self.company_id.id,
}

invoice = self.env['account.move'].sudo().create(invoice_vals)
invoice.sudo().action_post()
```

**Logic**:
- Tạo invoice lines cho mỗi error line
- Description bao gồm scrap và return quantity
- Tạo invoice với type `in_refund` (Vendor Credit Note)
- Tự động post invoice

#### **STEP 9: Tính Error Rate**

```python
total_error_qty = sum(line['total_qty'] for line in error_lines)
error_rate = (total_error_qty / total_received * 100) if total_received > 0 else 100.0
```

**Công thức**: `error_rate = (total_error_qty / total_received) * 100`

**Lưu ý**: Chỉ tính `total_received` cho các sản phẩm có error, không tính các sản phẩm khác trong picking.

#### **STEP 10: Điều Chỉnh Supplier Rank**

##### **A. Tăng Rank (Khi Không Có Lỗi hoặc Error Rate < 10%)**

```python
if not error_lines or error_rate < threshold:
    new_rank = min(quality_rank + 1, 10)
    
    if new_rank > quality_rank:
        partner.sudo().write({'x_supplier_quality_rank': new_rank})
        # Ghi log và message_post
```

**Logic**:
- Nếu không có error_lines HOẶC error_rate < 10%
- Tăng rank lên 1 (tối đa là 10)
- Ghi log và thông báo trong chatter

##### **B. Giảm Rank (Khi Error Rate > 10%)**

```python
if error_rate > threshold:
    # Tính penalty points dựa trên error rate
    penalty_points = 0
    if error_rate >= 50.0:      # Rất nghiêm trọng
        penalty_points = 3
    elif error_rate >= 30.0:    # Nghiêm trọng
        penalty_points = 2
    elif error_rate >= 20.0:    # Trung bình
        penalty_points = 1.5
    else:                       # Nhẹ (> 10% nhưng < 20%)
        penalty_points = 1
    
    # Kiểm tra lỗi gần đây (90 ngày)
    date_90_days_ago = fields.Date.today() - relativedelta(days=90)
    recent_failures = self.env['stock.picking'].search([
        ('partner_id', '=', partner.id),
        ('picking_type_id.code', '=', 'incoming'),
        ('state', '=', 'done'),
        ('x_supplier_risk', '=', True),
        ('id', '!=', self.id),
        ('date_done', '>=', date_90_days_ago)
    ], order='date_done desc', limit=5)
    
    # Áp dụng phạt tích lũy
    consecutive_failures = len(recent_failures)
    if consecutive_failures >= 3:
        penalty_points = penalty_points * 1.5  # Tăng 50%
    elif consecutive_failures >= 2:
        penalty_points = penalty_points * 1.25  # Tăng 25%
    
    # Tính rank mới
    penalty_points = int(penalty_points)
    new_rank = max(quality_rank - penalty_points, 0)
    
    partner.sudo().write({'x_supplier_quality_rank': new_rank})
    self.sudo().write({'x_supplier_risk': True})
```

**Logic Penalty**:
- Error rate >= 50%: -3 điểm
- Error rate >= 30%: -2 điểm
- Error rate >= 20%: -1.5 điểm
- Error rate > 10%: -1 điểm

**Phạt Tích Lũy**:
- Nếu có 3+ lỗi trong 90 ngày: Tăng penalty thêm 50%
- Nếu có 2 lỗi trong 90 ngày: Tăng penalty thêm 25%

**Kết quả**: Rank mới = max(rank cũ - penalty, 0)

#### **STEP 11: Ghi Chatter**

```python
# Ghi vào picking
self.message_post(
    body=f"Vendor Credit Note đã được tạo tự động. Invoice:{invoice.name}. ..."
)

# Ghi vào invoice
invoice.message_post(
    body=f"Tự động tạo từ Picking: {self.name}"
)
```

Ghi thông tin vào chatter của picking và invoice để tracking.

---

## Luồng Xử Lý Tổng Quan

```
1. Validate Picking (Done)
   ↓
2. Tìm Scrap và Return
   ↓
3. Tính Error Lines và Total Received
   ↓
4. Nếu có lỗi:
   ├─ Tìm Supplier và Journal
   ├─ Tạo Vendor Credit Note
   ├─ Tính Error Rate
   └─ Điều chỉnh Rank:
      ├─ Error Rate < 10%: Tăng rank (+1)
      └─ Error Rate > 10%: Giảm rank (theo penalty)
   ↓
5. Ghi Chatter
```

---

## Các Điểm Quan Trọng

### 1. Tránh Duplicate Invoice Lines
- Nhóm error_lines theo product trước khi tạo invoice
- Mỗi product chỉ có 1 invoice line

### 2. Tính Error Rate Chính Xác
- Chỉ tính `total_received` cho các sản phẩm có error
- Không tính các sản phẩm khác trong picking

### 3. Supplier Rank Riêng Biệt
- Dùng field `x_supplier_quality_rank` riêng cho quality control
- Không bị ảnh hưởng bởi `supplier_rank` mặc định của Odoo

### 4. Phạt Tích Lũy
- Theo dõi lỗi trong 90 ngày gần đây
- Áp dụng penalty tăng dần nếu có nhiều lỗi liên tiếp

### 5. Error Handling
- Mỗi bước có try-except riêng
- Log chi tiết để debug
- Không crash toàn bộ process nếu có lỗi ở một bước

---

## Cách Sử Dụng

### 1. Manual Trigger
```python
picking = self.env['stock.picking'].browse(picking_id)
picking.action_handle_quality_penalty()
```

### 2. Automation Rule
- Model: `stock.picking`
- Trigger: `State is set to Done`
- Domain: `[('state', '=', 'done'), ('picking_type_id.code', '=', 'incoming')]`
- Action: `records.action_handle_quality_penalty_batch()`

---

## Logging

Code sử dụng `_logger` để ghi log ở các mức:
- `_logger.info()`: Thông tin bình thường
- `_logger.warning()`: Cảnh báo
- `_logger.exception()`: Exception với traceback

Có thể xem log trong Odoo log file hoặc console.

---

## Dependencies

- `stock`: Inventory Management
- `purchase`: Purchase Management
- `account`: Invoicing
- `mail`: Chatter/Messaging

---

## Notes

- Code được viết cho Odoo 18
- Sử dụng field `quantity` trong `move_line_ids` (Odoo 18)
- Field `x_supplier_quality_rank` cần được tạo trong database (upgrade module)

