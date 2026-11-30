from odoo import api, fields, models, _
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = "sale.order"

    state = fields.Selection(
        selection_add=[
            ("credit_hold", "Credit Hold"),
            ("credit_rejected", "Credit Rejected"),
        ],
    )
    open_receivables_snapshot = fields.Monetary(
        string="Open Receivables",
        compute="_compute_credit_check_fields",
        currency_field="currency_id",
    )
    pending_unbilled_snapshot = fields.Monetary(
        string="Pending / Unbilled Orders",
        compute="_compute_credit_check_fields",
        currency_field="currency_id",
    )
    projected_credit_exposure = fields.Monetary(
        string="Projected Credit Exposure",
        compute="_compute_credit_check_fields",
        currency_field="currency_id",
    )
    credit_overage_amount = fields.Monetary(
        string="Credit Overage",
        compute="_compute_credit_check_fields",
        currency_field="currency_id",
    )
    required_approval_level = fields.Selection(
        [
            ("none", "None"),
            ("level_1", "Level 1 Approver"),
            ("level_2", "Level 2 Approver"),
        ],
        string="Required Approval Level",
        compute="_compute_credit_check_fields",
    )
    credit_override_approved = fields.Boolean(
        string="Credit Override Approved",
        copy=False,
        readonly=True,
    )
    credit_decision_by_id = fields.Many2one(
        "res.users",
        string="Credit Decision By",
        copy=False,
        readonly=True,
    )
    credit_decision_date = fields.Datetime(
        string="Credit Decision Date",
        copy=False,
        readonly=True,
    )
    credit_decision_reason = fields.Text(
        string="Credit Decision Reason",
        copy=False,
    )

    @api.depends(
        "partner_id",
        "partner_id.credit_limit",
        "partner_id.use_partner_credit_limit",
        "partner_id.credit_overage_threshold_l2",
        "partner_id.open_receivables_amount",
        "partner_id.pending_unbilled_orders_amount",
        "amount_total",
        "state",
        "order_line.price_subtotal",
        "order_line.qty_to_invoice",
    )
    def _compute_credit_check_fields(self):
        for order in self:
            partner = order.partner_id.commercial_partner_id
            company = order.company_id or self.env.company
            comp_curr = company.currency_id
            order_curr = order.currency_id or comp_curr
            order_date = order.date_order.date() if order.date_order else fields.Date.context_today(order)

            # Partner amounts are in company currency
            receivables_comp = partner.open_receivables_amount if partner else 0.0
            pending_other_comp = partner.pending_unbilled_orders_amount if partner else 0.0

            # Exclude this order's own contribution if already counted in pending_unbilled_orders_amount
            own_pending_order_curr = 0.0
            if order.state in ("sale", "done"):
                untaxed_to_invoice = sum(
                    line.price_subtotal
                    for line in order.order_line
                    if not line.display_type and line.qty_to_invoice > 0
                )
                if order.amount_untaxed:
                    tax_factor = order.amount_total / order.amount_untaxed
                    own_pending_order_curr = untaxed_to_invoice * tax_factor
                else:
                    own_pending_order_curr = untaxed_to_invoice
            elif order.state == "credit_hold":
                own_pending_order_curr = order.amount_total or 0.0

            if comp_curr != order_curr:
                own_pending_comp = order_curr._convert(
                    own_pending_order_curr, comp_curr, company, order_date
                )
                order_amt_comp = order_curr._convert(
                    order.amount_total or 0.0, comp_curr, company, order_date
                )
            else:
                own_pending_comp = own_pending_order_curr
                order_amt_comp = order.amount_total or 0.0

            adjusted_pending_comp = max(pending_other_comp - own_pending_comp, 0.0)
            projected_comp = receivables_comp + adjusted_pending_comp + order_amt_comp

            # Partner credit limit is in company currency
            limit_comp = partner.credit_limit if partner and partner.use_partner_credit_limit else 0.0
            overage_comp = max(projected_comp - limit_comp, 0.0) if limit_comp > 0 else 0.0

            level = "none"
            if limit_comp > 0 and overage_comp > 0:
                l2_threshold_comp = partner.credit_overage_threshold_l2 or 0.0
                if l2_threshold_comp > 0 and overage_comp > l2_threshold_comp:
                    level = "level_2"
                else:
                    level = "level_1"

            # Convert displayed snapshots to order currency
            if comp_curr != order_curr:
                order.open_receivables_snapshot = comp_curr._convert(
                    receivables_comp, order_curr, company, order_date
                )
                order.pending_unbilled_snapshot = comp_curr._convert(
                    adjusted_pending_comp, order_curr, company, order_date
                )
                order.projected_credit_exposure = comp_curr._convert(
                    projected_comp, order_curr, company, order_date
                )
                order.credit_overage_amount = comp_curr._convert(
                    overage_comp, order_curr, company, order_date
                )
            else:
                order.open_receivables_snapshot = receivables_comp
                order.pending_unbilled_snapshot = adjusted_pending_comp
                order.projected_credit_exposure = projected_comp
                order.credit_overage_amount = overage_comp

            order.required_approval_level = level

    def _check_credit_approver_permission(self):
        self.ensure_one()
        user = self.env.user
        if self.env.su:
            return
        if self.required_approval_level == "level_2":
            if not user.has_group("custom_credit_control.group_credit_approver_level_2"):
                raise UserError(
                    _("Only a Level 2 Credit Approver (Finance Director) can approve this credit overage.")
                )
        else:
            if not (
                user.has_group("custom_credit_control.group_credit_approver_level_1")
                or user.has_group("custom_credit_control.group_credit_approver_level_2")
            ):
                raise UserError(_("You do not have permission to approve credit limit overrides."))

    def action_confirm(self):
        orders_to_hold = self.env["sale.order"]
        for order in self:
            partner = order.partner_id.commercial_partner_id
            limit = partner.credit_limit if partner and partner.use_partner_credit_limit else 0.0
            if (
                limit > 0
                and order.credit_overage_amount > 0
                and not order.credit_override_approved
            ):
                orders_to_hold |= order

        if orders_to_hold:
            orders_to_hold.write({"state": "credit_hold"})
            for order in orders_to_hold:
                level_label = dict(self._fields["required_approval_level"].selection).get(
                    order.required_approval_level, order.required_approval_level
                )
                order.message_post(
                    body=_(
                        "Order placed on <b>Credit Hold</b>.<br/>"
                        "Customer Credit Limit: %(limit).2f %(curr)s<br/>"
                        "Projected Exposure: %(exp).2f %(curr)s<br/>"
                        "Credit Overage: %(overage).2f %(curr)s<br/>"
                        "Required Routing: <b>%(level)s</b>."
                    )
                    % {
                        "limit": order.partner_id.commercial_partner_id.credit_limit,
                        "curr": (order.company_id or self.env.company).currency_id.symbol or "",
                        "exp": order.projected_credit_exposure,
                        "overage": order.credit_overage_amount,
                        "level": level_label,
                    }
                )

        remaining_orders = self - orders_to_hold
        if remaining_orders:
            super(SaleOrder, remaining_orders).action_confirm()

        if orders_to_hold:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Credit Limit Exceeded"),
                    "message": _("This order exceeds the customer's credit limit and has been placed on Credit Hold."),
                    "type": "warning",
                    "sticky": False,
                },
            }
        return True

    def action_approve_credit_override(self):
        now = fields.Datetime.now()
        for order in self:
            if order.state != "credit_hold":
                continue
            order._check_credit_approver_permission()
            reason = (order.credit_decision_reason or "").strip()
            if not reason:
                raise UserError(_("Please enter a credit decision reason before approving."))

            order.write(
                {
                    "credit_override_approved": True,
                    "credit_decision_by_id": self.env.user.id,
                    "credit_decision_date": now,
                    "state": "draft",  # Temporarily return to draft so standard action_confirm can confirm it
                }
            )
            order.message_post(
                body=_(
                    "<b>Credit Override Approved</b> by %(user)s on %(dt)s.<br/>Reason: %(reason)s"
                )
                % {
                    "user": self.env.user.name,
                    "dt": now,
                    "reason": reason,
                }
            )
            # Call super action_confirm directly on draft state
            super(SaleOrder, order).action_confirm()
        return True

    def action_reject_credit_override(self):
        now = fields.Datetime.now()
        for order in self:
            if order.state != "credit_hold":
                continue
            order._check_credit_approver_permission()
            reason = (order.credit_decision_reason or "").strip()
            if not reason:
                raise UserError(_("Please enter a rejection reason before rejecting."))

            order.write(
                {
                    "state": "credit_rejected",
                    "credit_override_approved": False,
                    "credit_decision_by_id": self.env.user.id,
                    "credit_decision_date": now,
                }
            )
            order.message_post(
                body=_(
                    "<b>Credit Override Rejected</b> by %(user)s on %(dt)s.<br/>Reason: %(reason)s"
                )
                % {
                    "user": self.env.user.name,
                    "dt": now,
                    "reason": reason,
                }
            )
        return True

    def action_draft(self):
        # Allow resetting from credit_hold or credit_rejected back to draft
        res = super().action_draft()
        self.filtered(lambda s: s.credit_override_approved).write({
            "credit_override_approved": False,
        })
        return res
