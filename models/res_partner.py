from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    open_receivables_amount = fields.Monetary(
        string="Open Receivables",
        compute="_compute_credit_exposure_metrics",
        currency_field="currency_id",
        help="Total unpaid amount from posted customer invoices/refunds in company currency.",
    )
    pending_unbilled_orders_amount = fields.Monetary(
        string="Pending / Unbilled Orders",
        compute="_compute_credit_exposure_metrics",
        currency_field="currency_id",
        help="Total unbilled amount from confirmed/credit-held sales orders in company currency.",
    )
    total_credit_exposure = fields.Monetary(
        string="Total Credit Exposure",
        compute="_compute_credit_exposure_metrics",
        currency_field="currency_id",
        help="Sum of open receivables and pending unbilled orders in company currency.",
    )
    credit_overage_threshold_l2 = fields.Monetary(
        string="Level 2 Overage Threshold",
        currency_field="currency_id",
        help="Overage above credit limit requiring Level 2 approval. Set to 0 to allow Level 1 for all overages.",
    )

    def _compute_credit_exposure_metrics(self):
        Move = self.env["account.move"]
        SaleOrder = self.env["sale.order"]

        for partner in self:
            commercial_partner = partner.commercial_partner_id
            company = self.env.company
            comp_currency = company.currency_id

            # 1. Open receivables on posted customer invoices/refunds
            # Exclude invoices that are 'paid', 'reversed', or 'in_payment' (registered payment)
            moves = Move.search(
                [
                    ("commercial_partner_id", "=", commercial_partner.id),
                    ("company_id", "=", company.id),
                    ("state", "=", "posted"),
                    ("move_type", "in", ["out_invoice", "out_refund"]),
                    ("payment_state", "not in", ["paid", "reversed", "in_payment"]),
                ]
            )
            receivables = 0.0
            for move in moves:
                sign = -1.0 if move.move_type == "out_refund" else 1.0
                residual_in_move_curr = move.amount_residual or 0.0
                # Convert to company currency if move currency differs
                move_curr = move.currency_id or comp_currency
                if move_curr != comp_currency:
                    converted = move_curr._convert(
                        residual_in_move_curr,
                        comp_currency,
                        company,
                        move.date or fields.Date.context_today(self),
                    )
                else:
                    converted = residual_in_move_curr
                receivables += sign * converted

            # 2. Pending / unbilled orders: confirmed ('sale', 'done') and orders on 'credit_hold'
            pending_orders = SaleOrder.search(
                [
                    ("partner_id.commercial_partner_id", "=", commercial_partner.id),
                    ("company_id", "=", company.id),
                    ("state", "in", ["sale", "done", "credit_hold"]),
                ]
            )
            unbilled = 0.0
            for order in pending_orders:
                order_curr = order.currency_id or comp_currency
                order_date = order.date_order.date() if order.date_order else fields.Date.context_today(self)

                if order.state == "credit_hold":
                    # Order is held before confirmation, entire amount is pending commitment
                    amt = order.amount_total or 0.0
                else:
                    # Sale / Done: consider lines with remaining quantity to invoice (including tax proportion)
                    untaxed_to_invoice = sum(
                        line.price_subtotal
                        for line in order.order_line
                        if not line.display_type and line.qty_to_invoice > 0
                    )
                    # Approximate with tax ratio if amount_untaxed > 0, else untaxed_to_invoice
                    if order.amount_untaxed:
                        tax_factor = order.amount_total / order.amount_untaxed
                        amt = untaxed_to_invoice * tax_factor
                    else:
                        amt = untaxed_to_invoice

                if order_curr != comp_currency:
                    converted_amt = order_curr._convert(
                        amt,
                        comp_currency,
                        company,
                        order_date,
                    )
                else:
                    converted_amt = amt
                unbilled += max(converted_amt, 0.0)

            partner.open_receivables_amount = max(receivables, 0.0)
            partner.pending_unbilled_orders_amount = max(unbilled, 0.0)
            partner.total_credit_exposure = (
                partner.open_receivables_amount + partner.pending_unbilled_orders_amount
            )
