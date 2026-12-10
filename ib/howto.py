"""Plain-words help for every IB page: what the page is for and how to use it, for an owner who is not technical.
Shown as a "How this page works" box at the top of each page and all together on the IB guide page."""

PAGES = [
    ("staff_ibs", "IB partners (the list)", "Who your partners are and what they have earned.", [
        "Every partner (IB) is one row: their code, how many clients they brought, and the money waiting for them.",
        "Click a partner's code to open their page and approve, change or pay them.",
        "Commissions are worked out by themselves every few minutes. The button 'Work out commissions now' does it at once.",
    ]),
    ("staff_ib_detail", "One partner", "Everything about one partner, and the decisions about them.", [
        "A new partner waits here as 'Pending'. Choose a plan, then press Approve. Reject if you do not want them.",
        "Suspend stops new earnings without deleting anything.",
        "Allow invites lets the partner bring in their own sub-partners.",
        "You can move the partner under another partner, take back a wrong commission, or pay what they have earned.",
    ]),
    ("staff_ib_tree", "IB network (the tree)", "Who sits under whom.", [
        "Each partner appears under the partner who invited them.",
        "The tree can only be as deep as you allow in 'IB network limits'.",
        "Nothing can be changed here; it is for looking only.",
    ]),
    ("staff_ib_payouts", "IB payouts", "Paying partners what they earned.", [
        "Top: partners who asked to be paid. Middle: partners with money ready. Bottom: every payout already made.",
        "Money moves only when you press Pay. It goes to the partner's CRM wallet or to the MT5 account they chose.",
        "A payout that failed can be tried again. 'Download' gives the list for your accountant.",
    ]),
    ("ib_plans", "Partner plans", "How much a partner earns.", [
        "A plan is a price list: so many dollars for each lot their clients trade, a share of deposits, or a one-time amount per new trader.",
        "Each partner is given one plan when you approve them.",
        "'Minimum payout' is the smallest amount a partner can ask for.",
        "A special rate for certain symbols (for example gold) is set on the 'IB rebate' page, by family, so you never type symbol names.",
    ]),
    ("ib_rebates", "IB rebate", "Dollars per lot, by kind of instrument.", [
        "One row per plan, one box per family: Forex, Gold, Silver, Indices, Energy, Crypto, Everything else.",
        "Type how many dollars the partner earns per lot in that family. Leave a box empty to use 'Everything else'.",
        "Press Save. The new rates count for trades closed from now on.",
    ]),
    ("ib_spreads", "IB spread options", "Extra spread a partner can choose, and earn from.", [
        "Each option is one group on the trading server with a wider spread. The group decides which symbols can be traded.",
        "Partners pick an option on their own page. Their new clients' live accounts open in that group.",
        "Open 'Symbols in this group' to see exactly what those clients can trade.",
    ]),
    ("ib_network", "IB network limits", "How deep the partner tree can go, and how long earnings wait.", [
        "Maximum depth: how many levels of sub-partners are allowed under a partner.",
        "Hold days: how many days a commission waits before the partner can be paid, in case a trade or deposit is reversed.",
    ]),
    ("partner_home", "Partner page (what the partner sees)", "The partner's own page.", [
        "Their personal link: every trader who signs up through it becomes their client.",
        "Their earnings, the money ready to be paid, and a button to ask for payment.",
        "Their spread choice, with the symbols of each group shown, and invitations for sub-partners if you allowed it.",
    ]),
]

BY_KEY = {key: (title, purpose, steps) for key, title, purpose, steps in PAGES}
