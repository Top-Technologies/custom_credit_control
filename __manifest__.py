{
    "name": "Credit Limit Hard Block & Approval (C-03)",
    "version": "1.0",
    "category": "Sales/Accounting",
    "summary": "Hard block sales orders exceeding customer credit limit with multi-tier approval hierarchy.",
    "depends": ["base", "sale_management", "account", "mail"],
    "data": [
        "security/credit_security.xml",
        "security/ir.model.access.csv",
        "views/res_partner_views.xml",
        "views/sale_order_views.xml",
    ],
    "installable": True,
    "application": False,
    "license": "LGPL-3",
}
