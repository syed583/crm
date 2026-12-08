"""Starting wording for the three legal pages, written around what this CRM actually does.

These are drafts, not legal advice. Parts in [square brackets] are facts only the company knows; a page keeps its
"draft" warning while any remain. A lawyer for the licence has to check the wording before real clients accept it.
{company} and {retention} are filled in from Settings.
"""

TERMS = """1. Who we are
This agreement is between you and [legal company name], trading as {company}, registration number [registration number], registered at [registered address], licensed by [regulator] under licence number [licence number] ("we", "us").

2. When this agreement applies
You accept it when you open an account with us. Read it together with the Risk disclosure and the Privacy policy. If you do not agree, do not open an account.

3. Who may open an account
You must be at least 18, acting for yourself (or authorised to act for the company you register), and living in a country where we are allowed to offer our services. We do not accept residents of [restricted countries]. We may refuse an application without giving a reason where the law allows.

4. Verification
Before a real account is opened we check who you are. We may ask for an identity document (front and back), proof of address, a bank statement, photos of your face, and information about your work, source of money, tax country, political exposure and whether you are a US person. Companies must also give company documents, owners and authorised signatories. You must tell us when your details change. We may ask again at any time and may limit your account until we receive what we need.

5. Your accounts and passwords
Trading takes place on MetaTrader 5. Account types, spreads, commissions, minimum deposit and leverage are shown when you open the account. Demo accounts use pretend money. Keep your passwords and your login codes secret and tell us at once if someone else may know them. Instructions given with your login details are treated as yours.

6. Deposits and withdrawals
You ask for a deposit or withdrawal in your account; our team checks it before the money moves. Send money only from, and withdraw only to, accounts in your own name. We may refuse, delay or return a payment to meet anti money laundering rules or to correct an error. Processing time is normally [number] business days. Our fees: [fees, or "none"]. Fees charged by banks or payment companies are yours.

7. Orders and execution
We [act as your counterparty / pass your orders to liquidity providers / both] when you trade. This can create a conflict between your interest and ours; our approach to conflicts is: [short description]. Prices move quickly, so an order may be filled at a different price from the one you saw. We may cancel or correct trades made on a clearly wrong price or through abuse of a system fault.

8. Margin and closing of positions
You must keep enough money in the account for your open positions. Margin call level: [percent]. Stop out level: [percent]. At the stop out level positions may be closed without asking you. Negative balance protection: [we do / we do not] bring a negative balance back to zero.

9. Bonuses, offers and competitions
Each offer shows its own conditions, which form part of this agreement for anyone who takes it. A bonus given as credit supports your margin but is not your money until its conditions are met. Credit may be removed when it expires, when you withdraw, or when the offer was used unfairly. Competitions show other participants your first name, the first letter of your last name (or the nickname you choose), your return and your number of trades.

10. Copy trading
If you follow another trader, their trades are copied to your account automatically. Copying takes a few seconds, so your price and result can differ from theirs. If the trader closes part of a trade, your whole copied trade is closed. You can stop at any time; trades already open stay open until you close them. The trader's commission is a percentage of your profit on copied trades only. No commission is charged on a loss, and an earlier loss must be made back before commission is charged again. Commission already paid is not returned after a later loss. We may keep a share of the commission.

11. PAMM funds
Money you invest in a PAMM fund moves out of your account into the fund's account, where a manager trades it. You share profit and loss in proportion to your investment. You pay the manager's commission only on your own profit, when you take money out; none is charged on a loss. A fund may require your money to stay for a stated number of days.

12. Introducing partners
If a partner introduced you, we may pay them a commission based on your trading or deposits. This does not change your agreement with us.

13. What you must not do
Do not use the service for money laundering, fraud, using another person's identity, taking advantage of price or system errors, or abusing offers. We may then suspend your account, cancel affected trades or bonuses, and report the matter to the authorities.

14. Our responsibility
We are not responsible for losses caused by your trading decisions, market movement, or events outside our reasonable control, such as failures of the internet, power or third party systems. Nothing here limits a responsibility that the law does not allow us to limit.

15. Closing your account
You may ask us to close your account at any time after closing your positions. We may close it with [number] days' notice, or at once for a serious breach or when the law requires. Money that is yours is returned after what you owe us is taken off.

16. Complaints
Raise a complaint from Support in your account, choosing "Complaint", or write to [complaints email]. We will confirm we have it within [number] business days and give our answer within [number] business days. If you are not satisfied you may contact [ombudsman or regulator and how to reach them].

17. Changes and governing law
We may change this agreement and will tell you before a change that matters takes effect. The law of [country] applies, and disputes go to [courts or arbitration body].
"""

