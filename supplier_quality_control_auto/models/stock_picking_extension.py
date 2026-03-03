# -*- coding: utf-8 -*-
import logging
from dateutil.relativedelta import relativedelta
from odoo import models, fields, api
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class StockPickingExtension(models.Model):
    _inherit = 'stock.picking'

    x_supplier_risk = fields.Boolean(
        string='⚠️ Supplier Risk Flag',
        copy=False,
        default=False,
        tracking=True,
        help='Đánh dấu tự động khi supplier có error rate > 10%. '
             'Trường này được cập nhật tự động khi xử lý phạt chất lượng.'
    )

    def action_handle_quality_penalty_batch(self):
        """
        Batch version for automation rules.
        Xử lý tất cả records trong recordset, mỗi record một cách độc lập.
        """
        for picking in self:
            try:
                picking.action_handle_quality_penalty()
            except Exception as e:
                _logger.exception(
                    "Failed to process quality penalty for picking %s: %s",
                    picking.name, str(e)
                )
                picking.message_post(
                    body=f"⚠️ Lỗi khi xử lý phạt chất lượng: {str(e)}"
                )

    def action_handle_quality_penalty(self):
        """
        Xử lý phạt chất lượng cho một picking:
        1. Tìm tất cả scrap và return từ picking này
        2. Tính toán chi phí lỗi
        3. Tạo Vendor Credit Note
        4. Điều chỉnh supplier rank nếu cần
        """
        self.ensure_one()

        # Chỉ xử lý picking nhập kho (incoming)
        if self.picking_type_id.code != 'incoming':
            _logger.info("Skipping picking %s: not an incoming picking", self.name)
            return False

        # Chỉ xử lý khi picking đã done
        if self.state != 'done':
            _logger.info("Skipping picking %s: state is %s, not done", self.name, self.state)
            return False

        error_lines = []
        total_error_cost = 0.0
        total_received = 0.0

        # -----------------------------------------------------
        # STEP 1: TÌM TẤT CẢ SCRAP TỪ PICKING NÀY
        # -----------------------------------------------------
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

        # -----------------------------------------------------
        # STEP 2: TÌM TẤT CẢ RETURN MOVES TỪ PICKING NÀY
        # -----------------------------------------------------
        return_by_product = {}
        
        # Tìm các moves được return từ picking này
        for move in self.move_ids:
            if move.state == 'done':
                # Tìm return moves liên quan
                returned_moves = self.env['stock.move'].search([
                    ('origin_returned_move_id', 'in', move.ids),
                    ('state', '=', 'done')
                ])
                
                for returned_move in returned_moves:
                    # Chỉ tính return về supplier (purchase return)
                    # Kiểm tra bằng cách: location_dest_id.usage == 'supplier' 
                    # hoặc có purchase_line_id và là return
                    is_purchase_return = False
                    
                    # Cách 1: Kiểm tra location (return về supplier)
                    if (returned_move.location_dest_id and 
                        returned_move.location_dest_id.usage == 'supplier'):
                        is_purchase_return = True
                    
                    # Cách 2: Kiểm tra nếu có method _is_purchase_return
                    elif hasattr(returned_move, '_is_purchase_return'):
                        try:
                            is_purchase_return = returned_move._is_purchase_return()
                        except Exception:
                            pass
                    
                    # Cách 3: Kiểm tra nếu có purchase_line_id và origin_returned_move_id
                    elif (returned_move.purchase_line_id and 
                          returned_move.origin_returned_move_id):
                        is_purchase_return = True
                    
                    if is_purchase_return:
                        product = returned_move.product_id
                        if product not in return_by_product:
                            return_by_product[product] = 0.0
                        # Lấy quantity từ move line (Odoo 18 dùng field 'quantity')
                        return_qty = sum(returned_move.move_line_ids.mapped('quantity')) or 0.0
                        return_by_product[product] += return_qty

        # -----------------------------------------------------
        # STEP 3: TÍNH TOÁN ERROR LINES VÀ TOTAL RECEIVED
        # -----------------------------------------------------
        # Nhóm tất cả products có error (scrap hoặc return)
        products_with_error = set()
        products_with_error.update(scrap_by_product.keys())
        products_with_error.update(return_by_product.keys())

        # Tạo error_lines - chỉ một line cho mỗi product để tránh duplicate
        for product in products_with_error:
            scrap_qty = scrap_by_product.get(product, 0.0)
            return_qty = return_by_product.get(product, 0.0)
            total_qty_error = scrap_qty + return_qty

            if total_qty_error > 0:
                # Tính quantity received cho sản phẩm này (chỉ tính sản phẩm có error)
                # Chỉ tính moves incoming (nhập kho từ supplier), không tính moves khác
                product_received = 0.0
                for move in self.move_ids:
                    if (move.state == 'done' and 
                        move.product_id == product and
                        move.location_dest_id.usage in ('internal', 'transit')):
                        # Tính quantity received (Odoo 18 dùng field 'quantity' trong move_line_ids)
                        qty_done = sum(move.move_line_ids.mapped('quantity')) or 0.0
                        product_received += qty_done
                        
                        _logger.info(
                            "DEBUG - Product %s (ID: %s) - Move %s: qty_done=%s, product_received=%s (total so far), location_dest=%s",
                            product.display_name, product.id, move.id, qty_done, product_received, move.location_dest_id.usage
                        )
                
                # Lấy unit cost từ purchase line (ưu tiên) hoặc standard price
                unit_cost = 0.0
                
                # Tìm purchase line từ moves của product này
                product_moves = self.move_ids.filtered(
                    lambda m: m.product_id == product and m.state == 'done' and m.purchase_line_id
                )
                if product_moves:
                    # Lấy price_unit từ purchase line đầu tiên tìm thấy
                    unit_cost = product_moves[0].purchase_line_id.price_unit or 0.0
                elif product:
                    unit_cost = product.standard_price or 0.0

                line_cost = total_qty_error * unit_cost

                error_lines.append({
                    'product': product,
                    'scrap_qty': scrap_qty,
                    'return_qty': return_qty,
                    'total_qty': total_qty_error,
                    'received_qty': product_received,  # Thêm received quantity cho sản phẩm này
                    'unit_cost': unit_cost,
                    'cost': line_cost,
                })

                total_error_cost += line_cost
                # Chỉ tính total_received cho các sản phẩm có error
                total_received += product_received

        # Nếu không có lỗi, không làm gì
        if not error_lines:
            _logger.info("No errors found for picking %s", self.name)
            return False

        # -----------------------------------------------------
        # STEP 4: TÌM PURCHASE ORDER VÀ SUPPLIER
        # -----------------------------------------------------
        po = None
        if self.origin:
            po = self.env['purchase.order'].search([
                ('name', '=', self.origin)
            ], limit=1)

        if not po:
            _logger.warning("No PO found for picking %s with origin %s", self.name, self.origin)

        # Tìm supplier
        partner = None
        if po:
            partner = po.partner_id
        elif self.partner_id:
            partner = self.partner_id
        else:
            # Tìm từ purchase lines
            purchase_partners = self.move_ids.mapped('purchase_line_id.order_id.partner_id')
            if purchase_partners:
                partner = purchase_partners[0]

        if not partner:
            raise UserError(
                f"Không tìm thấy supplier cho picking {self.name}. "
                "Vui lòng đảm bảo picking có liên kết với Purchase Order hoặc có partner_id."
            )

        # -----------------------------------------------------
        # STEP 5: TÌM PURCHASE JOURNAL (Vendor Bills Journal)
        # -----------------------------------------------------
        purchase_journal = self.env['account.journal'].sudo().search([
            ('type', '=', 'purchase'),
            ('company_id', '=', self.company_id.id)
        ], limit=1)

        if not purchase_journal:
            raise UserError(
                "Không tìm thấy Purchase Journal! "
                "Vui lòng tạo một journal với type = 'Purchase' trong Accounting > Configuration > Journals."
            )

        # -----------------------------------------------------
        # STEP 6: TẠO VENDOR CREDIT NOTE (Vendor Refund)
        # -----------------------------------------------------
        invoice_lines = []
        for error_line in error_lines:
            product = error_line['product']
            qty = error_line['total_qty']
            unit_cost = error_line['unit_cost']
            
            # Tạo description chi tiết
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
        
        # Validate và post invoice
        try:
            invoice.sudo().action_post()
        except Exception as e:
            _logger.exception("Failed to post invoice %s", invoice.name)
            raise UserError(f"Không thể post invoice: {str(e)}")

        # -----------------------------------------------------
        # STEP 7: TÍNH ERROR RATE
        # -----------------------------------------------------
        total_error_qty = sum(line['total_qty'] for line in error_lines)
        error_rate = (total_error_qty / total_received * 100) if total_received > 0 else 100.0
        
        # Log để debug
        _logger.info(
            "Error rate calculation for picking %s: total_error_qty=%s, total_received=%s, error_rate=%.2f%%",
            self.name, total_error_qty, total_received, error_rate
        )
        for line in error_lines:
            _logger.info(
                "  Product %s: received=%s, scrap=%s, return=%s, total_error=%s",
                line['product'].display_name, 
                line.get('received_qty', 'N/A'),
                line['scrap_qty'], 
                line['return_qty'], 
                line['total_qty']
            )

        # -----------------------------------------------------
        # STEP 8: ĐIỀU CHỈNH SUPPLIER RANK (CẢI THIỆN)
        # -----------------------------------------------------
        threshold = 10.0  # Ngưỡng 10%
        
        # Lấy quality rank hiện tại của supplier
        try:
            quality_rank = partner.x_supplier_quality_rank if partner.x_supplier_quality_rank is not False else 10
        except Exception:
            # Nếu field chưa tồn tại trong database, dùng giá trị mặc định
            quality_rank = 10
        
        # Nếu không có lỗi hoặc error rate < 10%, tăng rank lên 1
        if not error_lines or error_rate < threshold:
            try:
                # Tăng rank lên 1, tối đa là 10
                new_rank = min(quality_rank + 1, 10)
                
                if new_rank > quality_rank:
                    # Lưu rank mới
                    partner.sudo().write({'x_supplier_quality_rank': new_rank})
                    
                    # Log và thông báo
                    reward_info = []
                    if not error_lines:
                        reward_info.append("Không có lỗi chất lượng")
                    else:
                        reward_info.append(f"Error rate: {error_rate:.2f}% (< 10%)")
                    reward_info.append(f"Rank tăng từ {quality_rank} lên {new_rank}")
                    
                    partner.message_post(
                        body=(
                            f"✅ Supplier Quality Rank đã tăng từ {quality_rank} lên {new_rank}. "
                            f"{', '.join(reward_info)}\n"
                            f"Picking: {self.name}\n"
                            f"Rank sẽ tiếp tục tăng nếu chất lượng tốt."
                        )
                    )
                    
                    _logger.info(
                        "Updated supplier quality rank for %s (ID: %d): %d -> %d (reward: +1, error_rate: %.2f%%)",
                        partner.name, partner.id, quality_rank, new_rank, error_rate
                    )
                        
            except Exception as e:
                _logger.exception("Failed to update supplier rank (reward) for partner %s", partner.id)
        
        # Nếu error rate > 10%, giảm rank
        if error_rate > threshold:
            try:
                # Lấy lại quality_rank mới nhất (có thể đã được tăng ở trên)
                try:
                    current_rank = partner.x_supplier_quality_rank if partner.x_supplier_quality_rank is not False else 10
                except Exception:
                    current_rank = 10
                
                # Sử dụng current_rank thay vì quality_rank ban đầu
                quality_rank = current_rank
                
                # Tính toán penalty dựa trên mức độ nghiêm trọng của error rate
                # Error rate càng cao, penalty càng lớn
                penalty_points = 0
                if error_rate >= 50.0:  # Rất nghiêm trọng: >= 50%
                    penalty_points = 3
                elif error_rate >= 30.0:  # Nghiêm trọng: >= 30%
                    penalty_points = 2
                elif error_rate >= 20.0:  # Trung bình: >= 20%
                    penalty_points = 1.5
                else:  # Nhẹ: > 10% nhưng < 20%
                    penalty_points = 1
                
                # Kiểm tra các lần lỗi gần đây để áp dụng phạt tích lũy
                # Tìm các picking gần đây của supplier này có error rate > threshold
                date_90_days_ago = fields.Date.today() - relativedelta(days=90)
                recent_failures = self.env['stock.picking'].search([
                    ('partner_id', '=', partner.id),
                    ('picking_type_id.code', '=', 'incoming'),
                    ('state', '=', 'done'),
                    ('x_supplier_risk', '=', True),
                    ('id', '!=', self.id),  # Loại trừ picking hiện tại
                    ('date_done', '>=', date_90_days_ago)  # 90 ngày gần đây
                ], order='date_done desc', limit=5)
                
                # Nếu có nhiều lần lỗi liên tiếp, tăng penalty
                consecutive_failures = len(recent_failures)
                if consecutive_failures >= 3:
                    # Nếu có 3+ lần lỗi trong 90 ngày, tăng thêm 50% penalty
                    penalty_points = penalty_points * 1.5
                    _logger.info(
                        "Supplier %s has %d recent failures, applying cumulative penalty (50%% increase)",
                        partner.name, consecutive_failures
                    )
                elif consecutive_failures >= 2:
                    # Nếu có 2 lần lỗi, tăng thêm 25% penalty
                    penalty_points = penalty_points * 1.25
                    _logger.info(
                        "Supplier %s has %d recent failures, applying cumulative penalty (25%% increase)",
                        partner.name, consecutive_failures
                    )
                
                # Tính rank mới (làm tròn xuống để đảm bảo là integer)
                penalty_points = int(penalty_points)
                new_rank = max(quality_rank - penalty_points, 0)
                
                # Lưu x_supplier_quality_rank vào database (riêng biệt cho mỗi vendor)
                partner.sudo().write({'x_supplier_quality_rank': new_rank})
                
                # Log chi tiết để tracking
                penalty_info = []
                penalty_info.append(f"Error rate: {error_rate:.2f}%")
                penalty_info.append(f"Penalty points: -{penalty_points}")
                if consecutive_failures > 0:
                    penalty_info.append(f"Recent failures: {consecutive_failures} (cumulative penalty applied)")
                
                partner.message_post(
                    body=(
                        f"Supplier Quality Rank đã giảm từ {quality_rank} xuống {new_rank}. "
                        f"{', '.join(penalty_info)}\n"
                        f"Picking: {self.name}\n"
                        f"Rank sẽ được lưu riêng cho vendor này và tiếp tục giảm nếu có thêm lỗi chất lượng."
                    )
                )

                self.sudo().write({'x_supplier_risk': True})
                
                _logger.info(
                    "Updated supplier quality rank for %s (ID: %d): %d -> %d (penalty: %d, error_rate: %.2f%%, recent_failures: %d)",
                    partner.name, partner.id, quality_rank, new_rank, penalty_points, error_rate, consecutive_failures
                )
                
            except Exception as e:
                _logger.exception("Failed to update supplier rank for partner %s", partner.id)

        # -----------------------------------------------------
        # STEP 9: GHI CHATTER VÀO PICKING VÀ INVOICE
        # -----------------------------------------------------
        error_summary = []
        for line in error_lines:
            product_name = line['product'].display_name
            scrap_info = f"Scrap: {line['scrap_qty']}" if line['scrap_qty'] > 0 else ""
            return_info = f"Return: {line['return_qty']}" if line['return_qty'] > 0 else ""
            info = ", ".join(filter(None, [scrap_info, return_info]))
            error_summary.append(f"- {product_name}: {info} (Cost: {line['cost']:,.0f})")

        self.message_post(
            body=(
                f"Vendor Credit Note đã được tạo tự động. "
                f"Invoice:{invoice.name}. "
                f"Total deduction: {total_error_cost:,.0f}. "
                f"Error rate: {error_rate:.2f}%\n"
                f"\nChi tiết:\n" + "\n".join(error_summary)
            )
        )

        invoice.message_post(
            body=f"Tự động tạo từ Picking: {self.name}"
        )

        return invoice
