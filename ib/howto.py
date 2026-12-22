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
    ("ib_symbol_groups", "Symbol groups", "Step 1: lists of symbols that are paid together.", [
        "Make a group, for example Gold or Majors. Its page lists every symbol: tick the ones in the group and type the rebate (USD per lot) next to each. Search narrows the list.",
        "Use the exact name the account's group uses: XAUUSD.c and XAUUSD.cnt are two different symbols.",
        "Adding or taking out a symbol updates every rule that uses the group.",
    ]),
    ("ib_plans", "Rebate rules", "Step 2: how much an IB earns per lot.", [
        "A rule is made of symbol groups. Each symbol pays the rebate you typed in its group (on the group page, with its tick). Use 'Same rebate for all ticked' there to fill many at once.",
        "A rule pays only the symbols of its groups. The company markup is set for each group on the rule page; a rebate above it is refused. Leave it empty to skip the check.",
        "Step 3: open an IB, choose the rule in the dropdown and tick the account types its clients may open. It applies to that IB's clients automatically.",
        "A sub-IB can never be given more than the IB above, and rebates cannot go above the company's markup when one is set.",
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