RISK = """Read this before you trade. Trading foreign exchange, metals, indices, shares, crypto and other contracts for difference (CFDs) carries a high level of risk. It is not suitable for everyone. Only trade money you can afford to lose.

1. Leverage
We offer leverage up to 1:[highest leverage]. Leverage multiplies both profit and loss. At 1:500, a price move of 0.2% against you can lose the whole margin of a position.

2. You can lose all your money
You can lose everything you deposit. [Losses cannot go below zero because we provide negative balance protection / You can lose more than you deposit and would owe the difference.]
[If your regulator requires it: "X% of retail accounts lose money when trading CFDs with this company."]

3. Market and price risk
Prices can jump, especially around news, at the market open and close, and when few people are trading. A stop loss does not guarantee your exit price. Spreads can widen and some products can stop trading.

4. Technology risk
Platforms, internet connections and phones can fail or be slow. An order may be delayed or not reach the market.

5. Copy trading and PAMM
Past results of a trader or fund do not predict future results. A trader or manager can lose your money. Copied trades can be filled at a worse price than the trader's. You remain responsible for choosing whom to follow and how much to put in.

6. Bonuses
A bonus can encourage you to trade more than you should. Read its conditions first.

7. Crypto
Crypto prices can move very sharply and these products may have less legal protection than others.

8. No advice
We do not tell you what to buy or sell. Anything we publish is information, not advice. If you are unsure, ask an independent financial adviser.
"""

PRIVACY = """[Legal company name], trading as {company} ("we"), looks after your personal information. This page says what we collect, why, and your choices.

1. What we collect
- Your name, email, phone, country, date of birth and language.
- Identity documents (front and back), proof of address, bank statements and photos of your face.
- Your work, source of money, income range, trading experience, tax country and number, political exposure and US person status. For companies, details of owners, directors and signatories.
- Trading accounts, orders, deposits, withdrawals, bonuses and your wallet.
- Bank or wallet details for payments, which are stored encrypted.
- Messages you send to support.
- When and from where you sign in: time, internet address and device.
- Your Telegram chat, only if you connect Telegram alerts.

2. Why we use it
- To open and run your account and carry out your instructions.
- To check identity and meet anti money laundering, tax and other legal duties.
- To protect your account and detect fraud.
- To answer you and send account messages and statements.
- To send offers, only if you agreed. You can withdraw that agreement at any time in your profile.

3. Face photos
We ask for your consent before we process identity documents and face photos. Our team compares the photos with your document. Text on documents is read on our own server to help check names and expiry dates.

4. Who sees it
Only our staff who need it for their work. We also share what is necessary with: the trading platform and price providers, payment and banking providers, email and messaging services (including Telegram if you connect it), professional advisers, and regulators, courts and law enforcement when the law requires. A partner who introduced you can see your first name, the first letter of your last name, your country and whether you are verified. We do not sell your information.
Some of these may be outside your country: [list countries and the safeguard used].

5. How long we keep it
We keep account and identity records for {retention} years after your account is closed, or longer if the law requires, then delete them or remove your identity from them.

6. Keeping it safe
Access is limited by role and recorded, staff sign in with a second code, and uploaded documents are never public. No system is completely safe; tell us at once if you suspect misuse.

7. Your rights
Depending on where you live you may ask to see, correct, delete or receive your information, object to a use, or withdraw a consent. Some records we must keep by law. Write to [privacy email]. You may also complain to [data protection authority].

8. Cookies
We use only the cookies needed to keep you signed in and to protect forms.

9. Changes
We will update this page when how we use information changes.
"""
