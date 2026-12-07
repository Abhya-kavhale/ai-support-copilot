# seed.py — create demo data so you can log in and click around
# immediately, without registering anything by hand.
#
# Run:  python seed.py
# Safe to run twice: it wipes the database first, then recreates it.
#
# Demo org: "Acme Support"
#   admin@acme.test    / admin123     (admin)
#   agent@acme.test    / agent123     (agent)
#   customer@acme.test / customer123  (customer)
# Phase 5: the platform org + Super Admin, who manages
# organisations (see app/routers/platform.py):
#   super@platform.test / super123    (super_admin)
# All seeded users are email_verified=True, so the Phase 5
# login enforcement does not lock out the demo accounts.
# Plus 3 sample tickets and 6 knowledge-base documents (Phase 2),
# chunked and indexed so the copilot answers straight away.

from app.classifier import classify_ticket
from app.database import Base, SessionLocal, engine
from app.models import Document, Order, Organisation, Ticket, User
from app.rag import ingest_document
from app.security import hash_password

# Start clean so re-running the script never duplicates rows.
Base.metadata.drop_all(bind=engine)
Base.metadata.create_all(bind=engine)

db = SessionLocal()

org = Organisation(name="Acme Support")
db.add(org)
db.flush()  # gives org.id so the users below can reference it

# Phase 5: the platform organisation. It is not a customer
# company — it exists so the Super Admin has an org to belong
# to (every user needs one), and so platform routes have a
# home. The Super Admin manages orgs, never tickets.
platform_org = Organisation(name="Platform")
db.add(platform_org)
db.flush()

super_admin = User(
    org_id=platform_org.id, email="super@platform.test",
    hashed_password=hash_password("super123"), role="super_admin",
    email_verified=True,
)
db.add(super_admin)
db.flush()

admin = User(
    org_id=org.id, email="admin@acme.test",
    hashed_password=hash_password("admin123"), role="admin",
    email_verified=True,
)
agent = User(
    org_id=org.id, email="agent@acme.test",
    hashed_password=hash_password("agent123"), role="agent",
    email_verified=True,
)
customer = User(
    org_id=org.id, email="customer@acme.test",
    hashed_password=hash_password("customer123"), role="customer",
    email_verified=True,
)
db.add_all([admin, agent, customer])
db.flush()  # gives each user an id

tickets = [
    Ticket(
        org_id=org.id, created_by=customer.id, assigned_to=agent.id,
        title="Cannot reset my password",
        description="The reset email never arrives, checked spam too.",
        status="in_progress", priority="high",
    ),
    Ticket(
        org_id=org.id, created_by=customer.id,
        title="Refund for duplicate charge",
        description="I was charged twice for the March invoice.",
        status="open", priority="urgent",
    ),
    Ticket(
        org_id=org.id, created_by=customer.id, assigned_to=agent.id,
        title="How do I export my data?",
        description="Need a CSV export of last quarter's tickets.",
        status="resolved", priority="low",
    ),
]
for t in tickets:
    c = classify_ticket(t.title, t.description)
    t.category = c.category
    t.sentiment = c.sentiment
    t.department = c.department
    t.suggested_action = c.suggested_action
    if t.status == "resolved":
        from datetime import datetime, timedelta

        # created_at is only filled in on INSERT, so it is None
        # here — use "now minus 5h created, now resolved" instead.
        t.created_at = datetime.utcnow() - timedelta(hours=5)
        t.resolved_at = datetime.utcnow()
db.add_all(tickets)
db.flush()

# Phase 3: demo orders so get_order_status answers from real rows.
orders = [
    Order(org_id=org.id, order_number="#4821", status="shipped — arriving in 2 days", total_amount=49.00),
    Order(org_id=org.id, order_number="#1001", status="delivered", total_amount=19.00),
    Order(org_id=org.id, order_number="#1002", status="processing", total_amount=99.00),
]
db.add_all(orders)
db.flush()

DOCS = [
    ("Refund Policy",
     "Our refund policy allows customers to request a full refund within 30 days of purchase if the product is unused and in its original packaging. "
     "Refunds are processed to the original payment method within 5 to 7 business days after approval. "
     "To request a refund, contact support with your order number and reason for the return. "
     "Digital downloads are not eligible for a refund once downloaded, except where required by law. "
     "If a product arrives damaged or defective, we will replace it free of charge or issue a full refund, whichever you prefer. "
     "Partial refunds apply when only part of an order is returned. The refunded amount is calculated on the price of the returned items only, and original shipping charges are not refunded unless the return is due to our error. "
     "Refunds for subscription plans are pro-rated: you are refunded for the unused full months remaining on your plan. "
     "If you paid by card, the refund appears on your statement within 5 to 7 business days. Bank transfers can take up to 10 business days. "
     "To check the status of a refund, log in to your account, go to Orders, and click Track Refund, or contact support with your order number."),
    ("Password Reset",
     "To reset your password, go to the login page and click Forgot Password. "
     "Enter the email address linked to your account and we will send you a password reset link that expires after 60 minutes. "
     "Click the link, choose a new password with at least 8 characters, and confirm it. "
     "Your new password must include at least one number and one uppercase letter. Passwords cannot be the same as your previous three passwords. "
     "If you do not receive the email within a few minutes, check your spam or junk folder, and make sure you entered the address you registered with. "
     "You can request a new reset link after 5 minutes if the first one does not arrive. "
     "For security, you will be signed out of all other devices after a password reset. If you did not request the reset, contact support immediately so we can secure your account. "
     "If the reset link says it has expired, request a fresh one from the login page — links expire after 60 minutes for your protection."),
    ("Pricing Plans",
     "We offer three pricing plans. The Starter plan costs 19 dollars per month and includes 3 agents and 500 tickets per month. "
     "The Growth plan costs 49 dollars per month and includes 10 agents, unlimited tickets, and AI copilot answers. "
     "The Enterprise plan costs 99 dollars per month per agent and adds custom roles, audit logs, single sign-on, and priority support. "
     "All plans include a 14 day free trial and you can cancel at any time. Annual billing gives a 20 percent discount on every plan. "
     "If you go over your ticket limit on Starter, extra tickets cost 10 cents each, or you can upgrade to Growth at any time and the change applies immediately. "
     "Non-profit organisations get a 50 percent discount on Growth and Enterprise with valid documentation. "
     "To change your plan, go to Settings, then Billing, then Change Plan. Downgrades take effect at the end of the current billing period."),
    ("Shipping Information",
     "Orders are shipped within 2 business days. Standard shipping takes 5 to 7 business days and is free for orders over 50 dollars. "
     "Express shipping takes 2 to 3 business days and costs 12 dollars. International shipping takes 10 to 14 business days and costs 25 dollars. "
     "You can track your order from the tracking link in your confirmation email. The tracking page updates once the courier scans the parcel. "
     "If your order has not arrived after 14 days, contact support with your order number and we will open an investigation with the courier. "
     "Deliveries are made Monday to Saturday, excluding public holidays. If nobody is home, the courier leaves a card and the parcel can be collected from the nearest pickup point within 7 days. "
     "We ship to most countries. A small number of remote regions may take 3 extra business days."),
    ("Warranty",
     "Every product comes with a 1 year warranty covering manufacturing defects and hardware faults. "
     "The warranty does not cover accidental damage, water damage, or normal wear and tear. "
     "To make a warranty claim, contact support with your order number, a description of the fault, and photos if possible. "
     "Approved claims are repaired or replaced within 10 business days. If the same fault appears three times, we replace the product outright. "
     "Extended warranty for a second year is available at checkout for 15 percent of the product price. "
     "Warranty service is free, including return shipping. You will receive a prepaid return label by email after your claim is approved. "
     "Products repaired under warranty are covered for the remainder of the original warranty period, or 90 days, whichever is longer."),
    ("Account Deletion",
     "To delete your account, go to Settings, then Account, then Delete Account. "
     "You will be asked to confirm with your password. Account deletion is permanent and removes your profile, tickets, and saved data within 30 days. "
     "Your billing history is kept for legal and tax reasons, even after deletion. "
     "If you only want a break, you can deactivate your account instead, and reactivate it any time by logging in again. Deactivation hides your profile but keeps your data. "
     "Before deleting, export anything you need: go to Settings, then Data, then Export. The export includes your tickets and documents as a zip file. "
     "If you delete your account by mistake, contact support within 7 days — we may be able to restore it from backup, but we cannot promise this."),
    ("Data Export",
     "You can export your data at any time. Go to Settings, then Data, then Export to download a zip file containing your tickets, documents, and audit logs. "
     "Exports include up to 12 months of history. The export file is ready within 10 minutes and the download link expires after 24 hours. "
     "You can request one export per day. Exports are in CSV format for tickets and JSON format for documents. "
     "If your export is large, we split it into multiple files of 5000 records each."),
    ("Support Hours & Contact",
     "Our support team is available Monday to Friday, 9 AM to 6 PM IST, excluding public holidays. "
     "You can reach us by email at support@acme.test, through live chat on the dashboard, or by raising a ticket. "
     "Live chat replies usually arrive within 5 minutes during working hours. Email queries are answered within 4 business hours. "
     "Urgent issues marked as urgent priority are handled first and get a first response within 1 hour. "
     "Outside working hours, the AI copilot answers common questions instantly, and a human agent follows up the next working day."),
    ("Security & SSO",
     "Enterprise plan customers can enable single sign-on (SSO) with SAML and SCIM user provisioning. "
     "Two-factor authentication (2FA) is available on all plans and can be enforced by admins for their whole organisation. "
     "All data is encrypted in transit with TLS and at rest with AES-256. "
     "We run daily backups and keep them for 30 days. Admins can view the audit log to see who did what and when. "
     "Sessions expire after 60 minutes of inactivity, and you can sign out of all devices from Settings, then Security."),
    ("Free Trial",
     "Every plan starts with a 14 day free trial. You do not need a credit card to start the trial. "
     "During the trial you get full access to the Growth plan features, including the AI copilot. "
     "When the trial ends, your account switches to the Starter plan unless you choose a paid plan. "
     "Trial data is kept for 30 days after the trial ends, so you can upgrade later without losing anything."),
]

total_chunks = 0
for title, content in DOCS:
    doc = Document(title=title, content=content, file_type="txt",
                   org_id=org.id, uploaded_by=admin.id)
    db.add(doc)
    db.flush()
    total_chunks += ingest_document(db, doc)

db.commit()
db.close()

print("Seeded 'Acme Support':")
print("  admin@acme.test    / admin123")
print("  agent@acme.test    / agent123")
print("  customer@acme.test / customer123")
print("  super@platform.test / super123  (super_admin, Platform org)")
print("  + 3 sample tickets")
print("  + 3 demo orders (#4821 shipped, #1001 delivered, #1002 processing)")
print(f"  + {len(DOCS)} knowledge docs, {total_chunks} chunks indexed")
