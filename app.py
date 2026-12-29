import csv
import base64
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import traceback
import uuid
from flask_migrate import Migrate
from decimal import Decimal, ROUND_HALF_UP
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlparse

from dotenv import load_dotenv
from flask import (Flask, abort, current_app, flash, jsonify, redirect,
                   render_template, render_template_string, request, send_from_directory,
                   session, url_for)
from flask_login import (LoginManager, UserMixin, current_user, login_required,
                        login_user, logout_user)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, func, or_, inspect
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:
    Fernet = None
    InvalidToken = Exception

ROOT = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(ROOT, ".env"))
db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()
login_manager.login_view = "login"
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
CROPS = [
    "Tomato", "Onion", "Paddy", "Groundnut", "Chilli", "Potato",
    "Wheat", "Corn", "Bajra", "Jowar", "Ragi", "Soybean", "Mustard",
    "Cotton", "Sugarcane", "Turmeric", "Ginger", "Garlic", "Brinjal",
    "Ladyfinger", "Cabbage", "Cauliflower", "Carrot", "Cucumber", "Peas",
    "Capsicum", "Radish", "Drumstick", "Ridge Gourd",
    "Green Gram", "Black Gram", "Chickpea", "Mango", "Coconut",
    "Sesame", "Sunflower", "Coriander",
]
CROP_ALIASES = {
    "Corn": ("Maize",),
    "Ladyfinger": ("Ladies Finger", "Okra"),
}
REMOVED_CROPS = ("Banana",)


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def commit_or_rollback():
    try:
        db.session.commit()
        return True
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Database write failed")
        return False


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), unique=True, index=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, index=True)
    phone = db.Column(db.String(30))
    active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    farmer_profile = db.relationship("FarmerProfile", backref="user", uselist=False, cascade="all, delete-orphan", foreign_keys="FarmerProfile.user_id")
    business_profile = db.relationship("BusinessProfile", backref="user", uselist=False, cascade="all, delete-orphan", foreign_keys="BusinessProfile.user_id")

    def set_password(self, value):
        self.password_hash = generate_password_hash(value)

    def check_password(self, value):
        return check_password_hash(self.password_hash, value)


class FarmerProfile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False)
    land_size = db.Column(db.Float)
    survey_number = db.Column(db.String(100))
    village = db.Column(db.String(100))
    district = db.Column(db.String(100))
    state = db.Column(db.String(100))
    id_last4 = db.Column(db.String(4))
    document_ref = db.Column(db.String(255))
    verification_status = db.Column(db.String(20), default="pending", nullable=False)
    verification_reason = db.Column(db.String(500))
    decided_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    decided_at = db.Column(db.DateTime)
    phone_public = db.Column(db.Boolean, default=False, nullable=False)
    payout_account = db.Column(db.String(255))
    payout_status = db.Column(db.String(40), default="not_configured")
    pincode = db.Column(db.String(10))
    self_shipment_preference = db.Column(db.String(20), default="third_party")
    bank_holder_name = db.Column(db.String(160))
    bank_name = db.Column(db.String(160))
    encrypted_account_number = db.Column(db.Text)
    bank_account_mask = db.Column(db.String(4))
    ifsc = db.Column(db.String(11))
    upi_id = db.Column(db.String(160))

    @property
    def masked_account(self):
        return ("**** " + self.bank_account_mask) if self.bank_account_mask else None


class BusinessProfile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False)
    business_name = db.Column(db.String(160))
    gst_number = db.Column(db.String(30))
    verification_status = db.Column(db.String(20), default="pending")
    decided_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    decided_at = db.Column(db.DateTime)
    buyer_type = db.Column(db.String(20), default="retailer")
    delivery_address = db.Column(db.String(500))
    district = db.Column(db.String(100))
    state = db.Column(db.String(100))
    pincode = db.Column(db.String(10))


class Crop(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    slug = db.Column(db.String(120), unique=True, nullable=False)


class CropListing(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    crop_id = db.Column(db.Integer, db.ForeignKey("crop.id"), nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    quantity_kg = db.Column(db.Float, nullable=False)
    price_per_kg = db.Column(db.Float, nullable=False)
    location = db.Column(db.String(180), nullable=False)
    state = db.Column(db.String(100))
    district = db.Column(db.String(100))
    market = db.Column(db.String(100))
    harvest_date = db.Column(db.Date, nullable=False)
    grade = db.Column(db.String(40), default="A")
    organic = db.Column(db.Boolean, default=False)
    image_filename = db.Column(db.String(255))
    status = db.Column(db.String(30), default="active", nullable=False, index=True)
    exceptional_reason = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, default=utcnow)
    crop = db.relationship("Crop")
    farmer = db.relationship("User", foreign_keys=[farmer_id])


class MarketPrice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    crop_id = db.Column(db.Integer, db.ForeignKey("crop.id"), nullable=False, index=True)
    state = db.Column(db.String(100), index=True)
    district = db.Column(db.String(100), index=True)
    market = db.Column(db.String(100), index=True)
    price = db.Column(db.Float, nullable=False)
    price_date = db.Column(db.Date, nullable=False, index=True)
    is_verified = db.Column(db.Boolean, default=False, nullable=False)
    source = db.Column(db.String(255))
    min_price = db.Column(db.Float)
    max_price = db.Column(db.Float)
    arrivals_qty = db.Column(db.Float)
    variety = db.Column(db.String(100))
    grade = db.Column(db.String(40))
    crop = db.relationship("Crop")


class ModelRun(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    crop_id = db.Column(db.Integer, db.ForeignKey("crop.id"), nullable=False, index=True)
    scope = db.Column(db.String(255), nullable=False)
    horizon = db.Column(db.Integer, nullable=False)
    trained_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    rows = db.Column(db.Integer, nullable=False)
    first_date = db.Column(db.Date)
    last_date = db.Column(db.Date)
    metrics = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    model_path = db.Column(db.String(255))
    crop = db.relationship("Crop")


class PriceRule(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    crop_id = db.Column(db.Integer, db.ForeignKey("crop.id"), nullable=False)
    market = db.Column(db.String(100))
    grade = db.Column(db.String(40))
    min_pct = db.Column(db.Float, nullable=False)
    max_pct = db.Column(db.Float, nullable=False)


class PriceRequest(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"), nullable=False)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    reason = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False)
    decided_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    decision_reason = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, default=utcnow)


class Cart(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("user.id"), unique=True, nullable=False)


class CartItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cart_id = db.Column(db.Integer, db.ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    __table_args__ = (db.UniqueConstraint("cart_id", "listing_id", name="uq_cart_listing"),)
    listing = db.relationship("CropListing")


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    status = db.Column(db.String(30), default="pending", nullable=False, index=True)
    payment_method = db.Column(db.String(20), default="online", nullable=False)
    total = db.Column(db.Float, nullable=False)
    delivery_date = db.Column(db.Date)
    delivery_slot = db.Column(db.String(20))
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    crop_subtotal = db.Column(db.Float)
    cgst = db.Column(db.Float)
    sgst = db.Column(db.Float)
    shipping = db.Column(db.Float)
    convenience_fee = db.Column(db.Float)
    grand_total = db.Column(db.Float)
    invoice_number = db.Column(db.String(40), unique=True, index=True)
    deleted_at = db.Column(db.DateTime)
    items = db.relationship("OrderItem", backref="order", cascade="all, delete-orphan")
    buyer = db.relationship("User", foreign_keys=[buyer_id])


class OrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id", ondelete="CASCADE"), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"), nullable=False)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    unit_price = db.Column(db.Float, nullable=False)
    amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(30), default="pending", nullable=False)
    payout_status = db.Column(db.String(30), default="pending")
    stock_reduced = db.Column(db.Boolean, default=False, nullable=False)
    crop_subtotal = db.Column(db.Float)
    cgst = db.Column(db.Float)
    sgst = db.Column(db.Float)
    shipping = db.Column(db.Float)
    convenience_fee = db.Column(db.Float)
    grand_total = db.Column(db.Float)
    shipment_method = db.Column(db.String(20), default="third_party")
    shipment_status = db.Column(db.String(30), default="pending")
    deleted_at = db.Column(db.DateTime)
    listing = db.relationship("CropListing")
    farmer = db.relationship("User", foreign_keys=[farmer_id])


class PreOrder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"), nullable=False, index=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    quantity = db.Column(db.Float, nullable=False)
    advance_price = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"))
    created_at = db.Column(db.DateTime, default=utcnow)
    listing = db.relationship("CropListing")
    buyer = db.relationship("User")


class Payment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"), nullable=False, index=True)
    status = db.Column(db.String(30), default="created", nullable=False)
    amount_paise = db.Column(db.Integer, nullable=False)
    razorpay_order_id = db.Column(db.String(100), unique=True, index=True)
    razorpay_payment_id = db.Column(db.String(100), unique=True, index=True)
    signature = db.Column(db.String(255))
    failure_reason = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, default=utcnow)


class Transaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"), nullable=False, index=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payment.id"))
    amount = db.Column(db.Float, nullable=False)
    kind = db.Column(db.String(30), default="payment")
    reference = db.Column(db.String(255))
    status = db.Column(db.String(30), default="recorded")
    created_at = db.Column(db.DateTime, default=utcnow)


class Refund(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payment.id"), nullable=False)
    amount_paise = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(30), default="requested")
    razorpay_refund_id = db.Column(db.String(100), unique=True)
    reference = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=utcnow)


class Prediction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    crop_id = db.Column(db.Integer, db.ForeignKey("crop.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    current_price = db.Column(db.Float)
    predicted_price = db.Column(db.Float)
    days = db.Column(db.Integer)
    mae = db.Column(db.Float)
    points = db.Column(db.Integer)
    is_sample = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class Enquiry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"), nullable=False)
    buyer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    subject = db.Column(db.String(200), nullable=False)
    status = db.Column(db.String(20), default="open", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow)
    last_message_at = db.Column(db.DateTime, default=utcnow)
    listing = db.relationship("CropListing")
    buyer = db.relationship("User", foreign_keys=[buyer_id])
    farmer = db.relationship("User", foreign_keys=[farmer_id])
    messages = db.relationship("EnquiryMessage", backref="enquiry", cascade="all, delete-orphan")


class EnquiryMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    enquiry_id = db.Column(db.Integer, db.ForeignKey("enquiry.id", ondelete="CASCADE"), nullable=False)
    sender_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    body = db.Column(db.String(1000), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    read_at = db.Column(db.DateTime)
    sender = db.relationship("User")


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    kind = db.Column(db.String(40), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    read_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)


class FraudFlag(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    category = db.Column(db.String(80), nullable=False)
    detail = db.Column(db.String(500), nullable=False)
    resolved = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    user = db.relationship("User")


class SupportPrice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    crop_id = db.Column(db.Integer, db.ForeignKey("crop.id"), nullable=False)
    price = db.Column(db.Float, nullable=False)
    valid_from = db.Column(db.Date, nullable=False)
    valid_to = db.Column(db.Date)
    source = db.Column(db.String(255))
    crop = db.relationship("Crop")


class Scheme(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=False)
    eligibility = db.Column(db.String(500))
    link = db.Column(db.String(500))


class Subsidy(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    scheme_id = db.Column(db.Integer, db.ForeignKey("scheme.id"), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(30), default="approved")
    reference = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=utcnow)


class Complaint(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"))
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"))
    subject = db.Column(db.String(180), nullable=False)
    details = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(30), default="open")
    resolution = db.Column(db.Text)
    decided_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=utcnow)


class Review(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_item_id = db.Column(db.Integer, db.ForeignKey("order_item.id"), unique=True, nullable=False)
    buyer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    stars = db.Column(db.Integer, nullable=False)
    body = db.Column(db.String(1000))
    visible = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)


class Subscription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    status = db.Column(db.String(20), default="active")
    delivery_day = db.Column(db.String(20))
    next_due = db.Column(db.Date, nullable=False)
    cycle_key = db.Column(db.String(30))
    basket_name = db.Column(db.String(120), default="Weekly basket")
    items = db.relationship("BasketItem", backref="subscription", cascade="all, delete-orphan")


class BasketItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey("subscription.id", ondelete="CASCADE"), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"), nullable=False)
    quantity = db.Column(db.Float, nullable=False)


class BulkRequest(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    buyer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    crop_id = db.Column(db.Integer, db.ForeignKey("crop.id"), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    required_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(30), default="open")
    accepted_quote_id = db.Column(db.Integer)


class BulkQuote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    request_id = db.Column(db.Integer, db.ForeignKey("bulk_request.id"), nullable=False)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    listing_id = db.Column(db.Integer, db.ForeignKey("crop_listing.id"))
    quoted_price = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(30), default="pending")


class Setting(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True, nullable=False, index=True)
    value = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)


class ShippingPartner(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    contact = db.Column(db.String(160))
    service_area = db.Column(db.String(500))
    active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class Shipment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_item_id = db.Column(db.Integer, db.ForeignKey("order_item.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    method = db.Column(db.String(20), nullable=False, default="third_party")
    partner_id = db.Column(db.Integer, db.ForeignKey("shipping_partner.id"))
    tracking_reference = db.Column(db.String(160))
    status = db.Column(db.String(30), default="ready_for_pickup", nullable=False)
    vehicle_details = db.Column(db.String(500))
    self_accepted = db.Column(db.Boolean, default=False, nullable=False)
    accepted_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    accepted_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow)
    order_item = db.relationship("OrderItem", foreign_keys=[order_item_id])
    partner = db.relationship("ShippingPartner")


class Payout(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_item_id = db.Column(db.Integer, db.ForeignKey("order_item.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    farmer_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    crop_amount = db.Column(db.Float, nullable=False)
    shipping_credit = db.Column(db.Float, default=0.0, nullable=False)
    due_at = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(30), default="waiting_for_bank_details", nullable=False, index=True)
    bank_reference = db.Column(db.String(255))
    paid_at = db.Column(db.DateTime)
    failed_reason = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, default=utcnow)
    order_item = db.relationship("OrderItem", foreign_keys=[order_item_id])
    farmer = db.relationship("User", foreign_keys=[farmer_id])


class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    action = db.Column(db.String(200), nullable=False)
    target_type = db.Column(db.String(80))
    target_id = db.Column(db.Integer)
    detail = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    actor = db.relationship("User", foreign_keys=[actor_id])



def create_app(test_config=None):
    app = Flask(__name__)

    database_url = os.getenv("DATABASE_URL")

    if database_url:
        if database_url.startswith("postgres://"):
            database_url = database_url.replace(
                "postgres://", "postgresql+psycopg://", 1
            )
        elif database_url.startswith("postgresql://"):
            database_url = database_url.replace(
                "postgresql://", "postgresql+psycopg://", 1
            )


    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY") or "development-only-change-me",
        SQLALCHEMY_DATABASE_URI=database_url or (
            "sqlite:///" + os.path.join(
                ROOT, "database", "agriconnect.db"
            ).replace("\\", "/")
        ),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=4 * 1024 * 1024,
        WTF_CSRF_ENABLED=True,
        CROP_UPLOAD_DIR=os.getenv("CROP_UPLOAD_DIR") or os.path.join(ROOT, "static", "images"),
    )

    if test_config:
        app.config.update(test_config)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)

    with app.app_context():
        os.makedirs(os.path.join(ROOT, "database"), exist_ok=True)
        os.makedirs(os.path.join(ROOT, "static", "images"), exist_ok=True)
        os.makedirs(app.config["CROP_UPLOAD_DIR"], exist_ok=True)

        if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:"):
            @event.listens_for(db.engine, "connect")
            def sqlite_foreign_keys(connection, _):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        db.create_all()
        uri = app.config["SQLALCHEMY_DATABASE_URI"]

        if uri.startswith("sqlite:"):
            db_path = uri.replace("sqlite:///", "", 1)
            if not os.path.isabs(db_path):
                db_path = os.path.abspath(db_path)

            migration_map = {
                "farmer_profile": {
                    "pincode": "VARCHAR(10)",
                    "self_shipment_preference": "VARCHAR(20)",
                    "bank_holder_name": "VARCHAR(160)",
                    "bank_name": "VARCHAR(160)",
                    "encrypted_account_number": "TEXT",
                    "bank_account_mask": "VARCHAR(4)",
                    "ifsc": "VARCHAR(11)",
                    "upi_id": "VARCHAR(160)",
                },
                "business_profile": {
                    "buyer_type": "VARCHAR(20)",
                    "delivery_address": "VARCHAR(500)",
                    "district": "VARCHAR(100)",
                    "state": "VARCHAR(100)",
                    "pincode": "VARCHAR(10)",
                },
                "order": {
                    "crop_subtotal": "FLOAT",
                    "cgst": "FLOAT",
                    "sgst": "FLOAT",
                    "shipping": "FLOAT",
                    "convenience_fee": "FLOAT",
                    "grand_total": "FLOAT",
                    "invoice_number": "VARCHAR(40)",
                    "deleted_at": "DATETIME",
                },
                "order_item": {
                    "crop_subtotal": "FLOAT",
                    "cgst": "FLOAT",
                    "sgst": "FLOAT",
                    "shipping": "FLOAT",
                    "convenience_fee": "FLOAT",
                    "grand_total": "FLOAT",
                    "shipment_method": "VARCHAR(20)",
                    "shipment_status": "VARCHAR(30)",
                    "deleted_at": "DATETIME",
                },
            }

            missing_migrations = []

            for table_name, new_columns in migration_map.items():
                columns = {
                    column["name"]
                    for column in inspect(db.engine).get_columns(table_name)
                }
                missing_migrations.extend(
                    (table_name, name, sql_type)
                    for name, sql_type in new_columns.items()
                    if name not in columns
                )

            columns = {
                column["name"]
                for column in inspect(db.engine).get_columns("market_price")
            }

            new_columns = {
                "min_price": "FLOAT",
                "max_price": "FLOAT",
                "arrivals_qty": "FLOAT",
                "variety": "VARCHAR(100)",
                "grade": "VARCHAR(40)",
            }

            missing = [name for name in new_columns if name not in columns]

            if (missing or missing_migrations) and os.path.isfile(db_path):
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup = os.path.join(
                    os.path.dirname(db_path), "backup_" + stamp + ".db"
                )
                shutil.copy2(db_path, backup)

                with db.engine.begin() as connection:
                    for name, sql_type in new_columns.items():
                        if name in missing:
                            connection.exec_driver_sql(
                                'ALTER TABLE market_price ADD COLUMN "{0}" {1}'.format(
                                    name, sql_type
                                )
                            )

                    for table_name, name, sql_type in missing_migrations:
                        connection.exec_driver_sql(
                            'ALTER TABLE "{0}" ADD COLUMN "{1}" {2}'.format(
                                table_name, name, sql_type
                            )
                        )

        seed_master_data()

    register_routes(app)
    register_commands(app)
    return app



@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


CROP_REFERENCE_MODELS = (
    CropListing, MarketPrice, PriceRule, ModelRun, Prediction,
    SupportPrice, BulkRequest,
)


def seed_master_data():
    for name, aliases in CROP_ALIASES.items():
        crop = Crop.query.filter(func.lower(Crop.name) == name.lower()).first()
        alias_crops = [
            alias_crop
            for alias in aliases
            for alias_crop in Crop.query.filter(
                func.lower(Crop.name) == alias.lower()
            ).all()
        ]
        if crop is None and alias_crops:
            crop = alias_crops.pop(0)
            crop.name = name
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            if Crop.query.filter_by(slug=slug).first():
                suffix = hashlib.sha256(name.casefold().encode("utf-8")).hexdigest()[:8]
                slug = (slug[:111] + "-" + suffix)[:120]
            crop.slug = slug
        if crop is not None:
            for alias_crop in alias_crops:
                for model in CROP_REFERENCE_MODELS:
                    model.query.filter_by(crop_id=alias_crop.id).update(
                        {model.crop_id: crop.id}, synchronize_session=False
                    )
                db.session.delete(alias_crop)
    for name in REMOVED_CROPS:
        crop = Crop.query.filter(func.lower(Crop.name) == name.lower()).first()
        if crop is not None and not any(
            model.query.filter_by(crop_id=crop.id).first()
            for model in CROP_REFERENCE_MODELS
        ):
            db.session.delete(crop)
    for name in CROPS:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if not Crop.query.filter_by(name=name).first():
            db.session.add(Crop(name=name, slug=slug))
    email = os.getenv("ADMIN_EMAIL", "admin@agriconnect.local")
    if not User.query.filter_by(email=email.lower()).first():
        admin = User(name=os.getenv("ADMIN_NAME", "AgriConnect Admin"), email=email.lower(), role="admin")
        admin.set_password(os.getenv("ADMIN_PASSWORD", "Admin12345"))
        db.session.add(admin)
    defaults = {
        "CGST_PCT": os.getenv("CGST_PCT", "2.5"),
        "SGST_PCT": os.getenv("SGST_PCT", "2.5"),
        "CONVENIENCE_FEE_PCT": os.getenv("CONVENIENCE_FEE_PCT", "0"),
        "PAYOUT_SLA_HOURS": os.getenv("PAYOUT_SLA_HOURS", "24"),
        "PAYOUT_TRIGGER": os.getenv("PAYOUT_TRIGGER", "delivered"),
        "SHIPPING_SLABS": json.dumps([
            {"to": 99.99, "fee": 20}, {"to": 199.99, "fee": 30},
            {"to": 499.99, "fee": 40}, {"to": 699.99, "fee": 50},
            {"to": 999.99, "fee": 60}, {"from": 1000, "pct": 6},
        ]),
    }
    for key, value in defaults.items():
        if not Setting.query.filter_by(key=key).first():
            db.session.add(Setting(key=key, value=value))
    commit_or_rollback()


def crop_image_url(value):
    if value is None:
        return url_for("static", filename="images/crop_default.svg")
    crop = getattr(value, "crop", None)
    if crop is None and isinstance(value, Crop):
        crop = value
    if getattr(value, "image_filename", None):
        svg_filename = os.path.splitext(value.image_filename)[0] + ".svg"
        svg_path = os.path.join(ROOT, "static", "images", svg_filename)
        if os.path.isfile(svg_path):
            return url_for("static", filename="images/" + svg_filename)
        upload_path = os.path.join(current_app.config["CROP_UPLOAD_DIR"], value.image_filename)
        if os.path.isfile(upload_path):
            return url_for("uploaded_crop_image", filename=value.image_filename)
        legacy_path = os.path.join(ROOT, "static", "images", value.image_filename)
        if os.path.isfile(legacy_path):
            return url_for("static", filename="images/" + value.image_filename)
    slug = getattr(crop, "slug", "default")
    for ext in ("jpg", "svg"):
        filename = "crop_" + slug + "." + ext
        if os.path.isfile(os.path.join(ROOT, "static", "images", filename)):
            return url_for("static", filename="images/" + filename)
    return url_for("static", filename="images/crop_default.svg")


def role_required(*roles):
    def decorator(fn):
        @wraps(fn)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return decorator


def csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = uuid.uuid4().hex
    return session["_csrf_token"]


def verify_csrf():
    token = request.headers.get("X-CSRFToken") or request.form.get("csrf_token")
    return bool(token and hmac.compare_digest(token, session.get("_csrf_token", "")))


def market_reference(crop_id, state=None, district=None, market=None):
    days = int(os.getenv("REFERENCE_WINDOW_DAYS", "14"))
    q = MarketPrice.query.filter_by(crop_id=crop_id, is_verified=True).filter(MarketPrice.price_date >= date.today() - timedelta(days=days))
    for col, value in ((MarketPrice.market, market), (MarketPrice.district, district), (MarketPrice.state, state)):
        if value:
            specific = q.filter(func.lower(col) == value.lower())
            if specific.first():
                q = specific
                break
    rows = q.all()
    return sum(x.price for x in rows) / len(rows) if rows else None


def market_price_rows(crop_id, state=None, district=None, market=None):
    state = state.strip() if state and state.strip() else None
    district = district.strip() if district and district.strip() else None
    market = market.strip() if market and market.strip() else None

    location_scopes = []
    if state or district or market:
        location_scopes.append({
            "state": state,
            "district": district,
            "market": market,
        })
    if district or market:
        location_scopes.append({
            "state": state,
            "district": district,
            "market": None,
        })
    if market:
        location_scopes.append({
            "state": None,
            "district": None,
            "market": market,
        })
    if district:
        location_scopes.append({
            "state": None,
            "district": district,
            "market": None,
        })
    if state:
        location_scopes.append({
            "state": state,
            "district": None,
            "market": None,
        })
    location_scopes.append({
        "state": None,
        "district": None,
        "market": None,
    })

    unique_scopes = []
    seen_scopes = set()
    for scope in location_scopes:
        scope_key = tuple(scope.values())
        if scope_key not in seen_scopes:
            seen_scopes.add(scope_key)
            unique_scopes.append(scope)

    def rows_for_scope(scope, only_verified=None):
        query = MarketPrice.query.filter_by(crop_id=crop_id).filter(
            MarketPrice.price_date <= date.today()
        )
        for column, value in (
            (MarketPrice.state, scope["state"]),
            (MarketPrice.district, scope["district"]),
            (MarketPrice.market, scope["market"]),
        ):
            if value:
                query = query.filter(func.lower(column) == value.lower())
        if only_verified is True:
            query = query.filter_by(is_verified=True)
        elif only_verified is False:
            query = query.filter_by(is_verified=False, source="SAMPLE-DEMO")
        return query.order_by(MarketPrice.price_date.asc()).all()

    # Prefer real observations across progressively wider scopes before
    # considering synthetic demo observations.
    for scope in unique_scopes:
        rows = rows_for_scope(scope, only_verified=True)
        if rows:
            return rows, False
    for scope in unique_scopes:
        rows = rows_for_scope(scope, only_verified=False)
        if rows:
            return rows, True
    synthetic_rows = []
    for n in range(90):
        observed_date = date.today() - timedelta(days=89 - n)
        value = 20 + (crop_id * 3) + n * 0.06 + ((n % 14) - 7) * 0.15
        synthetic_rows.append(MarketPrice(
            crop_id=crop_id,
            price=round(value, 2),
            price_date=observed_date,
            is_verified=False,
            source="SAMPLE-DEMO",
        ))
    return synthetic_rows, True


def parse_csv_date(value):
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError("unparseable date")


def import_price_csv(path, unit="per_kg", create_missing=False, filename=None, force_sample=False):
    filename = filename or os.path.basename(path)
    is_sample = force_sample
    source = "SAMPLE-DEMO" if is_sample else "CSV import " + filename + " " + datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    aliases = {
        "crop": ("crop", "commodity"),
        "state": ("state",),
        "district": ("district",),
        "market": ("market",),
        "date": ("date", "arrival_date"),
        "modal_price": ("modal_price", "modal_price_inr", "modal price", "price"),
        "min_price": ("min_price", "min_price_inr", "min price"),
        "max_price": ("max_price", "max_price_inr", "max price"),
        "arrivals_qty": ("arrivals_qty", "arrivals"),
        "variety": ("variety",),
        "grade": ("grade",),
        "is_sample": ("is_sample", "sample"),
    }
    report = {
        "rows_read": 0, "inserted": 0, "duplicates_skipped": 0,
        "rejected": [], "outliers": [], "date_range": None,
        "crops_found": [],
    }
    crops_seen = set()
    date_values = []
    with open(path, "r", encoding="utf-8-sig", newline="") as source_file:
        reader = csv.DictReader(source_file)
        if not reader.fieldnames:
            raise ValueError("CSV file has no headers.")
        normalized_headers = {
            re.sub(r"[\s_-]+", "_", name.strip().lower()).replace("__", "_"): name
            for name in reader.fieldnames
        }
        for row in reader:
            report["rows_read"] += 1
            values = {str(key).strip().lower(): (value or "").strip() for key, value in row.items() if key}
            def get_value(field):
                for alias in aliases[field]:
                    key = re.sub(r"[\s_-]+", "_", alias.lower()).replace("__", "_")
                    if key in normalized_headers:
                        header = normalized_headers[key]
                        return values.get(str(header).strip().lower(), "")
                return ""
            row_is_sample = is_sample or get_value("is_sample").casefold() in {
                "1", "true", "yes", "y", "sample",
            }
            crop_name = get_value("crop")
            date_text = get_value("date")
            modal_text = get_value("modal_price")
            reasons = []
            if not crop_name:
                reasons.append("missing crop")
            if not date_text:
                reasons.append("missing date")
            if not modal_text:
                reasons.append("missing price")
            try:
                price_date = parse_csv_date(date_text) if date_text else None
            except ValueError:
                reasons.append("unparseable date")
                price_date = None
            try:
                modal = float(modal_text)
            except (TypeError, ValueError):
                reasons.append("invalid price")
                modal = 0.0
            if modal <= 0:
                reasons.append("non-positive price")
            min_text, max_text = get_value("min_price"), get_value("max_price")
            try:
                min_price = float(min_text) if min_text else modal
                max_price = float(max_text) if max_text else modal
            except (TypeError, ValueError):
                reasons.append("invalid min/max price")
                min_price = max_price = modal
            if min_price <= 0 or max_price <= 0:
                reasons.append("non-positive price")
            if min_price > max_price:
                reasons.append("min_price greater than max_price")
            if reasons:
                report["rejected"].append({
                    "row": report["rows_read"] + 1,
                    "crop": crop_name or "",
                    "reasons": "; ".join(reasons),
                })
                continue
            crop = Crop.query.filter(func.lower(Crop.name) == crop_name.lower()).first()
            if not crop:
                if not create_missing:
                    report["rejected"].append({
                        "row": report["rows_read"] + 1,
                        "crop": crop_name,
                        "reasons": "crop not found in Crop table",
                    })
                    continue
                slug = re.sub(r"[^a-z0-9]+", "-", crop_name.lower()).strip("-")
                if not slug:
                    report["rejected"].append({"row": report["rows_read"] + 1, "crop": crop_name, "reasons": "invalid crop name"})
                    continue
                crop = Crop.query.filter(func.lower(Crop.name) == crop_name.lower()).first()
                if not crop:
                    crop = Crop(name=crop_name, slug=slug)
                    db.session.add(crop)
                    db.session.flush()
            if unit == "per_quintal":
                modal, min_price, max_price = modal / 100.0, min_price / 100.0, max_price / 100.0
            if modal <= 0 or modal > 1000000:
                report["rejected"].append({"row": report["rows_read"] + 1, "crop": crop_name, "reasons": "price outside realistic range"})
                continue
            median = db.session.query(func.avg(MarketPrice.price)).filter(
                MarketPrice.crop_id == crop.id
            ).scalar()
            if median and (modal > median * 3 or modal < median / 3):
                report["outliers"].append({
                    "row": report["rows_read"] + 1,
                    "crop": crop_name,
                    "price": round(modal, 2),
                })
            state = get_value("state") or None
            district = get_value("district") or None
            market = get_value("market") or None
            arrivals_text = get_value("arrivals_qty")
            try:
                arrivals = float(arrivals_text) if arrivals_text else None
            except (TypeError, ValueError):
                arrivals = None
            existing = MarketPrice.query.filter_by(
                crop_id=crop.id, market=market, price_date=price_date
            ).first()
            if existing:
                report["duplicates_skipped"] += 1
                continue
            db.session.add(MarketPrice(
                crop_id=crop.id, state=state, district=district, market=market,
                price=modal, price_date=price_date, is_verified=not row_is_sample,
                source="SAMPLE-DEMO" if row_is_sample else source,
                min_price=min_price, max_price=max_price,
                arrivals_qty=arrivals, variety=get_value("variety") or None,
                grade=get_value("grade") or None,
            ))
            report["inserted"] += 1
            crops_seen.add(crop.name)
            date_values.append(price_date)
    if date_values:
        report["date_range"] = [min(date_values).isoformat(), max(date_values).isoformat()]
    report["crops_found"] = sorted(crops_seen)
    if not commit_or_rollback():
        db.session.rollback()
        raise RuntimeError("Could not commit imported price rows.")
    return report


def forecast_for_crop(crop_id, days, state=None, district=None, market=None):
    rows, is_sample = market_price_rows(crop_id, state, district, market)
    try:
        from ml_models.predictor import InsufficientData, predict_price
        result = predict_price(
            [(row.price_date, row.price) for row in rows],
            days,
            scope={
                "crop_id": crop_id,
                "state": state,
                "district": district,
                "market": market,
            },
            persist_model=not is_sample,
        )
        result["is_sample"] = is_sample
        return result
    except InsufficientData as exc:
        return {"error": str(exc), "points": len(rows), "is_sample": is_sample}
    except ValueError as exc:
        return {"error": str(exc), "points": len(rows), "is_sample": is_sample}


def train_and_register_models(horizon):
    from ml_models.predictor import predict_price

    trained = 0
    min_points = int(os.getenv("MIN_TRAIN_POINTS", "40"))
    for crop in Crop.query.all():
        rows = market_price_rows(crop.id)[0]
        if len(rows) < max(min_points, 3 * horizon):
            continue
        observations = [(row.price_date, row.price) for row in rows]
        try:
            result = predict_price(
                observations,
                horizon,
                scope={"crop_id": crop.id, "scope": "all-markets"},
                persist_model=True,
            )
        except Exception:
            continue
        distinct_dates = sorted({row.price_date for row in rows})
        scope_name = "All-market crop average"
        from ml_models.predictor import _model_paths
        model_path, _, _, _ = _model_paths(
            {"crop_id": crop.id, "scope": "all-markets"}, None
        )
        db.session.query(ModelRun).filter_by(crop_id=crop.id, horizon=horizon).update({"is_active": False})
        db.session.add(ModelRun(
            crop_id=crop.id,
            scope=scope_name,
            horizon=horizon,
            rows=len(distinct_dates),
            first_date=distinct_dates[0],
            last_date=distinct_dates[-1],
            metrics=json.dumps({
                key: result[key]
                for key in (
                    "mae", "rmse", "mape", "directional_accuracy",
                    "baseline_mae", "baseline_name", "beats_baseline",
                    "validation_samples",
                )
            }),
            is_active=True,
            model_path=os.path.relpath(model_path, ROOT).replace("\\", "/"),
        ))
        trained += 1
    commit_or_rollback()
    return trained


def fair_range(crop_id, reference, market=None, grade=None):
    if reference is None:
        return None
    rule = PriceRule.query.filter_by(crop_id=crop_id, market=market, grade=grade).first()
    lo = rule.min_pct if rule else float(os.getenv("DEFAULT_MIN_PCT", "-10"))
    hi = rule.max_pct if rule else float(os.getenv("DEFAULT_MAX_PCT", "10"))
    return (reference * (1 + lo / 100), reference * (1 + hi / 100))


def valid_image(file):
    if not file or not file.filename:
        return None
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Image must be PNG, JPG, JPEG or WEBP.")
    data = file.stream.read(16)
    file.stream.seek(0)
    valid = (data.startswith(b"\xff\xd8\xff") if ext in ("jpg", "jpeg") else
             data.startswith(b"\x89PNG\r\n\x1a\n") if ext == "png" else
             data.startswith(b"RIFF") and data[8:12] == b"WEBP")
    if not valid:
        raise ValueError("Image file signature is invalid.")
    name = "upload_" + uuid.uuid4().hex + "." + ("jpg" if ext == "jpeg" else ext)
    file.save(os.path.join(current_app.config["CROP_UPLOAD_DIR"], secure_filename(name)))
    return name


def setting_value(key, default):
    row = Setting.query.filter_by(key=key).first()
    return row.value if row else default


def money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def shipping_for_subtotal(subtotal):
    amount = money(subtotal)
    try:
        slabs = json.loads(setting_value("SHIPPING_SLABS", "[]"))
    except Exception:
        slabs = []
    for slab in slabs:
        upper = slab.get("to")
        lower = slab.get("from")
        if upper is not None and amount <= Decimal(str(upper)):
            return money(slab.get("fee", 0))
        if lower is not None and amount >= Decimal(str(lower)):
            if "pct" in slab:
                return money(amount * Decimal(str(slab["pct"])) / Decimal("100"))
    if amount < Decimal("100"):
        return money("20")
    if amount < Decimal("200"):
        return money("30")
    if amount < Decimal("500"):
        return money("40")
    if amount < Decimal("700"):
        return money("50")
    if amount < Decimal("1000"):
        return money("60")
    return money(amount * Decimal("0.06"))


def calculate_checkout_charges(crop_subtotal, shipment_subtotals=None):
    subtotal = money(crop_subtotal)
    cgst_pct = Decimal(str(setting_value("CGST_PCT", os.getenv("CGST_PCT", "2.5"))))
    sgst_pct = Decimal(str(setting_value("SGST_PCT", os.getenv("SGST_PCT", "2.5"))))
    convenience_pct = Decimal(str(setting_value("CONVENIENCE_FEE_PCT", os.getenv("CONVENIENCE_FEE_PCT", "0"))))
    cgst = money(subtotal * cgst_pct / Decimal("100"))
    sgst = money(subtotal * sgst_pct / Decimal("100"))
    if shipment_subtotals:
        shipping = sum((shipping_for_subtotal(x) for x in shipment_subtotals), Decimal("0.00"))
    else:
        shipping = shipping_for_subtotal(subtotal)
    shipping = money(shipping)
    convenience = money(subtotal * convenience_pct / Decimal("100"))
    grand = money(subtotal + cgst + sgst + shipping + convenience)
    return {
        "subtotal": subtotal,
        "cgst": cgst,
        "sgst": sgst,
        "shipping": shipping,
        "convenience": convenience,
        "grand_total": grand,
        "razorpay_amount_paise": int(grand * 100),
    }


def calculate_charges(crop_subtotal, shipment_subtotals=None):
    return calculate_checkout_charges(crop_subtotal, shipment_subtotals)


def audit(action, target_type=None, target_id=None, detail=None, actor_id=None):
    db.session.add(AuditLog(
        actor_id=actor_id if actor_id is not None else (current_user.id if current_user.is_authenticated else None),
        action=action[:200],
        target_type=target_type,
        target_id=target_id,
        detail=detail,
    ))


def encryption_cipher():
    key = os.getenv("FIELD_ENCRYPTION_KEY", "")
    if not key:
        return None
    try:
        return Fernet(key.encode() if isinstance(key, str) else key)
    except Exception:
        return None


def encrypt_account_number(value):
    cipher = encryption_cipher()
    if cipher:
        return cipher.encrypt(value.encode()).decode()
    # A key is required for production. Never store the clear account number.
    return None


def decrypt_account_number(value):
    cipher = encryption_cipher()
    if not cipher or not value:
        return None
    try:
        return cipher.decrypt(value.encode()).decode()
    except InvalidToken:
        return None


def next_invoice_number(_order_id):
    current = utcnow().strftime("%Y%m%d")
    count = db.session.query(func.count(Order.id)).filter(Order.invoice_number.isnot(None)).scalar() or 0
    return "AGRI-" + current + "-" + str(count + 1).zfill(6)


def create_payout_for_item(item, trigger_time=None):
    existing = Payout.query.filter_by(order_item_id=item.id).first()
    if existing:
        return existing
    trigger_time = trigger_time or utcnow()
    sla_hours = int(setting_value("PAYOUT_SLA_HOURS", os.getenv("PAYOUT_SLA_HOURS", "24")))
    shipment = Shipment.query.filter_by(order_item_id=item.id).first()
    shipping_credit = 0.0
    if item.shipment_method == "self" and shipment and shipment.self_accepted:
        shipping_credit = float(money(Decimal(str(item.shipping or 0)) * Decimal("0.90")))
    payout = Payout(
        order_item_id=item.id,
        farmer_id=item.farmer_id,
        crop_amount=float(item.amount),
        shipping_credit=shipping_credit,
        due_at=trigger_time + timedelta(hours=sla_hours),
        status="waiting_for_bank_details",
    )
    profile = item.farmer.farmer_profile
    if profile and profile.encrypted_account_number:
        payout.status = "scheduled"
    db.session.add(payout)
    db.session.flush()
    return payout


def register_routes(app):
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["crop_image_url"] = crop_image_url
    app.jinja_env.globals["market_reference"] = market_reference

    @app.route("/uploads/crops/<path:filename>")
    def uploaded_crop_image(filename):
        return send_from_directory(app.config["CROP_UPLOAD_DIR"], filename)

    @app.before_request
    def enforce_csrf():
        if request.method == "POST" and request.endpoint != "razorpay_webhook" and not verify_csrf():
            abort(400, description="Security token expired. Refresh the page and try again.")

    @app.context_processor
    def common_context():
        unread = 0
        cart_count = 0
        if current_user.is_authenticated:
            unread = EnquiryMessage.query.join(Enquiry).filter(
                EnquiryMessage.sender_id != current_user.id,
                EnquiryMessage.read_at.is_(None),
                or_(Enquiry.buyer_id == current_user.id, Enquiry.farmer_id == current_user.id)
            ).count()
            if current_user.role == "buyer":
                cart_obj = Cart.query.filter_by(buyer_id=current_user.id).first()
                if cart_obj:
                    cart_count = db.session.query(func.count(CartItem.id)).filter_by(cart_id=cart_obj.id).scalar() or 0
        return {"unread_count": unread, "cart_count": cart_count, "today": date.today()}

    @app.route("/")
    def index():
        listings = CropListing.query.filter_by(status="active").order_by(CropListing.created_at.desc()).limit(6).all()
        return render_template("index.html", listings=listings)

    @app.route("/register", methods=["GET", "POST"])
    def register():
        role = request.values.get("role", "farmer")
        return register_handler(role if role in ("farmer", "buyer") else "farmer")

    @app.route("/register/<role>", methods=["GET", "POST"])
    def register_role(role):
        if role not in ("farmer", "buyer"):
            abort(404)
        return register_handler(role)

    def register_handler(role):
        if request.method == "POST":
            name, email, password = request.form.get("name", "").strip(), request.form.get("email", "").strip().lower(), request.form.get("password", "")
            phone = request.form.get("phone", "").strip()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                flash("Enter a valid email.", "danger")
            elif len(password) < 8 or not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
                flash("Password must be at least 8 characters and contain letters and numbers.", "danger")
            elif phone and not re.fullmatch(r"\+?[\d ()-]{7,20}", phone):
                flash("Enter a valid phone number.", "danger")
            elif User.query.filter_by(email=email).first():
                flash("An account with that email already exists.", "danger")
            else:
                user = User(name=name[:120], email=email, role=role, phone=phone or None)
                user.set_password(password)
                db.session.add(user)
                if role == "farmer":
                    document = request.files.get("document")
                    document_ref = None
                    if document and document.filename:
                        ext = document.filename.rsplit(".", 1)[-1].lower()
                        if ext not in ("pdf", "png", "jpg", "jpeg"):
                            db.session.rollback()
                            flash("Farmer document must be PDF, JPG or PNG.", "danger")
                            return redirect(url_for("register_role", role="farmer"))
                        document_ref = "document_" + uuid.uuid4().hex + "." + ("jpg" if ext == "jpeg" else ext)
                        document.save(os.path.join(ROOT, "static", "images", document_ref))
                    profile = FarmerProfile(village=request.form.get("village", "")[:100],
                        district=request.form.get("district", "")[:100], state=request.form.get("state", "")[:100],
                        pincode=request.form.get("pincode", "")[:10],
                        survey_number=request.form.get("survey_number", "")[:100],
                        land_size=float(request.form.get("land_size") or 0) or None,
                        id_last4=re.sub(r"\D", "", request.form.get("id_last4", request.form.get("id_number", "")))[-4:] or None,
                        document_ref=document_ref,
                        self_shipment_preference="self" if request.form.get("self_shipment") == "yes" else "third_party",
                        verification_status="pending")
                    user.farmer_profile = profile
                elif role == "buyer":
                    buyer_type = request.form.get("buyer_type", "retailer")
                    if buyer_type not in ("retailer", "wholesaler"):
                        buyer_type = "retailer"
                    user.business_profile = BusinessProfile(
                        buyer_type=buyer_type,
                        business_name=request.form.get("business_name", "")[:160] or None,
                        gst_number=request.form.get("gst_number", "")[:30] or None,
                        delivery_address=request.form.get("delivery_address", "")[:500],
                        district=request.form.get("district", "")[:100],
                        state=request.form.get("state", "")[:100],
                        pincode=request.form.get("pincode", "")[:10],
                        verification_status="verified")
                if commit_or_rollback():
                    flash("Registration successful. Farmer accounts require verification before listing.", "success")
                    return redirect(url_for("login_role", role=role))
                flash("Could not save your registration. Please try again.", "danger")
            return redirect(url_for("register_role", role=role))
        return render_template("register.html", role=role)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        role = request.values.get("role", "legacy")
        return login_handler(role if role in ("admin", "farmer", "buyer", "legacy") else "legacy")

    @app.route("/login/<role>", methods=["GET", "POST"])
    def login_role(role):
        if role not in ("admin", "farmer", "buyer"):
            abort(404)
        return login_handler(role)

    def login_handler(role):
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            attempts = session.get("login_attempts", 0)
            if attempts >= 10:
                flash("Too many login attempts. Please wait and try again.", "danger")
            else:
                user = User.query.filter_by(email=email).first()
                if user and role in ("admin", "farmer", "buyer") and user.role != role:
                    role_name = {"admin": "admin", "farmer": "farmer", "buyer": "buyer"}[role]
                    session["login_attempts"] = attempts + 1
                    flash("This is the " + role_name + " login.", "danger")
                    return redirect(url_for("login_role", role=role))
                if user and user.active and user.check_password(request.form.get("password", "")):
                    login_user(user)
                    session["login_attempts"] = 0
                    flash("Welcome back.", "success")
                    nxt = request.args.get("next", "")
                    if nxt and urlparse(nxt).scheme == "" and not nxt.startswith("//") and "\\" not in nxt:
                        return redirect(nxt)
                    return redirect(url_for("dashboard"))
                session["login_attempts"] = attempts + 1
                flash("Email or password is incorrect, or the account is inactive.", "danger")
            return redirect(url_for("login_role", role=role))
        return render_template("login.html", role=role)

    @app.route("/logout")
    @login_required
    def logout():
        logout_user()
        flash("You have been signed out.", "info")
        return redirect(url_for("index"))

    @app.route("/dashboard")
    @login_required
    def dashboard():
        if current_user.role == "farmer":
            return redirect(url_for("farmer_dashboard"))
        if current_user.role == "admin":
            return redirect(url_for("admin_dashboard"))
        return redirect(url_for("buyer_dashboard"))

    @app.route("/farmer")
    @role_required("farmer")
    def farmer_dashboard():
        listings = CropListing.query.filter_by(farmer_id=current_user.id).filter(CropListing.status != "removed").all()
        orders = OrderItem.query.filter_by(farmer_id=current_user.id).order_by(OrderItem.id.desc()).all()
        enquiries = Enquiry.query.filter_by(farmer_id=current_user.id, status="open").order_by(Enquiry.last_message_at.desc()).all()
        preorders = PreOrder.query.join(CropListing).filter(CropListing.farmer_id == current_user.id).order_by(PreOrder.created_at.desc()).all()
        profile = current_user.farmer_profile
        support = SupportPrice.query.filter(SupportPrice.valid_from <= date.today()).filter(or_(SupportPrice.valid_to.is_(None), SupportPrice.valid_to >= date.today())).all()
        payouts = Payout.query.filter_by(farmer_id=current_user.id).all()
        paid = sum((p.crop_amount + p.shipping_credit for p in payouts if p.status == "paid"), 0.0)
        pending = sum((p.crop_amount + p.shipping_credit for p in payouts if p.status != "paid"), 0.0)
        shipping_received = sum((p.shipping_credit for p in payouts if p.status == "paid"), 0.0)
        shipping_pending = sum((p.shipping_credit for p in payouts if p.status != "paid"), 0.0)
        selling = sum((i.amount for i in orders if i.order.status in ("paid", "delivered", "out_for_delivery", "shipped", "packed", "accepted")), 0.0)
        return render_template("farmer_dashboard.html", listings=listings, orders=orders, enquiries=enquiries, profile=profile, support_prices=support, schemes=Scheme.query.order_by(Scheme.name).all(), preorders=preorders,
                               payouts=payouts, paid=paid, pending=pending, shipping_received=shipping_received, shipping_pending=shipping_pending, selling=selling)

    @app.route("/buyer")
    @role_required("buyer")
    def buyer_dashboard():
        orders = Order.query.filter_by(buyer_id=current_user.id).order_by(Order.created_at.desc()).all()
        enquiries = Enquiry.query.filter_by(buyer_id=current_user.id).order_by(Enquiry.last_message_at.desc()).all()
        preorders = PreOrder.query.filter_by(buyer_id=current_user.id).order_by(PreOrder.created_at.desc()).all()
        return render_template("buyer_dashboard.html", orders=orders, enquiries=enquiries, preorders=preorders)

    @app.route("/admin")
    @role_required("admin")
    def admin_dashboard():
        stats = {"farmers": User.query.filter_by(role="farmer").count(),
                 "buyers": User.query.filter_by(role="buyer").count(),
                 "listings": CropListing.query.filter_by(status="active").count(),
                 "orders": Order.query.count(), "transactions": Transaction.query.count(),
                 "sales": db.session.query(func.coalesce(func.sum(Transaction.amount), 0)).filter(Transaction.kind.in_(("payment", "cod"))).scalar()}
        pending = FarmerProfile.query.filter_by(verification_status="pending").all()
        requests = PriceRequest.query.filter_by(status="pending").all()
        needs_refund = Order.query.filter_by(status="needs_refund").all()
        businesses = BusinessProfile.query.filter_by(verification_status="pending").all()
        collected_orders = (
            Order.query.join(Payment, Payment.order_id == Order.id)
            .filter(Payment.status.in_(("paid", "cod_collected")))
            .filter(Order.deleted_at.is_(None))
            .all()
        )
        paid_orders = collected_orders
        subtotal = sum((o.crop_subtotal if o.crop_subtotal is not None else o.total for o in paid_orders), 0.0)
        cgst = sum((o.cgst or 0 for o in paid_orders), 0.0)
        sgst = sum((o.sgst or 0 for o in paid_orders), 0.0)
        shipping = sum((o.shipping or 0 for o in paid_orders), 0.0)
        convenience = sum((o.convenience_fee or 0 for o in paid_orders), 0.0)
        gross_grand = sum((o.grand_total if o.grand_total is not None else o.total for o in paid_orders), 0.0)
        processed_refunds = db.session.query(func.coalesce(func.sum(Refund.amount_paise), 0)).filter(Refund.status == "processed").scalar() or 0
        grand = round(max(gross_grand - (processed_refunds / 100.0), 0.0), 2)
        today_start = datetime.combine(date.today(), datetime.min.time())
        tomorrow_start = today_start + timedelta(days=1)
        today_transactions = Transaction.query.filter(
            Transaction.created_at >= today_start,
            Transaction.created_at < tomorrow_start,
        ).order_by(Transaction.created_at.desc()).all()
        payouts = Payout.query.order_by(Payout.due_at.asc()).all()
        audit_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(100).all()
        return render_template("admin_dashboard.html", stats=stats, pending=pending, requests=requests, needs_refund=needs_refund, crops=Crop.query.order_by(Crop.name).all(), fraud_flags=FraudFlag.query.filter_by(resolved=False).all(), chart_crop=Crop.query.order_by(Crop.name).first(), businesses=businesses, users=User.query.filter(User.role != "admin").order_by(User.created_at.desc()).all(), payments=Payment.query.order_by(Payment.created_at.desc()).limit(30).all(), order_items=OrderItem.query.order_by(OrderItem.id.desc()).limit(50).all(),
                               transaction_totals={"subtotal":subtotal,"cgst":cgst,"sgst":sgst,"shipping":shipping,"convenience":convenience,"grand":grand},
                               today_transactions=today_transactions, payouts=payouts, audit_logs=audit_logs, shipping_partners=ShippingPartner.query.filter_by(active=True).all())

    @app.route("/marketplace")
    def marketplace():
        query = CropListing.query.filter(CropListing.status.in_(("active", "preorder")))
        crop_name = request.args.get("crop", "")
        if crop_name:
            query = query.join(Crop).filter(func.lower(Crop.name) == crop_name.lower())
        location = request.args.get("location", "").strip()
        if location:
            query = query.filter(CropListing.location.ilike("%" + location + "%"))
        if request.args.get("organic") == "1":
            query = query.filter_by(organic=True)
        if request.args.get("min_price"):
            query = query.filter(CropListing.price_per_kg >= float(request.args["min_price"]))
        if request.args.get("max_price"):
            query = query.filter(CropListing.price_per_kg <= float(request.args["max_price"]))
        if request.args.get("fresh_days"):
            cutoff = date.today() - timedelta(days=int(request.args["fresh_days"]))
            query = query.filter(CropListing.harvest_date >= cutoff)
        return render_template("marketplace.html", listings=query.order_by(CropListing.created_at.desc()).all(), crops=Crop.query.order_by(Crop.name).all())

    @app.route("/crop/<int:listing_id>")
    def crop_details(listing_id):
        listing = db.get_or_404(CropListing, listing_id)
        if listing.status not in ("active", "preorder", "pending_price") and not (current_user.is_authenticated and (current_user.id == listing.farmer_id or current_user.role == "admin")):
            abort(404)
        reference = market_reference(listing.crop_id, listing.state, listing.district, listing.market)
        return render_template("crop_details.html", listing=listing, reference=reference, price_range=fair_range(listing.crop_id, reference, listing.market, listing.grade))

    @app.route("/preorder/start/<int:listing_id>", methods=["POST"])
    @role_required("buyer")
    def preorder_start(listing_id):
        listing = db.get_or_404(CropListing, listing_id)
        if listing.status != "preorder":
            flash("This listing is not accepting pre-orders.", "danger")
            return redirect(url_for("crop_details", listing_id=listing.id))
        try:
            quantity = float(request.form.get("quantity", 0))
            pending_total = db.session.query(func.coalesce(func.sum(PreOrder.quantity), 0)).filter(
                PreOrder.listing_id == listing.id, PreOrder.status.in_(("pending", "accepted"))).scalar()
            if quantity <= 0 or quantity + pending_total > listing.quantity_kg:
                raise ValueError("Requested quantity exceeds the announced harvest quantity.")
            pre = PreOrder(listing_id=listing.id, buyer_id=current_user.id, quantity=quantity, advance_price=listing.price_per_kg)
            db.session.add(pre)
            db.session.flush()
            db.session.add(Notification(user_id=listing.farmer_id, kind="preorder", message="A buyer requested a pre-order for " + listing.crop.name))
            if commit_or_rollback():
                flash("Pre-order request sent. It does not reserve live stock; the farmer must respond.", "success")
            else:
                flash("Could not save pre-order request.", "danger")
        except (ValueError, TypeError) as exc:
            db.session.rollback()
            flash(str(exc), "danger")
        return redirect(url_for("crop_details", listing_id=listing.id))

    @app.route("/preorder/<int:preorder_id>/decision", methods=["POST"])
    @role_required("farmer")
    def preorder_decision(preorder_id):
        preorder = db.get_or_404(PreOrder, preorder_id)
        if preorder.listing.farmer_id != current_user.id:
            abort(403)
        decision = request.form.get("decision")
        if decision not in ("accepted", "declined") or preorder.status != "pending":
            flash("Invalid pre-order decision.", "danger")
        else:
            preorder.status = decision
            db.session.add(Notification(user_id=preorder.buyer_id, kind="preorder", message="Your pre-order was " + decision))
            if commit_or_rollback():
                flash("Pre-order " + decision + ". No live stock was changed.", "success")
            else:
                flash("Could not save pre-order decision.", "danger")
        return redirect(url_for("farmer_dashboard"))

    @app.route("/crop/<int:listing_id>/confirm-harvest", methods=["POST"])
    @role_required("farmer")
    def confirm_harvest(listing_id):
        listing = db.get_or_404(CropListing, listing_id)
        if listing.farmer_id != current_user.id or listing.status != "preorder":
            abort(403)
        listing.status = "active"
        count = 0
        for pre in PreOrder.query.filter_by(listing_id=listing.id, status="accepted", order_id=None).all():
            order = Order(buyer_id=pre.buyer_id, status="pending", payment_method="cod", total=pre.quantity * pre.advance_price)
            db.session.add(order)
            db.session.flush()
            db.session.add(OrderItem(order_id=order.id, listing_id=listing.id, farmer_id=current_user.id,
                quantity=pre.quantity, unit_price=pre.advance_price, amount=order.total))
            db.session.add(Payment(order_id=order.id, status="cod_pending", amount_paise=int(round(order.total * 100))))
            pre.order_id = order.id
            pre.status = "converted"
            db.session.add(Notification(user_id=pre.buyer_id, kind="preorder", message="Harvest confirmed; your COD order is ready to track."))
            count += 1
        if commit_or_rollback():
            flash("Harvest confirmed. " + str(count) + " accepted pre-order(s) converted to standard COD orders; stock changes only on order acceptance.", "success")
        else:
            flash("Could not confirm harvest.", "danger")
        return redirect(url_for("farmer_dashboard"))

    @app.route("/crop/add", methods=["GET", "POST"])
    @role_required("farmer")
    def add_crop():
        if request.method == "POST":
            profile = current_user.farmer_profile
            if not profile or profile.verification_status != "verified":
                flash("Your farmer verification must be approved before publishing a listing.", "danger")
                return redirect(url_for("add_crop"))
            try:
                crop = db.get_or_404(Crop, int(request.form.get("crop_id", "0")))
                qty = float(request.form.get("quantity", "0"))
                price = float(request.form.get("price", "0"))
                harvest = date.fromisoformat(request.form.get("harvest_date", ""))
                location = request.form.get("location", "").strip()
                grade = request.form.get("grade", "A")[:40]
                if qty <= 0 or qty > 1000000 or price <= 0 or price > 10000000 or not location:
                    raise ValueError("Enter a valid positive price, quantity and location.")
                reference = market_reference(crop.id, profile.state, profile.district, request.form.get("market"))
                bounds = fair_range(crop.id, reference, request.form.get("market"), grade)
                reason = request.form.get("exceptional_reason", "").strip()
                outside = bounds and not (bounds[0] <= price <= bounds[1])
                if outside and not reason:
                    raise ValueError("Price is outside the fair range. Add a reason to request exceptional pricing.")
                image = valid_image(request.files.get("image"))
                duplicate = CropListing.query.filter_by(farmer_id=current_user.id, crop_id=crop.id, status="active").filter(CropListing.harvest_date == harvest).first()
                if duplicate:
                    raise ValueError("A similar active listing already exists.")
                listing = CropListing(crop_id=crop.id, farmer_id=current_user.id, quantity_kg=qty,
                    price_per_kg=price, location=location, state=profile.state, district=profile.district,
                    market=request.form.get("market", "")[:100] or None, harvest_date=harvest, grade=grade,
                    organic=request.form.get("organic") == "yes", image_filename=image,
                    status="pending_price" if outside else ("preorder" if harvest > date.today() else "active"), exceptional_reason=reason or None)
                db.session.add(listing)
                db.session.flush()
                if outside:
                    db.session.add(PriceRequest(listing_id=listing.id, farmer_id=current_user.id, reason=reason))
                if commit_or_rollback():
                    flash("Listing submitted for price review." if outside else "Crop listing saved.", "success")
                    return redirect(url_for("farmer_dashboard"))
            except (ValueError, TypeError) as exc:
                db.session.rollback()
                flash(str(exc), "danger")
            return redirect(url_for("add_crop"))
        crops = Crop.query.order_by(Crop.name).all()
        reference = market_reference(crops[0].id) if crops else None
        support = SupportPrice.query.filter(SupportPrice.valid_from <= date.today()).filter(or_(SupportPrice.valid_to.is_(None), SupportPrice.valid_to >= date.today())).all()
        schemes = Scheme.query.order_by(Scheme.name).all()
        return render_template("add_crop.html", crops=crops, reference=reference, price_range=fair_range(crops[0].id, reference) if crops else None, support_prices=support, schemes=schemes, listing=None)

    @app.route("/crop/<int:listing_id>/edit", methods=["GET", "POST"])
    @role_required("farmer")
    def edit_listing(listing_id):
        listing = db.get_or_404(CropListing, listing_id)
        if listing.farmer_id != current_user.id or listing.status == "removed":
            abort(403)
        profile = current_user.farmer_profile
        if request.method == "POST":
            if not profile or profile.verification_status != "verified":
                flash("Farmer verification is required to edit a published listing.", "danger")
                return redirect(url_for("farmer_dashboard"))
            try:
                crop = db.get_or_404(Crop, int(request.form.get("crop_id", "0")))
                qty, price = float(request.form.get("quantity", "0")), float(request.form.get("price", "0"))
                harvest = date.fromisoformat(request.form.get("harvest_date", ""))
                location = request.form.get("location", "").strip()
                if qty <= 0 or qty > 1000000 or price <= 0 or price > 10000000 or not location:
                    raise ValueError("Enter a valid positive price, quantity and location.")
                reference = market_reference(crop.id, profile.state, profile.district, request.form.get("market"))
                bounds = fair_range(crop.id, reference, request.form.get("market"), request.form.get("grade", "A"))
                reason = request.form.get("exceptional_reason", "").strip()
                outside = bounds and not (bounds[0] <= price <= bounds[1])
                if outside and not reason:
                    raise ValueError("Price is outside the fair range. Add a reason to request exceptional pricing.")
                new_image = valid_image(request.files.get("image"))
                old_image = listing.image_filename
                listing.crop_id, listing.quantity_kg, listing.price_per_kg = crop.id, qty, price
                listing.location, listing.harvest_date = location, harvest
                listing.market = request.form.get("market", "")[:100] or None
                listing.grade = request.form.get("grade", "A")[:40]
                listing.organic = request.form.get("organic") == "yes"
                listing.exceptional_reason = reason or None
                listing.status = "pending_price" if outside else ("preorder" if harvest > date.today() else "active")
                if new_image:
                    listing.image_filename = new_image
                if outside:
                    db.session.add(PriceRequest(listing_id=listing.id, farmer_id=current_user.id, reason=reason))
                if commit_or_rollback():
                    if new_image and old_image and old_image.startswith("upload_"):
                        try:
                            os.remove(os.path.join(app.config["CROP_UPLOAD_DIR"], old_image))
                        except FileNotFoundError:
                            legacy_path = os.path.join(ROOT, "static", "images", old_image)
                            try:
                                os.remove(legacy_path)
                            except FileNotFoundError:
                                current_app.logger.warning("Replaced listing image was already missing: %s", old_image)
                    flash("Listing updated; out-of-range price is pending review." if outside else "Listing updated.", "success")
                    return redirect(url_for("farmer_dashboard"))
            except (ValueError, TypeError) as exc:
                db.session.rollback()
                flash(str(exc), "danger")
            return redirect(url_for("edit_listing", listing_id=listing.id))
        crops = Crop.query.order_by(Crop.name).all()
        reference = market_reference(listing.crop_id, listing.state, listing.district, listing.market)
        support = SupportPrice.query.filter(SupportPrice.valid_from <= date.today()).filter(or_(SupportPrice.valid_to.is_(None), SupportPrice.valid_to >= date.today())).all()
        return render_template("add_crop.html", crops=crops, reference=reference, price_range=fair_range(listing.crop_id, reference, listing.market, listing.grade), support_prices=support, schemes=Scheme.query.all(), listing=listing)

    @app.route("/crop/<int:listing_id>/remove", methods=["POST"])
    @role_required("farmer")
    def remove_listing(listing_id):
        listing = db.get_or_404(CropListing, listing_id)
        if listing.farmer_id != current_user.id:
            abort(403)
        listing.status = "removed"
        old_image = listing.image_filename
        if commit_or_rollback():
            if old_image and old_image.startswith("upload_"):
                try:
                    os.remove(os.path.join(app.config["CROP_UPLOAD_DIR"], old_image))
                except FileNotFoundError:
                    legacy_path = os.path.join(ROOT, "static", "images", old_image)
                    try:
                        os.remove(legacy_path)
                    except FileNotFoundError:
                        current_app.logger.warning("Removed listing image was already missing: %s", old_image)
            flash("Listing removed; order history remains intact.", "success")
        else:
            flash("Could not remove listing.", "danger")
        return redirect(url_for("farmer_dashboard"))

    @app.route("/pricing/suggest")
    def pricing_suggest():
        crop = Crop.query.filter_by(name=request.args.get("crop", "")).first()
        ref = market_reference(crop.id, request.args.get("state"), request.args.get("district"), request.args.get("market")) if crop else None
        bounds = fair_range(crop.id, ref, request.args.get("market"), request.args.get("grade")) if crop else None
        msp = SupportPrice.query.filter_by(crop_id=crop.id).filter(SupportPrice.valid_from <= date.today()).filter(or_(SupportPrice.valid_to.is_(None), SupportPrice.valid_to >= date.today())).order_by(SupportPrice.valid_from.desc()).first() if crop else None
        return jsonify({"reference": ref, "minimum": bounds[0] if bounds else None, "maximum": bounds[1] if bounds else None,
                        "msp": msp.price if msp else None,
                        "message": "Estimate only; no verified market data available." if ref is None else "Verified market reference; guidance only."})

    @app.route("/api/forecast/<int:crop_id>/<int:days>")
    def forecast_api(crop_id, days):
        location = {
            key: request.args.get(key, "").strip()[:100] or None
            for key in ("state", "district", "market")
        }
        if days == 0:
            if not db.session.get(Crop, crop_id):
                abort(404)
            return jsonify({
                "forecasts": {
                    str(period): forecast_for_crop(
                        crop_id, period, state=location["state"],
                        district=location["district"], market=location["market"]
                    )
                    for period in (7, 15, 30)
                }
            })
        if days not in (7, 15, 30):
            return jsonify({"error": "Choose 7, 15 or 30 days."}), 400
        if not db.session.get(Crop, crop_id):
            abort(404)
        return jsonify(forecast_for_crop(
            crop_id, days, state=location["state"],
            district=location["district"], market=location["market"]
        ))

    @app.route("/enquiry/start/<int:listing_id>", methods=["POST"])
    @role_required("buyer")
    def enquiry_start(listing_id):
        listing = db.get_or_404(CropListing, listing_id)
        if listing.farmer_id == current_user.id:
            abort(403)
        body = request.form.get("message", "").strip()
        recent = EnquiryMessage.query.filter_by(sender_id=current_user.id).filter(EnquiryMessage.created_at >= utcnow() - timedelta(minutes=1)).count()
        if not body or len(body) > 1000 or recent >= 10:
            flash("Message must contain 1 to 1000 characters; the per-minute message limit is 10.", "danger")
            return redirect(url_for("crop_details", listing_id=listing_id))
        enquiry = Enquiry.query.filter_by(listing_id=listing.id, buyer_id=current_user.id, status="open").first()
        if not enquiry:
            enquiry = Enquiry(listing_id=listing.id, buyer_id=current_user.id, farmer_id=listing.farmer_id,
                              subject=request.form.get("subject", "Crop enquiry")[:200])
            db.session.add(enquiry)
            db.session.flush()
        db.session.add(EnquiryMessage(enquiry_id=enquiry.id, sender_id=current_user.id, body=body))
        enquiry.last_message_at = utcnow()
        db.session.add(Notification(user_id=listing.farmer_id, kind="enquiry", message="New enquiry about " + listing.crop.name))
        if commit_or_rollback():
            flash("Message sent to the farmer.", "success")
            return redirect(url_for("enquiry_thread", enquiry_id=enquiry.id))
        flash("Could not send your message.", "danger")
        return redirect(url_for("crop_details", listing_id=listing_id))

    def can_view_enquiry(enquiry):
        return current_user.role == "admin" or current_user.id in (enquiry.buyer_id, enquiry.farmer_id)

    @app.route("/enquiry/<int:enquiry_id>", methods=["GET"])
    @login_required
    def enquiry_thread(enquiry_id):
        enquiry = db.get_or_404(Enquiry, enquiry_id)
        if not can_view_enquiry(enquiry):
            abort(403)
        EnquiryMessage.query.filter_by(enquiry_id=enquiry.id).filter(EnquiryMessage.sender_id != current_user.id, EnquiryMessage.read_at.is_(None)).update({"read_at": utcnow()})
        if not commit_or_rollback():
            flash("Conversation opened, but read status could not be saved.", "warning")
        return render_template("farmer_dashboard.html" if current_user.role == "farmer" else "buyer_dashboard.html",
                               listings=[], orders=[], enquiries=[enquiry], profile=getattr(current_user, "farmer_profile", None), support_prices=[],
                               active_enquiry=enquiry)

    @app.route("/enquiry/<int:enquiry_id>/reply", methods=["POST"])
    @login_required
    def enquiry_reply(enquiry_id):
        enquiry = db.get_or_404(Enquiry, enquiry_id)
        if not can_view_enquiry(enquiry):
            abort(403)
        body = request.form.get("message", "").strip()
        recent = EnquiryMessage.query.filter_by(sender_id=current_user.id).filter(EnquiryMessage.created_at >= utcnow() - timedelta(minutes=1)).count()
        if not body or len(body) > 1000 or recent >= 10 or enquiry.status != "open":
            flash("Message is invalid, rate limit reached, or enquiry is closed.", "danger")
            return redirect(url_for("enquiry_thread", enquiry_id=enquiry.id))
        db.session.add(EnquiryMessage(enquiry_id=enquiry.id, sender_id=current_user.id, body=body))
        enquiry.last_message_at = utcnow()
        recipient = enquiry.farmer_id if current_user.id == enquiry.buyer_id else enquiry.buyer_id
        db.session.add(Notification(user_id=recipient, kind="enquiry", message="New enquiry message"))
        if commit_or_rollback():
            flash("Reply sent.", "success")
        else:
            flash("Could not send reply.", "danger")
        return redirect(url_for("enquiry_thread", enquiry_id=enquiry.id))

    @app.route("/cart")
    @role_required("buyer")
    def cart():
        obj = Cart.query.filter_by(buyer_id=current_user.id).first()
        items = CartItem.query.filter_by(cart_id=obj.id).all() if obj else []
        subtotal = sum((x.quantity * x.listing.price_per_kg for x in items), 0.0)
        farmer_subtotals = {}
        for x in items:
            farmer_id = x.listing.farmer_id
            farmer_subtotals[farmer_id] = farmer_subtotals.get(farmer_id, 0.0) + x.quantity * x.listing.price_per_kg
        charges = calculate_checkout_charges(subtotal, list(farmer_subtotals.values()))
        return render_template(
            "cart.html", items=items, subtotal=float(charges["subtotal"]), gst=float(charges["cgst"] + charges["sgst"]),
            shipping=float(charges["shipping"]), total=float(charges["grand_total"]),
            cgst=float(charges["cgst"]), sgst=float(charges["sgst"]),
            convenience=float(charges["convenience"]),
        )

    @app.route("/cart/add/<int:listing_id>", methods=["POST"])
    @role_required("buyer")
    def cart_add(listing_id):
        listing = db.get_or_404(CropListing, listing_id)
        qty = float(request.form.get("quantity", 0))
        if listing.status != "active" or qty <= 0 or qty > listing.quantity_kg:
            flash("Requested quantity is not available.", "danger")
            return redirect(url_for("crop_details", listing_id=listing_id))
        cart_obj = Cart.query.filter_by(buyer_id=current_user.id).first()
        if not cart_obj:
            cart_obj = Cart(buyer_id=current_user.id)
            db.session.add(cart_obj)
            db.session.flush()
        item = CartItem.query.filter_by(cart_id=cart_obj.id, listing_id=listing.id).first()
        if item:
            if item.quantity + qty > listing.quantity_kg:
                flash("Cart quantity exceeds available stock.", "danger")
                return redirect(url_for("cart"))
            item.quantity += qty
        else:
            db.session.add(CartItem(cart_id=cart_obj.id, listing_id=listing.id, quantity=qty))
        if commit_or_rollback():
            flash("Added to cart.", "success")
        else:
            flash("Could not update cart.", "danger")
        return redirect(url_for("cart"))

    @app.route("/cart/remove/<int:item_id>", methods=["POST"])
    @role_required("buyer")
    def cart_remove(item_id):
        item = db.get_or_404(CartItem, item_id)
        cart_obj = db.session.get(Cart, item.cart_id)
        if not cart_obj or cart_obj.buyer_id != current_user.id:
            abort(404)
        db.session.delete(item)
        if commit_or_rollback():
            flash("Item removed from cart", "success")
        else:
            flash("Could not remove item from cart.", "danger")
        return redirect(url_for("cart"))

    @app.route("/cart/update/<int:item_id>", methods=["POST"])
    @role_required("buyer")
    def cart_update(item_id):
        item = db.get_or_404(CartItem, item_id)
        cart_obj = db.session.get(Cart, item.cart_id)
        if not cart_obj or cart_obj.buyer_id != current_user.id:
            abort(404)
        try:
            quantity = float(request.form.get("quantity", ""))
        except (TypeError, ValueError):
            flash("Enter a valid quantity.", "danger")
            return redirect(url_for("cart"))
        if quantity == 0:
            db.session.delete(item)
            if commit_or_rollback():
                flash("Item removed from cart", "success")
            else:
                flash("Could not update cart.", "danger")
            return redirect(url_for("cart"))
        listing = item.listing
        if listing.status != "active":
            flash("This listing is no longer active.", "danger")
        elif quantity < 1:
            flash("Quantity must be at least 1 kg.", "danger")
        elif quantity > listing.quantity_kg:
            flash("Quantity exceeds available stock.", "danger")
        else:
            item.quantity = quantity
            if not commit_or_rollback():
                flash("Could not update cart.", "danger")
            else:
                flash("Cart quantity updated.", "success")
        return redirect(url_for("cart"))

    @app.route("/cart/clear", methods=["POST"])
    @role_required("buyer")
    def cart_clear():
        cart_obj = Cart.query.filter_by(buyer_id=current_user.id).first()
        if cart_obj:
            CartItem.query.filter_by(cart_id=cart_obj.id).delete()
            if not commit_or_rollback():
                flash("Could not clear cart.", "danger")
                return redirect(url_for("cart"))
        flash("Cart cleared.", "success")
        return redirect(url_for("cart"))

    @app.route("/checkout", methods=["GET", "POST"])
    @role_required("buyer")
    def checkout():
        cart_obj = Cart.query.filter_by(buyer_id=current_user.id).first()
        items = CartItem.query.filter_by(cart_id=cart_obj.id).all() if cart_obj else []
        stale = [
            item for item in items
            if item.listing.status != "active" or item.quantity > item.listing.quantity_kg
        ]
        if stale:
            flash("Fix or remove stale cart items before checkout.", "danger")
            return redirect(url_for("cart"))
        if request.method == "POST":
            if not items:
                flash("Your cart is empty.", "danger")
                return redirect(url_for("cart"))
            method = request.form.get("payment_method", "online")
            if method not in ("online", "cod"):
                method = "online"
            subtotal = sum((x.quantity * x.listing.price_per_kg for x in items), 0.0)
            farmer_subtotals = {}
            farmer_items = {}
            for x in items:
                farmer_id = x.listing.farmer_id
                farmer_subtotals[farmer_id] = farmer_subtotals.get(farmer_id, 0.0) + x.quantity * x.listing.price_per_kg
                farmer_items.setdefault(farmer_id, []).append(x)
            shipping_allocations = {}
            for farmer_id, farmer_cart_items in farmer_items.items():
                farmer_shipping = shipping_for_subtotal(farmer_subtotals[farmer_id])
                farmer_total = Decimal(str(farmer_subtotals[farmer_id]))
                allocated_shipping = Decimal("0.00")
                cumulative_subtotal = Decimal("0.00")
                for index, cart_item in enumerate(farmer_cart_items):
                    if index == len(farmer_cart_items) - 1:
                        line_shipping = farmer_shipping - allocated_shipping
                    else:
                        line_subtotal = Decimal(str(cart_item.quantity)) * Decimal(str(cart_item.listing.price_per_kg))
                        cumulative_subtotal += line_subtotal
                        cumulative_shipping = money(farmer_shipping * cumulative_subtotal / farmer_total)
                        line_shipping = cumulative_shipping - allocated_shipping
                        allocated_shipping = cumulative_shipping
                    shipping_allocations[cart_item.id] = line_shipping
            charges = calculate_checkout_charges(subtotal, list(farmer_subtotals.values()))
            total = float(charges["grand_total"])
            if method == "online" and charges["razorpay_amount_paise"] < 100:
                flash("Online payments require at least ₹1.00. Add more items or choose COD.", "danger")
                return redirect(url_for("checkout"))
            order = Order(buyer_id=current_user.id, payment_method=method, total=total,
                          delivery_date=date.fromisoformat(request.form["delivery_date"]) if request.form.get("delivery_date") else None,
                          delivery_slot=request.form.get("delivery_slot"),
                          crop_subtotal=float(charges["subtotal"]), cgst=float(charges["cgst"]),
                          sgst=float(charges["sgst"]), shipping=float(charges["shipping"]),
                          convenience_fee=float(charges["convenience"]), grand_total=total,
                          invoice_number=next_invoice_number(0))
            db.session.add(order)
            db.session.flush()
            for item in items:
                line_subtotal = item.quantity * item.listing.price_per_kg
                line_cgst = float(money(Decimal(str(line_subtotal)) * Decimal(str(setting_value("CGST_PCT", "2.5"))) / Decimal("100")))
                line_sgst = float(money(Decimal(str(line_subtotal)) * Decimal(str(setting_value("SGST_PCT", "2.5"))) / Decimal("100")))
                line_shipping = float(shipping_allocations[item.id])
                db.session.add(OrderItem(order_id=order.id, listing_id=item.listing_id, farmer_id=item.listing.farmer_id,
                    quantity=item.quantity, unit_price=item.listing.price_per_kg, amount=line_subtotal,
                    crop_subtotal=line_subtotal, cgst=line_cgst, sgst=line_sgst,
                    shipping=line_shipping, convenience_fee=0.0, grand_total=line_subtotal + line_cgst + line_sgst + line_shipping,
                    shipment_method="third_party"))
            if method == "cod":
                db.session.add(Payment(order_id=order.id, status="cod_pending", amount_paise=charges["razorpay_amount_paise"]))
                CartItem.query.filter_by(cart_id=cart_obj.id).delete()
            elif not current_app.config.get("PAYMENT_MOCK"):
                if not os.getenv("RAZORPAY_KEY_ID") or not os.getenv("RAZORPAY_KEY_SECRET"):
                    db.session.rollback()
                    flash("Payment gateway not configured. Configure Razorpay test keys or choose COD.", "danger")
                    return redirect(url_for("checkout"))
                order_id = create_gateway_order(float(charges["grand_total"]), order.id)
                if not order_id:
                    db.session.rollback()
                    flash("Could not create Razorpay order. Your cart is unchanged.", "danger")
                    return redirect(url_for("checkout"))
                db.session.add(Payment(order_id=order.id, status="created", amount_paise=charges["razorpay_amount_paise"], razorpay_order_id=order_id))
            else:
                db.session.add(Payment(order_id=order.id, status="created", amount_paise=charges["razorpay_amount_paise"], razorpay_order_id="test_order_" + str(order.id)))
            if commit_or_rollback():
                flash("Order created. COD will reserve stock after farmer acceptance." if method == "cod" else "Order created. Complete payment to confirm it.", "success")
                return redirect(url_for("payment", order_id=order.id) if method == "online" else url_for("orders"))
            flash("Could not create order.", "danger")
            return redirect(url_for("checkout"))
        total = sum(x.quantity * x.listing.price_per_kg for x in items)
        farmer_subtotals = {}
        for x in items:
            farmer_subtotals[x.listing.farmer_id] = farmer_subtotals.get(x.listing.farmer_id, 0.0) + x.quantity * x.listing.price_per_kg
        charges = calculate_checkout_charges(total, list(farmer_subtotals.values()))
        return render_template("checkout.html", items=items, total=float(charges["grand_total"]),
                               subtotal=float(charges["subtotal"]), cgst=float(charges["cgst"]),
                               sgst=float(charges["sgst"]), shipping=float(charges["shipping"]),
                               convenience=float(charges["convenience"]))

    def create_gateway_order(total, order_id):
        try:
            import razorpay
            client = razorpay.Client(auth=(os.getenv("RAZORPAY_KEY_ID"), os.getenv("RAZORPAY_KEY_SECRET")))
            result = client.order.create({"amount": int(round(total * 100)), "currency": "INR",
                                          "receipt": ("agri-" + str(order_id))[:40]})
            return result.get("id")
        except Exception:
            current_app.logger.exception("Razorpay order creation failed")
            return None

    @app.route("/payment/<int:order_id>")
    @role_required("buyer")
    def payment(order_id):
        order = db.get_or_404(Order, order_id)
        if order.buyer_id != current_user.id:
            abort(403)
        payment_obj = Payment.query.filter_by(order_id=order.id).first()
        if not payment_obj:
            abort(404)
        qr_data_uri = None
        if current_app.config.get("PAYMENT_MOCK"):
            qr_data_uri = create_mock_payment_qr(order, payment_obj)
        return render_template("payment.html", order=order, payment=payment_obj,
                               key_id=os.getenv("RAZORPAY_KEY_ID", "") if not current_app.config.get("PAYMENT_MOCK") else "rzp_test_mock",
                               qr_data_uri=qr_data_uri)

    def create_mock_payment_qr(order, payment):
        try:
            import qrcode
        except ImportError:
            current_app.logger.warning("QR preview unavailable: install the qrcode package")
            return None
        upi_uri = (
            "upi://pay?pa=success@razorpay&pn=AgriConnect"
            "&am={0:.2f}&tr={1}&tn={2}".format(order.total, payment.razorpay_order_id or "test_order", "Order " + str(order.id))
        )
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4)
        qr.add_data(upi_uri)
        qr.make(fit=True)
        image = qr.make_image(fill_color="#000000", back_color="#FFFFFF")
        output = io.BytesIO()
        image.save(output, format="PNG")
        return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")

    def gateway_verify(payment, rp_payment_id, signature):
        try:
            import razorpay
            if current_app.config.get("PAYMENT_MOCK"):
                client = razorpay.Client(auth=("rzp_test_mock", "test_secret"))
            else:
                client = razorpay.Client(auth=(os.getenv("RAZORPAY_KEY_ID"), os.getenv("RAZORPAY_KEY_SECRET")))
            client.utility.verify_payment_signature({"razorpay_order_id": payment.razorpay_order_id,
                "razorpay_payment_id": rp_payment_id, "razorpay_signature": signature})
            # Self-test mocks only the provider's network fetch; the SDK's real local HMAC verifier still runs.
            fetched = ({"order_id": payment.razorpay_order_id, "amount": payment.amount_paise, "status": "captured"}
                       if current_app.config.get("PAYMENT_MOCK") else client.payment.fetch(rp_payment_id))
            if fetched.get("order_id") != payment.razorpay_order_id or fetched.get("amount") != payment.amount_paise:
                return False
            if fetched.get("status") == "authorized":
                client.payment.capture(rp_payment_id, payment.amount_paise)
                fetched = client.payment.fetch(rp_payment_id)
            return fetched.get("status") == "captured"
        except Exception as exc:
            try:
                import razorpay
                if isinstance(exc, razorpay.errors.SignatureVerificationError):
                    return False
            except ImportError:
                pass
            current_app.logger.exception("Razorpay payment verification failed")
            return False

    def finalize_payment(payment, rp_payment_id, signature):
        if payment.status == "paid":
            return True, "Payment was already confirmed."
        order = db.session.get(Order, payment.order_id)
        for item in order.items:
            if not item.stock_reduced and item.listing.quantity_kg < item.quantity:
                order.status = "needs_refund"
                payment.status = "needs_refund"
                if not commit_or_rollback():
                    return False, "Stock is unavailable and refund review could not be saved; contact support."
                return False, "Stock is no longer available. Admin refund review required."
        for item in order.items:
            if not item.stock_reduced:
                item.listing.quantity_kg -= item.quantity
                item.stock_reduced = True
        payment.status = "paid"
        payment.razorpay_payment_id = rp_payment_id
        if signature:
            payment.signature = signature
        order.status = "paid"
        if not Transaction.query.filter_by(order_id=order.id, kind="payment").first():
            db.session.add(Transaction(order_id=order.id, payment_id=payment.id, amount=order.total, kind="payment", reference=rp_payment_id))
        cart_obj = Cart.query.filter_by(buyer_id=order.buyer_id).first()
        if cart_obj:
            listing_ids = [item.listing_id for item in order.items]
            if listing_ids:
                CartItem.query.filter(CartItem.cart_id == cart_obj.id, CartItem.listing_id.in_(listing_ids)).delete(synchronize_session=False)
        return commit_or_rollback(), "Payment confirmed."

    @app.route("/payment/verify", methods=["POST"])
    @role_required("buyer")
    def payment_verify():
        data = request.get_json(silent=True) or request.form
        order_id = int(data.get("order_id", 0))
        order = db.get_or_404(Order, order_id)
        if order.buyer_id != current_user.id:
            abort(403)
        payment_obj = Payment.query.filter_by(order_id=order.id).first()
        rp_order, rp_payment, signature = data.get("razorpay_order_id"), data.get("razorpay_payment_id"), data.get("razorpay_signature")
        if not payment_obj or rp_order != payment_obj.razorpay_order_id or not rp_payment or not signature:
            return jsonify(ok=False, message="Payment details do not match this order."), 400
        if not gateway_verify(payment_obj, rp_payment, signature):
            payment_obj.failure_reason = "Signature or provider payment verification failed"
            payment_obj.status = "failed"
            commit_or_rollback()
            return jsonify(ok=False, message="Payment verification failed; no stock was changed."), 400
        ok, message = finalize_payment(payment_obj, rp_payment, signature)
        return jsonify(ok=ok, message=message), (200 if ok else 409)

    @app.route("/payment/failed", methods=["POST"])
    @role_required("buyer")
    def payment_failed():
        data = request.get_json(silent=True) or {}
        payment_obj = Payment.query.filter_by(razorpay_order_id=data.get("razorpay_order_id")).first()
        if payment_obj:
            payment_obj.status = "failed"
            payment_obj.failure_reason = str(data.get("reason", "Payment failed"))[:500]
            commit_or_rollback()
        flash("Payment failed. Your order is saved; retry from its payment page.", "warning")
        return jsonify(ok=True)

    @app.route("/webhook/razorpay", methods=["POST"])
    def razorpay_webhook():
        secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
        signature = request.headers.get("X-Razorpay-Signature", "")
        body = request.get_data()
        if not secret or not hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), signature):
            return jsonify(error="Invalid webhook signature"), 400
        payload = request.get_json(silent=True) or {}
        event_name = payload.get("event")
        entity = payload.get("payload", {}).get("payment", {}).get("entity", {})
        if event_name == "refund.processed":
            refund_entity = payload.get("payload", {}).get("refund", {}).get("entity", {})
            refund = Refund.query.filter_by(razorpay_refund_id=refund_entity.get("id")).first() if refund_entity else None
            if refund:
                refund.status = "processed"
                commit_or_rollback()
            return jsonify(ok=True), 200
        payment_obj = Payment.query.filter_by(razorpay_order_id=entity.get("order_id")).first() if entity else None
        if payment_obj and event_name == "payment.captured":
            if entity.get("status") == "captured" and entity.get("amount") == payment_obj.amount_paise and entity.get("id"):
                finalize_payment(payment_obj, entity.get("id"), None)
            else:
                current_app.logger.warning("Ignored mismatched Razorpay capture webhook for order %s", payment_obj.order_id)
        elif event_name == "order.paid":
            # The order event alone has no payment ID to validate; payment.captured performs finalization.
            order_entity = payload.get("payload", {}).get("order", {}).get("entity", {})
            if order_entity.get("id"):
                Payment.query.filter_by(razorpay_order_id=order_entity["id"]).first()
        elif payment_obj and event_name == "payment.failed":
            payment_obj.status = "failed"
            payment_obj.failure_reason = entity.get("error_description", "Webhook reports payment failed")
            commit_or_rollback()
        return jsonify(ok=True), 200

    @app.route("/orders")
    @login_required
    def orders():
        if current_user.role == "admin":
            records = Order.query.filter(
                Order.deleted_at.is_(None)
            ).order_by(Order.created_at.desc()).all()
        elif current_user.role == "buyer":
            records = Order.query.filter_by(
                buyer_id=current_user.id
            ).filter(Order.deleted_at.is_(None)).order_by(Order.created_at.desc()).all()
        else:
            records = Order.query.join(OrderItem).filter(
                OrderItem.farmer_id == current_user.id,
                Order.deleted_at.is_(None),
            ).order_by(Order.created_at.desc()).distinct().all()
        item_ids = [item.id for order in records for item in order.items]
        shipments = {
            shipment.order_item_id: shipment
            for shipment in Shipment.query.filter(Shipment.order_item_id.in_(item_ids)).all()
        } if item_ids else {}
        return render_template(
            "orders.html",
            orders=records,
            shipments=shipments,
            shipping_partners=ShippingPartner.query.filter_by(active=True).order_by(ShippingPartner.name).all()
            if current_user.role == "admin" else [],
        )

    @app.route("/order/<int:order_id>/status", methods=["POST"])
    @role_required("farmer")
    def order_status(order_id):
        order_item = db.get_or_404(OrderItem, int(request.form.get("item_id", 0)))
        if order_item.order_id != order_id or order_item.farmer_id != current_user.id:
            abort(403)
        status = request.form.get("status")
        shipment_method = request.form.get("shipment_method")
        if shipment_method not in ("self", "third_party"):
            shipment_method = "self" if request.form.get("self_shipment") == "yes" else "third_party"
        allowed = {"accepted", "rejected", "packed", "shipped", "out_for_delivery", "delivered"}
        payment_record = Payment.query.filter_by(order_id=order_id).first()
        if status not in allowed:
            flash("Invalid order status.", "danger")
        elif order_item.order.payment_method == "online" and (
            payment_record is None or payment_record.status != "paid"
        ):
            flash("Online orders can be processed only after verified payment.", "danger")
        elif status not in {
            "pending": {"accepted", "rejected"},
            "paid": {"accepted", "rejected"},
            "accepted": {"accepted", "packed", "rejected"},
            "packed": {"packed", "shipped"},
            "shipped": {"shipped", "out_for_delivery"},
            "out_for_delivery": {"out_for_delivery", "delivered"},
            "delivered": {"delivered"},
            "rejected": {"rejected"},
        }.get(order_item.status, set()):
            flash("That order-status transition is not allowed.", "danger")
        elif status == "accepted" and shipment_method == "self" and not request.form.get("vehicle_details", "").strip():
            flash("Enter vehicle or delivery details when choosing self-shipment.", "danger")
        elif order_item.shipment_method == "third_party" and status in {"shipped", "out_for_delivery", "delivered"}:
            flash("Third-party shipment progress is managed by the admin.", "danger")
        elif order_item.order.payment_method == "cod" and status == "accepted" and not order_item.stock_reduced:
            if order_item.listing.quantity_kg < order_item.quantity:
                flash("Insufficient stock to accept COD order.", "danger")
                return redirect(url_for("farmer_dashboard"))
            method = shipment_method
            order_item.listing.quantity_kg -= order_item.quantity
            order_item.stock_reduced = True
            order_item.status = status
            order_item.order.status = status
            order_item.order.payment_method = "cod"
            order_item.shipment_method = method
            if payment_record:
                payment_record.status = "cod_pending"
            shipment = Shipment.query.filter_by(order_item_id=order_item.id).first()
            if not shipment:
                shipment = Shipment(order_item_id=order_item.id)
                db.session.add(shipment)
            shipment.method = method
            shipment.status = "ready_for_pickup"
            shipment.vehicle_details = request.form.get("vehicle_details", "").strip()[:500] if method == "self" else None
            shipment.self_accepted = method == "self"
            shipment.accepted_by = current_user.id if method == "self" else None
            shipment.accepted_at = utcnow() if method == "self" else None
            audit("accepted order with " + method + " shipment", "order_item", order_item.id)
            flash("COD order accepted and stock reserved.", "success")
        elif status == "accepted":
            method = shipment_method
            order_item.status = status
            order_item.order.status = status
            order_item.shipment_method = method
            shipment = Shipment.query.filter_by(order_item_id=order_item.id).first()
            if not shipment:
                shipment = Shipment(order_item_id=order_item.id)
                db.session.add(shipment)
            shipment.method = method
            shipment.status = "ready_for_pickup"
            shipment.vehicle_details = request.form.get("vehicle_details", "").strip()[:500] if method == "self" else None
            shipment.self_accepted = method == "self"
            shipment.accepted_by = current_user.id if method == "self" else None
            shipment.accepted_at = utcnow() if method == "self" else None
            audit("accepted order with " + method + " shipment", "order_item", order_item.id)
            flash("Order accepted. " + ("You will manage self-shipment progress." if method == "self" else "Admin will manage third-party shipment progress."), "success")
        elif status == "rejected":
            if order_item.stock_reduced:
                order_item.listing.quantity_kg += order_item.quantity
                order_item.stock_reduced = False
            order_item.status = status
            order_item.order.status = "rejected"
            flash("Order item rejected; stock restored if it had been reserved.", "success")
        else:
            order_item.status = status
            if all(other.status == "delivered" or other.id == order_item.id and status == "delivered" for other in order_item.order.items):
                order_item.order.status = "delivered"
            else:
                order_item.order.status = status
            shipment = Shipment.query.filter_by(order_item_id=order_item.id).first()
            if order_item.shipment_method == "self" and shipment:
                shipment.status = {
                    "packed": "ready_for_pickup",
                    "shipped": "in_transit",
                    "out_for_delivery": "out_for_delivery",
                    "delivered": "delivered",
                }.get(status, shipment.status)
                order_item.shipment_status = shipment.status
            if status == "delivered":
                create_payout_for_item(order_item)
                db.session.add(Notification(user_id=order_item.farmer_id, kind="payout",
                                            message="Delivery recorded. A 24-hour payout schedule has been started."))
            flash("Order status updated.", "success")
        commit_or_rollback()
        return redirect(url_for("farmer_dashboard"))

    @app.route("/order/<int:order_id>/cod-collected", methods=["POST"])
    @role_required("farmer")
    def cod_collected(order_id):
        item = OrderItem.query.filter_by(order_id=order_id, farmer_id=current_user.id).first_or_404()
        if item.order.payment_method != "cod" or item.status != "delivered":
            flash("Cash can only be confirmed for a delivered COD order.", "danger")
        elif not Transaction.query.filter_by(order_id=order_id, kind="cod").first():
            db.session.add(Transaction(order_id=order_id, amount=item.amount, kind="cod", reference="Farmer confirmed cash collection"))
            payment_obj = Payment.query.filter_by(order_id=order_id).first()
            if payment_obj:
                payment_obj.status = "cod_collected"
            flash("Cash collection recorded; this is a record, not a bank transfer.", "success")
        if not commit_or_rollback():
            flash("Could not save cash collection.", "danger")
        return redirect(url_for("farmer_dashboard"))

    @app.route("/order/<int:order_id>/invoice")
    @login_required
    def invoice(order_id):
        order = db.get_or_404(Order, order_id)
        if current_user.role != "admin" and order.buyer_id != current_user.id and not any(i.farmer_id == current_user.id for i in order.items):
            abort(403)
        payment_obj = Payment.query.filter_by(order_id=order.id).first()
        subtotal = order.crop_subtotal if order.crop_subtotal is not None else order.total
        cgst = order.cgst if order.cgst is not None else 0
        sgst = order.sgst if order.sgst is not None else 0
        shipping = order.shipping if order.shipping is not None else 0
        convenience = order.convenience_fee if order.convenience_fee is not None else 0
        grand = order.grand_total if order.grand_total is not None else order.total
        rupees = int(round(grand))
        words = str(rupees) + " rupees only"
        template = """{% extends 'base.html' %}{% block title %}Invoice{% endblock %}{% block content %}<main class='container py-4 invoice'><h1>Tax Invoice / Invoice</h1><div class='invoice-meta'><p><b>Invoice number:</b> {{ order.invoice_number or ('AGRI-' ~ order.id) }}</p><p><b>Invoice date:</b> {{ order.created_at.strftime('%Y-%m-%d') }}</p><p><b>Order ID:</b> #{{ order.id }}</p><p><b>Payment method:</b> {{ order.payment_method }}</p><p><b>Transaction ID:</b> {{ payment.razorpay_payment_id if payment and payment.razorpay_payment_id else '-' }}</p><p><b>Payment status:</b> {{ payment.status if payment else order.status }}</p></div><section><h2 class='h5'>Buyer</h2><p>{{ order.buyer.name }} · {{ order.buyer.phone or '-' }} · {{ order.buyer.email }}</p><p>{{ order.buyer.business_profile.delivery_address if order.buyer.business_profile else '-' }}</p><p>Buyer type: {{ order.buyer.business_profile.buyer_type if order.buyer.business_profile else 'retailer' }} · GSTIN: {{ order.buyer.business_profile.gst_number if order.buyer.business_profile and order.buyer.business_profile.gst_number else '-' }}</p></section><table class='table table-bordered invoice-table'><thead><tr><th>Crop</th><th>Grade</th><th>Quantity</th><th>Unit price</th><th>Line amount</th></tr></thead><tbody>{% for item in order.items %}{% if current_user.role != 'farmer' or item.farmer_id == current_user.id %}<tr><td>{{ item.listing.crop.name }}</td><td>{{ item.listing.grade }}</td><td>{{ '%.2f'|format(item.quantity) }} kg</td><td>₹{{ '%.2f'|format(item.unit_price) }}</td><td>₹{{ '%.2f'|format(item.amount) }}</td></tr>{% endif %}{% endfor %}</tbody></table><section class='invoice-sellers'>{% for item in order.items|unique(attribute='farmer_id') %}<p><b>Seller:</b> {{ item.farmer.name }} · {{ item.farmer.farmer_profile.village if item.farmer.farmer_profile else '' }}, {{ item.farmer.farmer_profile.district if item.farmer.farmer_profile else '' }} · {% if item.farmer.farmer_profile and item.farmer.farmer_profile.phone_public %}{{ item.farmer.phone or '-' }}{% else %}Phone private{% endif %}</p>{% endfor %}</section><section class='invoice-totals'><p>Subtotal: ₹{{ '%.2f'|format(subtotal) }}</p><p>CGST 2.5%: ₹{{ '%.2f'|format(cgst) }}</p><p>SGST 2.5%: ₹{{ '%.2f'|format(sgst) }}</p><p>Shipping: ₹{{ '%.2f'|format(shipping) }}</p><p>Convenience fee: ₹{{ '%.2f'|format(convenience) }}</p><h2>Grand total: ₹{{ '%.2f'|format(grand) }}</h2><p><b>Amount in words:</b> {{ amount_words }}</p></section><button class='btn btn-primary print-invoice' onclick='window.print()'>Print Invoice</button></main>{% endblock %}"""
        return render_template_string(template, order=order, payment=payment_obj, subtotal=subtotal,
                                      cgst=cgst, sgst=sgst, shipping=shipping,
                                      convenience=convenience, grand=grand, amount_words=words)

    @app.route("/admin/verify/<int:user_id>", methods=["POST"])
    @role_required("admin")
    def verify_farmer(user_id):
        profile = FarmerProfile.query.filter_by(user_id=user_id).first_or_404()
        decision = request.form.get("decision")
        if decision not in ("verified", "rejected"):
            flash("Invalid verification decision.", "danger")
        elif decision == "rejected" and not request.form.get("reason", "").strip():
            flash("A rejection reason is required.", "danger")
        else:
            profile.verification_status = decision
            profile.verification_reason = request.form.get("reason", "")[:500]
            profile.decided_by = current_user.id
            profile.decided_at = utcnow()
            audit("farmer verification " + decision, "farmer_profile", profile.id, profile.verification_reason)
            flash("Farmer verification " + decision + ".", "success")
            if not commit_or_rollback():
                flash("Could not record verification.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/settings", methods=["POST"])
    @role_required("admin")
    def admin_settings():
        for key in ("CGST_PCT", "SGST_PCT", "CONVENIENCE_FEE_PCT", "PAYOUT_SLA_HOURS", "PAYOUT_TRIGGER"):
            value = request.form.get(key)
            if value is not None:
                row = Setting.query.filter_by(key=key).first()
                if not row:
                    row = Setting(key=key)
                    db.session.add(row)
                row.value = str(value).strip()
        audit("updated finance settings")
        commit_or_rollback()
        flash("Admin settings saved.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/shipping-partner", methods=["POST"])
    @role_required("admin")
    def shipping_partner_add():
        name = request.form.get("name", "").strip()
        if not name:
            flash("Shipping partner name is required.", "danger")
        else:
            db.session.add(ShippingPartner(name=name[:160],
                                           contact=request.form.get("contact", "")[:160],
                                           service_area=request.form.get("service_area", "")[:500]))
            audit("added shipping partner", "shipping_partner", None, name)
            commit_or_rollback()
            flash("Shipping partner saved.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/shipment/<int:item_id>", methods=["POST"])
    @role_required("admin")
    def shipment_manage(item_id):
        item = db.get_or_404(OrderItem, item_id)
        if item.shipment_method == "self":
            abort(403, description="Farmer-managed self-shipment is view-only for admins.")
        if item.status in ("pending", "paid"):
            abort(409, description="Shipment management is available after the farmer accepts the order.")
        if item.status == "rejected":
            abort(409, description="Rejected orders cannot be shipped.")
        status = request.form.get("status", "ready_for_pickup")
        allowed_statuses = {
            "ready_for_pickup", "picked_up", "in_transit",
            "out_for_delivery", "delivered", "failed",
        }
        if status not in allowed_statuses:
            abort(400, description="Invalid shipment status.")
        shipment = Shipment.query.filter_by(order_item_id=item.id).first()
        if not shipment:
            shipment = Shipment(order_item_id=item.id)
            db.session.add(shipment)
        shipment.method = "third_party" if item.shipment_method != "self" else "self"
        partner_id = request.form.get("partner_id")
        if partner_id:
            try:
                partner_id = int(partner_id)
            except ValueError:
                abort(400, description="Select a valid shipping partner.")
            partner = ShippingPartner.query.filter_by(id=partner_id, active=True).first()
            if not partner:
                abort(400, description="Select an active shipping partner.")
            shipment.partner_id = partner.id
        else:
            shipment.partner_id = None
        shipment.tracking_reference = request.form.get("tracking_reference", "")[:160] or None
        shipment.status = status
        shipment.self_accepted = request.form.get("self_accepted") == "yes" and item.shipment_method == "self"
        shipment.accepted_by = current_user.id if shipment.self_accepted else None
        shipment.accepted_at = utcnow() if shipment.self_accepted else None
        item.shipment_status = shipment.status
        if status == "delivered":
            item.status = "delivered"
            if all(other.status == "delivered" or other.id == item.id for other in item.order.items):
                item.order.status = "delivered"
            payout = create_payout_for_item(item)
            if payout.status == "waiting_for_bank_details":
                db.session.add(Notification(
                    user_id=item.farmer_id,
                    kind="payout",
                    message="Your order was delivered. Add bank details to schedule your payout.",
                ))
        audit("updated shipment " + shipment.status, "order_item", item.id, shipment.tracking_reference)
        commit_or_rollback()
        flash("Shipment details saved.", "success")
        return redirect(url_for("orders"))

    @app.route("/admin/business/<int:user_id>/verify", methods=["POST"])
    @role_required("admin")
    def verify_business(user_id):
        profile = BusinessProfile.query.filter_by(user_id=user_id).first_or_404()
        decision = request.form.get("decision")
        if decision not in ("verified", "rejected"):
            flash("Invalid business verification decision.", "danger")
        else:
            profile.verification_status, profile.decided_by, profile.decided_at = decision, current_user.id, utcnow()
            if commit_or_rollback():
                flash("Business account " + decision + ".", "success")
            else:
                flash("Could not save business decision.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/user/<int:user_id>/active", methods=["POST"])
    @role_required("admin")
    def user_activation(user_id):
        user = db.get_or_404(User, user_id)
        if user.role == "admin":
            flash("Admin accounts cannot be disabled from this screen.", "danger")
        else:
            user.active = request.form.get("active") == "yes"
            audit("account " + ("activated" if user.active else "deactivated"), "user", user.id)
            if commit_or_rollback():
                flash("Account " + ("activated." if user.active else "deactivated; order history retained."), "success")
            else:
                flash("Could not update account.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/price-request/<int:request_id>", methods=["POST"])
    @role_required("admin")
    def decide_price_request(request_id):
        pr = db.get_or_404(PriceRequest, request_id)
        decision = request.form.get("decision")
        if decision not in ("approved", "rejected"):
            flash("Invalid request decision.", "danger")
        else:
            pr.status = decision
            pr.decided_by = current_user.id
            pr.decision_reason = request.form.get("reason", "")[:500]
            listing = db.session.get(CropListing, pr.listing_id)
            listing.status = ("preorder" if listing.harvest_date > date.today() else "active") if decision == "approved" else "rejected"
            if commit_or_rollback():
                flash("Exceptional price request " + decision + ".", "success")
            else:
                flash("Could not save decision.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/prices", methods=["GET", "POST"])
    @role_required("admin")
    def price_management():
        if request.method == "POST":
            try:
                crop = db.get_or_404(Crop, int(request.form.get("crop_id", 0)))
                db.session.add(MarketPrice(crop_id=crop.id, state=request.form.get("state") or None,
                    district=request.form.get("district") or None, market=request.form.get("market") or None,
                    price=float(request.form["price"]), price_date=date.fromisoformat(request.form["price_date"]),
                    is_verified=True, source=request.form.get("source", "Admin verified")))
                if commit_or_rollback():
                    flash("Verified market price added.", "success")
                else:
                    flash("Could not save market price.", "danger")
            except (ValueError, KeyError):
                db.session.rollback()
                flash("Enter a valid price and date.", "danger")
            return redirect(url_for("price_management"))
        prices = MarketPrice.query.order_by(MarketPrice.price_date.desc()).limit(100).all()
        coverage = []
        for crop in Crop.query.order_by(Crop.name).all():
            rows = MarketPrice.query.filter_by(crop_id=crop.id).all()
            if rows:
                dates = [row.price_date for row in rows]
                coverage.append({
                    "crop": crop,
                    "first": min(dates),
                    "last": max(dates),
                    "days": len(set(dates)),
                })
        return render_template(
            "price_management.html",
            crops=Crop.query.all(),
            prices=prices,
            coverage=coverage,
            import_report=session.pop("import_report", None),
        )

    @app.route("/admin/crops", methods=["POST"])
    @role_required("admin")
    def crop_management_add():
        name = request.form.get("name", "").strip()
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if not name or len(name) > 100 or not slug:
            flash("Enter a crop name between 1 and 100 characters.", "danger")
        elif Crop.query.filter(func.lower(Crop.name) == name.lower()).first():
            flash("A crop with that name already exists.", "danger")
        else:
            if Crop.query.filter_by(slug=slug).first():
                suffix = hashlib.sha256(name.casefold().encode("utf-8")).hexdigest()[:8]
                slug = (slug[:111] + "-" + suffix)[:120]
            db.session.add(Crop(name=name, slug=slug))
            if commit_or_rollback():
                flash("Crop added to the market catalog.", "success")
            else:
                flash("Could not add crop.", "danger")
        return redirect(url_for("price_management"))

    @app.route("/admin/prices/import", methods=["POST"])
    @role_required("admin")
    def price_import():
        upload = request.files.get("csv_file")
        if not upload or not upload.filename.lower().endswith(".csv"):
            flash("Select a CSV file with crop, state, district, market, date and price columns.", "danger")
            return redirect(url_for("price_management"))
        try:
            filename = secure_filename(upload.filename)
            import_dir = os.path.join(ROOT, "database", "uploads")
            os.makedirs(import_dir, exist_ok=True)
            path = os.path.join(import_dir, uuid.uuid4().hex + "_" + filename)
            upload.save(path)
            report = import_price_csv(
                path,
                unit=request.form.get("unit", "per_kg"),
                create_missing=request.form.get("create_missing") == "yes",
                filename=filename,
            )
            session["import_report"] = report
            os.remove(path)
            flash(
                "CSV import complete: {inserted} inserted, {duplicates} duplicates skipped, {rejected} rejected, {outliers} outliers flagged.".format(
                    inserted=report["inserted"],
                    duplicates=report["duplicates_skipped"],
                    rejected=len(report["rejected"]),
                    outliers=len(report["outliers"]),
                ),
                "success",
            )
            try:
                for horizon in (7, 15, 30):
                    train_and_register_models(horizon)
            except Exception:
                current_app.logger.exception("Automatic model retraining failed")
        except (ValueError, KeyError, UnicodeDecodeError, csv.Error, OSError, RuntimeError) as exc:
            db.session.rollback()
            flash("CSV import failed: " + str(exc), "danger")
        return redirect(url_for("price_management"))

    @app.route("/admin/price-rule", methods=["POST"])
    @role_required("admin")
    def price_rule_add():
        try:
            crop_id = int(request.form["crop_id"])
            min_pct, max_pct = float(request.form["min_pct"]), float(request.form["max_pct"])
            if min_pct > max_pct or min_pct < -100 or max_pct > 1000:
                raise ValueError("Rule bounds are invalid.")
            db.session.add(PriceRule(crop_id=crop_id, market=request.form.get("market") or None,
                grade=request.form.get("grade") or None, min_pct=min_pct, max_pct=max_pct))
            if commit_or_rollback():
                flash("Fair-price guide rule saved; farmer prices are not forced.", "success")
            else:
                flash("Could not save pricing rule.", "danger")
        except (ValueError, KeyError):
            db.session.rollback()
            flash("Enter valid fair-range percentages.", "danger")
        return redirect(url_for("price_management"))

    @app.route("/admin/prices/clear-sample", methods=["POST"])
    @role_required("admin")
    def clear_sample_prices():
        count = MarketPrice.query.filter_by(source="SAMPLE-DEMO").delete()
        if commit_or_rollback():
            flash(str(count) + " SAMPLE demo price rows cleared.", "success")
        else:
            flash("Could not clear sample rows.", "danger")
        return redirect(url_for("price_management"))

    @app.route("/price-prediction", methods=["GET", "POST"])
    def price_prediction():
        selected = request.values.get("crop", "Tomato").strip() or "Tomato"
        crop = Crop.query.filter(func.lower(Crop.name) == selected.lower()).first()
        selected = crop.name if crop else selected
        location = {
            key: request.values.get(key, "").strip()[:100] or None
            for key in ("state", "district", "market")
        }
        prediction = None
        error = None
        if request.values.get("crop"):
            try:
                days = int(request.values.get("days", 7))
                if crop:
                    prediction = forecast_for_crop(
                        crop.id, days, state=location["state"],
                        district=location["district"], market=location["market"]
                    )
                    if "error" in prediction:
                        error = prediction["error"]
                        prediction = None
                    elif current_user.is_authenticated:
                        db.session.add(Prediction(
                            crop_id=crop.id,
                            user_id=current_user.id,
                            current_price=prediction["current_price"],
                            predicted_price=prediction["predicted_price"],
                            days=prediction["days"],
                            mae=prediction["mae"],
                            points=prediction["points"],
                            is_sample=prediction["is_sample"],
                        ))
                        commit_or_rollback()
                else:
                    error = "Choose a crop in the market catalog."
            except (ValueError, TypeError):
                error = "Choose a forecast period of 7, 15 or 30 days."
        try:
            selected_days = int(request.values.get("days", 7))
        except (ValueError, TypeError):
            selected_days = 7
        selected_is_sample = False
        if crop:
            _, selected_is_sample = market_price_rows(
                crop.id, state=location["state"], district=location["district"], market=location["market"]
            )
        crop_listings = []
        if crop:
            listing_query = CropListing.query.filter(
                CropListing.crop_id == crop.id,
                CropListing.status.in_(("active", "preorder")),
                CropListing.image_filename.isnot(None),
                CropListing.deleted_at.is_(None) if hasattr(CropListing, "deleted_at") else True,
            )
            if location["state"]:
                listing_query = listing_query.filter(func.lower(CropListing.state) == location["state"].lower())
            if location["district"]:
                listing_query = listing_query.filter(func.lower(CropListing.district) == location["district"].lower())
            if location["market"]:
                listing_query = listing_query.filter(func.lower(CropListing.market) == location["market"].lower())
            crop_listings = listing_query.order_by(CropListing.created_at.desc()).limit(6).all()
            if not crop_listings:
                crop_listings = CropListing.query.filter(
                    CropListing.crop_id == crop.id,
                    CropListing.status.in_(("active", "preorder")),
                    CropListing.image_filename.isnot(None),
                ).order_by(CropListing.created_at.desc()).limit(6).all()
        return render_template(
            "price_prediction.html",
            crops=Crop.query.order_by(Crop.name).all(),
            selected=selected,
            selected_crop=crop,
            crop_listings=crop_listings,
            selected_days=selected_days if selected_days in (7, 15, 30) else 7,
            location=location,
            prediction=prediction,
            error=error,
            selected_is_sample=selected_is_sample,
        )

    @app.route("/api/price-history/<int:crop_id>")
    def price_history(crop_id):
        rows = MarketPrice.query.filter_by(crop_id=crop_id).order_by(MarketPrice.price_date.asc()).all()
        return jsonify([{"date": x.price_date.isoformat(), "price": x.price, "sample": not x.is_verified} for x in rows])

    @app.route("/transactions")
    @login_required
    def transaction_history():
        if current_user.role == "admin":
            txns = Transaction.query.order_by(Transaction.created_at.desc()).all()
        else:
            orders = Order.query.filter_by(buyer_id=current_user.id).all() if current_user.role == "buyer" else Order.query.join(OrderItem).filter(OrderItem.farmer_id == current_user.id).all()
            ids = [o.id for o in orders]
            txns = Transaction.query.filter(Transaction.order_id.in_(ids)).order_by(Transaction.created_at.desc()).all() if ids else []
        return render_template("transaction_history.html", transactions=txns)

    @app.route("/profile/phone-visibility", methods=["POST"])
    @role_required("farmer")
    def phone_visibility():
        current_user.farmer_profile.phone_public = request.form.get("phone_public") == "yes"
        if commit_or_rollback():
            flash("Phone visibility preference saved.", "success")
        else:
            flash("Could not save preference.", "danger")
        return redirect(url_for("farmer_dashboard"))

    @app.route("/profile/payout", methods=["POST"])
    @role_required("farmer")
    def payout_profile():
        legacy = request.form.get("payout_account", "").strip()
        if legacy and not request.form.get("account_number"):
            if not re.fullmatch(r"[A-Za-z0-9._-]{2,100}@[A-Za-z]{2,30}", legacy):
                flash("Enter a valid UPI ID.", "danger")
                return redirect(url_for("farmer_dashboard"))
            profile = current_user.farmer_profile
            profile.payout_account = legacy
            profile.upi_id = legacy
            profile.payout_status = "details_recorded_not_settled"
            for duplicate in FarmerProfile.query.filter(FarmerProfile.payout_account.isnot(None)).all():
                if duplicate.user_id != current_user.id and duplicate.payout_account == legacy:
                    db.session.add(FraudFlag(user_id=current_user.id, category="duplicate_payout_account", detail="Payout account matches another farmer profile"))
                    db.session.add(FraudFlag(user_id=duplicate.user_id, category="duplicate_payout_account", detail="Payout account matches another farmer profile"))
            audit("saved payout UPI details", "farmer_profile", profile.id)
            commit_or_rollback()
            flash("Payout UPI saved privately.", "success")
            return redirect(url_for("farmer_dashboard"))
        holder = request.form.get("bank_holder_name", "").strip()
        bank_name = request.form.get("bank_name", "").strip()
        account = re.sub(r"\D", "", request.form.get("account_number", "").strip())
        account_confirm = re.sub(r"\D", "", request.form.get("account_number_confirm", "").strip())
        ifsc = request.form.get("ifsc", "").strip().upper()
        upi = request.form.get("upi_id", "").strip()
        if not holder or not bank_name or not account or account != account_confirm:
            flash("Enter the account holder, bank name and matching account numbers.", "danger")
            return redirect(url_for("farmer_dashboard"))
        if not re.fullmatch(r"\d{8,18}", account):
            flash("Account number must contain 8 to 18 digits.", "danger")
            return redirect(url_for("farmer_dashboard"))
        if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc):
            flash("Enter a valid IFSC code.", "danger")
            return redirect(url_for("farmer_dashboard"))
        if upi and not re.fullmatch(r"[A-Za-z0-9._-]{2,100}@[A-Za-z]{2,30}", upi):
            flash("Enter a valid UPI ID.", "danger")
            return redirect(url_for("farmer_dashboard"))
        profile = current_user.farmer_profile
        encrypted = encrypt_account_number(account)
        if encrypted is None:
            flash("Bank encryption is not configured. Set FIELD_ENCRYPTION_KEY before saving bank details.", "danger")
            return redirect(url_for("farmer_dashboard"))
        profile.bank_holder_name = holder
        profile.bank_name = bank_name
        profile.encrypted_account_number = encrypted
        profile.bank_account_mask = account[-4:]
        profile.ifsc = ifsc
        profile.upi_id = upi or None
        profile.payout_account = "BANK **** " + account[-4:]
        profile.payout_status = "details_recorded_not_settled"
        audit("saved bank payout details", "farmer_profile", profile.id)
        if commit_or_rollback():
            flash("Payout details saved privately. This does not initiate a transfer.", "success")
        else:
            flash("Could not save payout details.", "danger")
        return redirect(url_for("farmer_dashboard"))

    @app.route("/admin/refund/<int:payment_id>", methods=["POST"])
    @role_required("admin")
    def refund_payment(payment_id):
        payment_obj = db.get_or_404(Payment, payment_id)
        amount = int(round(float(request.form.get("amount", 0)) * 100))
        refunded = db.session.query(func.coalesce(func.sum(Refund.amount_paise), 0)).filter_by(payment_id=payment_obj.id).filter(Refund.status != "failed").scalar()
        if payment_obj.status != "paid" or amount <= 0 or amount > payment_obj.amount_paise - refunded:
            flash("Refund exceeds the remaining refundable amount.", "danger")
        else:
            if not current_app.config.get("PAYMENT_MOCK"):
                try:
                    import razorpay
                    client = razorpay.Client(auth=(os.getenv("RAZORPAY_KEY_ID"), os.getenv("RAZORPAY_KEY_SECRET")))
                    result = client.payment.refund(payment_obj.razorpay_payment_id, {"amount": amount})
                    rid = result.get("id")
                except Exception:
                    current_app.logger.exception("Razorpay refund request failed")
                    flash("Razorpay refund could not be initiated.", "danger")
                    return redirect(url_for("admin_dashboard"))
            else:
                rid = "mock_refund_" + uuid.uuid4().hex
            db.session.add(Refund(payment_id=payment_obj.id, amount_paise=amount, status="processed", razorpay_refund_id=rid))
            db.session.add(Transaction(order_id=payment_obj.order_id, payment_id=payment_obj.id, amount=amount / 100, kind="refund", reference=rid))
            for item in db.session.get(Order, payment_obj.order_id).items:
                payout = Payout.query.filter_by(order_item_id=item.id).first()
                if payout:
                    if payout.status != "paid":
                        payout.status = "cancelled_refund"
                    else:
                        payout.status = "recovery_required"
                        payout.failed_reason = "Refund processed after payout"
            if commit_or_rollback():
                flash("Refund recorded with provider reference " + rid + ".", "success")
            else:
                flash("Could not record refund.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/payout/<int:item_id>", methods=["POST"])
    @role_required("admin")
    def mark_payout(item_id):
        item = db.get_or_404(OrderItem, item_id)
        ref = request.form.get("reference", "").strip()
        if not ref:
            flash("Enter the bank or settlement reference before marking payout settled.", "danger")
        else:
            item.payout_status = "settled"
            payout = Payout.query.filter_by(order_item_id=item.id).first()
            if payout:
                payout.status = "paid"
                payout.bank_reference = ref
                payout.paid_at = utcnow()
                db.session.add(Notification(user_id=item.farmer_id, kind="payout", message="Payout marked paid. Bank reference: " + ref))
                audit("marked payout paid", "payout", payout.id, "Bank reference recorded")
            if not Transaction.query.filter_by(order_id=item.order_id, kind="payout").filter_by(reference=ref).first():
                db.session.add(Transaction(order_id=item.order_id, amount=item.amount, kind="payout", reference=ref, status="externally_settled"))
            if commit_or_rollback():
                flash("Payout marked settled with reference " + ref + ". This records the external settlement; it does not transfer funds.", "success")
            else:
                flash("Could not record payout.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/review/<int:item_id>", methods=["POST"])
    @role_required("buyer")
    def review_order(item_id):
        item = db.get_or_404(OrderItem, item_id)
        stars = int(request.form.get("stars", 0))
        if item.order.buyer_id != current_user.id or item.status != "delivered":
            flash("Reviews are allowed only after delivery of your order.", "danger")
        elif not 1 <= stars <= 5 or Review.query.filter_by(order_item_id=item.id).first():
            flash("Select 1–5 stars; each delivered item can be reviewed once.", "danger")
        else:
            db.session.add(Review(order_item_id=item.id, buyer_id=current_user.id, farmer_id=item.farmer_id, stars=stars, body=request.form.get("body", "")[:1000]))
            if commit_or_rollback():
                flash("Review submitted.", "success")
            else:
                flash("Could not save review.", "danger")
        return redirect(url_for("orders"))

    @app.route("/admin/support-price", methods=["POST"])
    @role_required("admin")
    def support_price_add():
        try:
            db.session.add(SupportPrice(crop_id=int(request.form["crop_id"]), price=float(request.form["price"]),
                valid_from=date.fromisoformat(request.form["valid_from"]), valid_to=date.fromisoformat(request.form["valid_to"]) if request.form.get("valid_to") else None,
                source=request.form.get("source", "")))
            if commit_or_rollback():
                flash("MSP guide published.", "success")
            else:
                flash("Could not save MSP.", "danger")
        except (ValueError, KeyError):
            db.session.rollback()
            flash("Enter a valid MSP and date.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/scheme", methods=["POST"])
    @role_required("admin")
    def scheme_add():
        db.session.add(Scheme(name=request.form.get("name", "")[:160], description=request.form.get("description", ""),
            eligibility=request.form.get("eligibility", "")[:500], link=request.form.get("link", "")[:500]))
        if commit_or_rollback():
            flash("Scheme published.", "success")
        else:
            flash("Could not publish scheme.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/farmer/subsidy/<int:subsidy_id>", methods=["POST"])
    @role_required("admin")
    def subsidy_status(subsidy_id):
        sub = db.get_or_404(Subsidy, subsidy_id)
        status, ref = request.form.get("status"), request.form.get("reference", "").strip()
        if status not in ("approved", "transferred", "failed") or (status == "transferred" and not ref):
            flash("A reference is required before recording a subsidy transfer.", "danger")
        else:
            sub.status, sub.reference = status, ref or None
            if commit_or_rollback():
                flash("Subsidy status recorded.", "success")
            else:
                flash("Could not save subsidy status.", "danger")
        return redirect(url_for("admin_dashboard"))

    @app.route("/complaints", methods=["GET", "POST"])
    @login_required
    def complaints():
        if request.method == "POST":
            db.session.add(Complaint(reporter_id=current_user.id, subject=request.form.get("subject", "")[:180],
                details=request.form.get("details", ""), order_id=int(request.form["order_id"]) if request.form.get("order_id") else None))
            if commit_or_rollback():
                flash("Complaint submitted.", "success")
            else:
                flash("Could not submit complaint.", "danger")
            return redirect(url_for("complaints"))
        rows = Complaint.query.filter_by(reporter_id=current_user.id).all() if current_user.role != "admin" else Complaint.query.order_by(Complaint.created_at.desc()).all()
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-4'><h1>Complaints</h1>{% if current_user.role!='admin' %}<form method='post'><input type='hidden' name='csrf_token' value='{{ csrf_token() }}'><input name='subject' class='form-control my-2' required placeholder='Subject'><textarea name='details' class='form-control my-2' required></textarea><button class='btn btn-success'>Submit</button></form>{% endif %}{% for c in rows %}<article class='card p-3 my-2'>{{ c.subject }} · {{ c.status }} {{ c.resolution or '' }}</article>{% endfor %}</main>{% endblock %}", rows=rows)

    @app.route("/admin/complaint/<int:complaint_id>", methods=["POST"])
    @role_required("admin")
    def complaint_update(complaint_id):
        c = db.get_or_404(Complaint, complaint_id)
        status = request.form.get("status")
        if status not in ("open", "investigating", "resolved", "rejected"):
            flash("Invalid complaint status.", "danger")
        else:
            c.status, c.resolution, c.decided_by = status, request.form.get("resolution", "")[:2000], current_user.id
            if commit_or_rollback():
                flash("Complaint updated.", "success")
            else:
                flash("Could not update complaint.", "danger")
        return redirect(url_for("complaints"))

    @app.route("/subscriptions", methods=["GET", "POST"])
    @role_required("buyer")
    def subscriptions():
        if request.method == "POST":
            listing = db.get_or_404(CropListing, int(request.form.get("listing_id", 0)))
            sub = Subscription(buyer_id=current_user.id, farmer_id=listing.farmer_id, next_due=date.fromisoformat(request.form.get("next_due") or date.today().isoformat()), basket_name=request.form.get("basket_name", "Weekly basket")[:120])
            db.session.add(sub)
            db.session.flush()
            db.session.add(BasketItem(subscription_id=sub.id, listing_id=listing.id, quantity=float(request.form.get("quantity", 1))))
            if commit_or_rollback():
                flash("Subscription created. Future orders require normal checkout/payment.", "success")
            else:
                flash("Could not create subscription.", "danger")
            return redirect(url_for("subscriptions"))
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-4'><h1>Subscriptions</h1><form method='post'><input type='hidden' name='csrf_token' value='{{ csrf_token() }}'><select name='listing_id' class='form-select my-2'>{% for l in listings %}<option value='{{ l.id }}'>{{ l.crop.name }} — {{ l.location }}</option>{% endfor %}</select><input name='quantity' type='number' min='0.1' step='0.1' value='1' class='form-control my-2'><input name='next_due' type='date' class='form-control my-2'><button class='btn btn-success'>Subscribe</button></form>{% for s in subs %}<p>{{ s.basket_name }} · {{ s.status }} · due {{ s.next_due }}</p>{% endfor %}</main>{% endblock %}", listings=CropListing.query.filter_by(status="active").all(), subs=Subscription.query.filter_by(buyer_id=current_user.id).all())

    @app.route("/subscriptions/<int:sub_id>/<action>", methods=["POST"])
    @role_required("buyer")
    def subscription_action(sub_id, action):
        sub = db.get_or_404(Subscription, sub_id)
        if sub.buyer_id != current_user.id:
            abort(403)
        if action not in ("pause", "resume", "cancel"):
            abort(404)
        sub.status = {"pause": "paused", "resume": "active", "cancel": "cancelled"}[action]
        if commit_or_rollback():
            flash("Subscription " + sub.status + ".", "success")
        else:
            flash("Could not update subscription.", "danger")
        return redirect(url_for("subscriptions"))

    @app.route("/bulk", methods=["GET", "POST"])
    @role_required("buyer")
    def bulk():
        if request.method == "POST":
            b = BulkRequest(buyer_id=current_user.id, crop_id=int(request.form["crop_id"]), quantity=float(request.form["quantity"]), required_date=date.fromisoformat(request.form["required_date"]))
            db.session.add(b)
            if commit_or_rollback():
                flash("Bulk request sent to farmers.", "success")
            else:
                flash("Could not create bulk request.", "danger")
            return redirect(url_for("bulk"))
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-4'><h1>Bulk order request</h1><form method='post'><input type='hidden' name='csrf_token' value='{{ csrf_token() }}'><select name='crop_id' class='form-select my-2'>{% for c in crops %}<option value='{{ c.id }}'>{{ c.name }}</option>{% endfor %}</select><input name='quantity' class='form-control my-2' type='number' min='1' required><input name='required_date' class='form-control my-2' type='date' required><button class='btn btn-success'>Request quotes</button></form><h2>Quotes</h2>{% for q in quotes %}<p>₹{{ q.quoted_price }}/kg (market and MSP shown to admin) <form method='post' action='{{ url_for(\"bulk_accept\", quote_id=q.id) }}'><input type='hidden' name='csrf_token' value='{{ csrf_token() }}'><button class='btn btn-sm btn-outline-success'>Accept</button></form></p>{% endfor %}</main>{% endblock %}", crops=Crop.query.all(), quotes=BulkQuote.query.join(BulkRequest).filter(BulkRequest.buyer_id == current_user.id).all())

    @app.route("/bulk/quote/<int:request_id>", methods=["POST"])
    @role_required("farmer")
    def bulk_quote(request_id):
        br = db.get_or_404(BulkRequest, request_id)
        listing = CropListing.query.filter_by(farmer_id=current_user.id, crop_id=br.crop_id, status="active").first()
        if not listing:
            flash("Create an active matching listing before quoting.", "danger")
        else:
            db.session.add(BulkQuote(request_id=br.id, farmer_id=current_user.id, listing_id=listing.id, quoted_price=float(request.form.get("price", 0))))
            if commit_or_rollback():
                flash("Bulk quote sent.", "success")
            else:
                flash("Could not send quote.", "danger")
        return redirect(url_for("farmer_dashboard"))

    @app.route("/bulk/accept/<int:quote_id>", methods=["POST"])
    @role_required("buyer")
    def bulk_accept(quote_id):
        quote = db.get_or_404(BulkQuote, quote_id)
        br = db.session.get(BulkRequest, quote.request_id)
        if br.buyer_id != current_user.id:
            abort(403)
        listing = db.session.get(CropListing, quote.listing_id)
        if br.quantity > listing.quantity_kg:
            flash("Farmer's available quantity is below this request.", "danger")
        else:
            order = Order(buyer_id=current_user.id, status="pending", payment_method="online", total=br.quantity * quote.quoted_price)
            db.session.add(order)
            db.session.flush()
            db.session.add(OrderItem(order_id=order.id, listing_id=listing.id, farmer_id=quote.farmer_id, quantity=br.quantity,
                                     unit_price=quote.quoted_price, amount=order.total))
            br.accepted_quote_id, br.status, quote.status = quote.id, "accepted", "accepted"
            db.session.add(Payment(order_id=order.id, status="awaiting_payment", amount_paise=int(round(order.total * 100))))
            if commit_or_rollback():
                flash("Quote accepted; order awaits checkout/payment.", "success")
            else:
                flash("Could not create order.", "danger")
        return redirect(url_for("bulk"))

    @app.route("/reports/planning.csv")
    @role_required("admin")
    def planning_report():
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["crop", "active_supply_kg", "upcoming_supply_kg", "ordered_demand_kg", "balance_kg"])
        for crop in Crop.query.all():
            supply = db.session.query(func.coalesce(func.sum(CropListing.quantity_kg), 0)).filter_by(crop_id=crop.id, status="active").scalar()
            demand = db.session.query(func.coalesce(func.sum(OrderItem.quantity), 0)).join(Order).filter(OrderItem.listing.has(crop_id=crop.id), Order.status != "rejected").scalar()
            writer.writerow([crop.name, supply, 0, demand, supply - demand])
        from flask import Response
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=planning-report.csv"})

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-5'><h1>403 · Access denied</h1><p>You do not have permission to view this page.</p><a href='{{ url_for(\"index\") }}'>Return home</a></main>{% endblock %}"), 403

    @app.errorhandler(404)
    def not_found(_error):
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-5'><h1>404 · Page not found</h1><p>The requested record or page was not found.</p><a href='{{ url_for(\"index\") }}'>Return home</a></main>{% endblock %}"), 404

    @app.errorhandler(413)
    def too_large(_error):
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-5'><h1>413 · Image too large</h1><p>Uploads must be 4 MB or smaller.</p></main>{% endblock %}"), 413

    @app.errorhandler(400)
    def bad_request(error):
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-5'><h1>400 · Request could not be processed</h1><p>{{ error.description }}</p><a href='{{ request.referrer or url_for(\"index\") }}'>Go back</a></main>{% endblock %}", error=error), 400

    @app.errorhandler(500)
    def server_error(_error):
        db.session.rollback()
        return render_template_string("{% extends 'base.html' %}{% block content %}<main class='container py-5'><h1>500 · Something went wrong</h1><p>Please try again. Your data has not been intentionally reset.</p></main>{% endblock %}"), 500


def register_commands(app):
    import click

    @app.cli.command("backup-db")
    def backup_db():
        uri = app.config["SQLALCHEMY_DATABASE_URI"]
        if not uri.startswith("sqlite:"):
            raise click.ClickException("Backup command currently supports SQLite only.")
        path = uri.replace("sqlite:///", "", 1)
        if not os.path.isabs(path):
            path = os.path.abspath(path)
        if not os.path.exists(path):
            raise click.ClickException("Database file does not exist yet.")
        target = os.path.join(os.path.dirname(path), "agriconnect_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".db")
        shutil.copy2(path, target)
        click.echo("Database backup created: " + target)

    @app.cli.command("reset-db")
    @click.option("--yes", is_flag=True)
    def reset_db(yes):
        if not yes:
            raise click.ClickException("Destructive reset requires --yes. Existing database will be backed up first.")
        uri = app.config["SQLALCHEMY_DATABASE_URI"]
        if not uri.startswith("sqlite:"):
            raise click.ClickException("reset-db only supports SQLite.")
        path = uri.replace("sqlite:///", "", 1)
        if not os.path.isabs(path):
            path = os.path.abspath(path)
        if os.path.exists(path):
            target = os.path.join(os.path.dirname(path), "agriconnect_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".db")
            shutil.copy2(path, target)
            click.echo("Backup created: " + target)
        db.drop_all()
        db.create_all()
        seed_master_data()
        click.echo("Database reset complete.")

    @app.cli.command("import-prices")
    @click.argument("path")
    @click.option("--unit", type=click.Choice(["per_kg", "per_quintal"]), default="per_kg")
    @click.option("--create-missing/--no-create-missing", default=False)
    @click.option("--sample", "force_sample", is_flag=True, help="Mark file as synthetic SAMPLE-DEMO data")
    def import_prices(path, unit, create_missing, force_sample):
        resolved = os.path.abspath(path)
        if not os.path.isfile(resolved):
            raise click.ClickException("CSV file not found: " + resolved)
        report = import_price_csv(
            resolved, unit=unit, create_missing=create_missing,
            filename=os.path.basename(resolved),
            force_sample=force_sample,
        )
        train_and_register_models(7)
        train_and_register_models(15)
        train_and_register_models(30)
        click.echo(json.dumps(report, indent=2, sort_keys=True))

    @app.cli.command("train-models")
    def train_models():
        counts = {
            str(horizon): train_and_register_models(horizon)
            for horizon in (7, 15, 30)
        }
        click.echo(json.dumps(counts, sort_keys=True))

    @app.cli.command("seed-demo")
    def seed_demo():
        for crop in Crop.query.all():
            exists = MarketPrice.query.filter_by(crop_id=crop.id, source="SAMPLE-DEMO").first()
            if not exists:
                for n in range(90):
                    d = date.today() - timedelta(days=90 - n)
                    # Explicitly synthetic data for UI/model testing only.
                    value = 20 + (crop.id * 3) + n * 0.06 + ((n % 14) - 7) * 0.15
                    db.session.add(MarketPrice(crop_id=crop.id, price=value, price_date=d, is_verified=False, source="SAMPLE-DEMO"))
        if commit_or_rollback():
            click.echo("Synthetic sample prices seeded; excluded from verified pricing.")
        else:
            raise click.ClickException("Could not seed sample prices.")

    @app.cli.command("train-price-models")
    def train_price_models():
        from ml_models.predictor import save_model_bundle
        from ml_models.train_model import fit_model_bundle

        grouped = {}
        rows = MarketPrice.query.filter_by(is_verified=True).filter(
            MarketPrice.price_date <= date.today()
        ).order_by(
            MarketPrice.crop_id, MarketPrice.state, MarketPrice.district,
            MarketPrice.market, MarketPrice.price_date
        ).all()
        for row in rows:
            scope = (row.crop_id, row.state, row.district, row.market)
            grouped.setdefault(scope, []).append((row.price_date, row.price))

        trained = 0
        for scope_values, observations in grouped.items():
            crop_id, state, district, market = scope_values
            scope = {
                "crop_id": crop_id,
                "state": state,
                "district": district,
                "market": market,
            }
            try:
                bundle = fit_model_bundle(observations)
            except ValueError as exc:
                click.echo(
                    "Skipped crop " + str(crop_id) + " at "
                    + (market or district or state or "all regions")
                    + ": " + str(exc)
                )
                continue
            save_model_bundle(bundle, scope)
            trained += 1

        if not trained:
            raise click.ClickException(
                "No verified crop/location series had enough valid data to train."
            )
        click.echo(
            "Trained " + str(trained)
            + " verified crop/location model(s); metrics saved to ml_models/metrics.json."
        )

    @app.cli.command("run-settlements")
    def run_settlements():
        trigger = setting_value("PAYOUT_TRIGGER", os.getenv("PAYOUT_TRIGGER", "delivered")).lower()
        created = 0
        for item in OrderItem.query.all():
            eligible = item.status == "delivered" if trigger == "delivered" else item.order.status == "paid"
            if eligible:
                before = Payout.query.filter_by(order_item_id=item.id).first()
                create_payout_for_item(item)
                if before is None:
                    created += 1
        commit_or_rollback()
        click.echo("Created or found " + str(created) + " new payout record(s); existing records were unchanged.")

    @app.cli.command("run-subscriptions")
    def run_subscriptions():
        made = 0
        due_subscriptions = Subscription.query.filter_by(status="active").filter(Subscription.next_due <= date.today()).all()
        for sub in due_subscriptions:
            cycle = sub.next_due.isoformat()
            if sub.cycle_key == cycle:
                continue
            items = [db.session.get(CropListing, x.listing_id) for x in sub.items]
            total = sum(i.quantity * l.price_per_kg for i, l in zip(sub.items, items) if l)
            order = Order(buyer_id=sub.buyer_id, status="pending", payment_method="cod", total=total)
            db.session.add(order)
            db.session.flush()
            for basket, listing in zip(sub.items, items):
                if listing:
                    db.session.add(OrderItem(order_id=order.id, listing_id=listing.id, farmer_id=listing.farmer_id,
                        quantity=basket.quantity, unit_price=listing.price_per_kg, amount=basket.quantity * listing.price_per_kg))
            db.session.add(Payment(order_id=order.id, status="cod_pending", amount_paise=int(round(total * 100))))
            sub.cycle_key = cycle
            sub.next_due = sub.next_due + timedelta(days=7)
            made += 1
        if commit_or_rollback():
            click.echo("Generated " + str(made) + " due subscription order(s); no automatic card charge was made.")
        else:
            raise click.ClickException("Could not generate subscription orders.")

    @app.cli.command("selftest")
    def selftest():
        temp = os.path.join(ROOT, "database", "selftest_" + uuid.uuid4().hex + ".db")
        test_upload_dir = os.path.join(ROOT, "database", "selftest_uploads_" + uuid.uuid4().hex)
        test_app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": True, "SECRET_KEY": "selftest-secret",
                               "SQLALCHEMY_DATABASE_URI": "sqlite:///" + temp.replace("\\", "/"),
                               "PAYMENT_MOCK": True, "CROP_UPLOAD_DIR": test_upload_dir})
        client = test_app.test_client()
        client.get("/register")
        outcomes = []
        test_uploads = []
        def check(name, fn):
            try:
                fn()
                outcomes.append((name, True, ""))
            except Exception as exc:
                location = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
                detail = str(exc) or "assertion failed"
                if location:
                    detail += " at " + os.path.basename(location.filename) + ":" + str(location.lineno)
                outcomes.append((name, False, detail))
        def token():
            with client.session_transaction() as sess:
                return sess.get("_csrf_token")
        def post(path, data=None, json_data=None):
            csrf = token()
            if json_data is not None:
                return client.post(path, json=json_data, headers={"X-CSRFToken": csrf})
            data = dict(data or {})
            data["csrf_token"] = csrf
            return client.post(path, data=data, follow_redirects=True)
        def row_sample_import_check():
            import tempfile
            with tempfile.TemporaryDirectory() as import_dir:
                path = os.path.join(import_dir, "mixed-prices.csv")
                with open(path, "w", encoding="utf-8", newline="") as price_file:
                    writer = csv.writer(price_file)
                    writer.writerow([
                        "crop", "market", "date", "modal_price", "is_sample",
                    ])
                    writer.writerow([
                        "Wheat", "Sample Test Market", date.today().isoformat(),
                        "25", "true",
                    ])
                    writer.writerow([
                        "Wheat", "Verified Test Market", date.today().isoformat(),
                        "26", "",
                    ])
                with test_app.app_context():
                    report = import_price_csv(path, filename="mixed-prices.csv")
                    wheat = Crop.query.filter_by(name="Wheat").first()
                    sample = MarketPrice.query.filter_by(
                        crop_id=wheat.id, market="Sample Test Market",
                        price_date=date.today(),
                    ).first()
                    verified = MarketPrice.query.filter_by(
                        crop_id=wheat.id, market="Verified Test Market",
                        price_date=date.today(),
                    ).first()
                    assert report["inserted"] == 2
                    assert sample and not sample.is_verified
                    assert sample.source == "SAMPLE-DEMO"
                    assert verified and verified.is_verified
        def register(name, email, role, password="Farmer123"):
            return post("/register", {"name": name, "email": email, "role": role, "password": password, "state": "Test", "phone": "9999999999"})
        def crop_catalog_check():
            with test_app.app_context():
                for name in ("Corn", "Ladyfinger"):
                    db.session.delete(Crop.query.filter_by(name=name).one())
                db.session.flush()
                old_crops = {
                    "Maize": "maize",
                    "Ladies Finger": "ladies-finger",
                    "Okra": "okra",
                    "Banana": "banana",
                }
                crops = {
                    name: Crop(name=name, slug=slug)
                    for name, slug in old_crops.items()
                }
                db.session.add_all(crops.values())
                db.session.flush()
                for name, price in (("Maize", 10), ("Ladies Finger", 20), ("Okra", 30)):
                    db.session.add(MarketPrice(
                        crop_id=crops[name].id,
                        price=price,
                        price_date=date.today(),
                    ))
                db.session.commit()

                seed_master_data()

                names = {crop.name for crop in Crop.query.all()}
                assert {"Corn", "Ladyfinger", "Capsicum", "Radish", "Drumstick", "Ridge Gourd"} <= names
                assert not {"Maize", "Okra", "Ladies Finger", "Banana"} & names
                corn = Crop.query.filter_by(name="Corn").one()
                ladyfinger = Crop.query.filter_by(name="Ladyfinger").one()
                assert MarketPrice.query.filter_by(crop_id=corn.id).count() == 1
                assert MarketPrice.query.filter_by(crop_id=ladyfinger.id).count() == 2
                seed_master_data()
                assert Crop.query.filter_by(name="Ladyfinger").count() == 1
        # Save a fresh CSRF session for each client.
        check("CSRF enforced", lambda: (_ for _ in ()).throw(AssertionError("POST without token accepted")) if client.post("/register", data={"name":"x"}) .status_code != 400 else None)
        check("Per-row sample CSV import", row_sample_import_check)
        check("Crop catalog aliases and legacy data", crop_catalog_check)
        def auth_check():
            register("Farmer", "farmer@test.local", "farmer")
            register("Buyer", "buyer@test.local", "buyer")
            register("Third", "third@test.local", "buyer")
            with test_app.app_context():
                farmer = User.query.filter_by(email="farmer@test.local").first()
                farmer.farmer_profile.verification_status = "verified"
                admin = User.query.filter_by(role="admin").first()
                assert farmer and admin and User.query.filter_by(email="buyer@test.local").first()
                assert Crop.query.filter_by(name="Wheat", slug="wheat").first()
                db.session.commit()
            client.post("/login", data={"email":"farmer@test.local", "password":"Farmer123", "csrf_token":token()})
            assert client.get("/farmer").status_code == 200
            assert client.get("/admin").status_code == 403
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local", "password":"Farmer123", "csrf_token":token()})
            assert client.get("/farmer").status_code == 403
        def listing_check():
            client.get("/logout")
            client.post("/login", data={"email":"farmer@test.local","password":"Farmer123","csrf_token":token()})
            with test_app.app_context():
                crop = Crop.query.filter_by(name="Tomato").first()
                db.session.add(MarketPrice(crop_id=crop.id, price=30, price_date=date.today(), is_verified=True, source="TEST"))
                db.session.commit()
                cid = crop.id
            upload_data = {"crop_id": str(cid), "quantity":"20", "price":"30", "location":"Test", "harvest_date":date.today().isoformat(),"grade":"A", "csrf_token":token(),
                           "image":(io.BytesIO(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/r/8AAAAASUVORK5CYII=")), "tomato.png")}
            r = client.post("/crop/add", data=upload_data, content_type="multipart/form-data", follow_redirects=True)
            assert r.status_code == 200
            with test_app.app_context():
                listing = CropListing.query.filter_by(farmer_id=User.query.filter_by(email="farmer@test.local").first().id).first()
                assert listing and listing.status == "active"
                lid = listing.id
                assert listing.image_filename and os.path.isfile(os.path.join(test_upload_dir, listing.image_filename))
                uploaded_filename = listing.image_filename
                test_uploads.append(os.path.join(test_upload_dir, uploaded_filename))
                assert os.path.isfile(os.path.join(ROOT,"static","images","crop_tomato.svg"))
            assert client.get("/uploads/crops/" + uploaded_filename).status_code == 200
            with test_app.app_context():
                db.session.remove()
                db.engine.dispose()
                persisted = db.session.get(CropListing, lid)
                assert persisted and persisted.image_filename
            assert client.get("/marketplace?crop=Tomato").status_code == 200
            assert client.get("/crop/" + str(lid)).status_code == 200
            with test_app.app_context():
                farmer_id = User.query.filter_by(email="farmer@test.local").first().id
                initial_count = CropListing.query.filter_by(farmer_id=farmer_id).count()
            post("/crop/add", {"crop_id":str(cid),"quantity":"2","price":"100","location":"Test","harvest_date":date.today().isoformat(),"grade":"A"})
            with test_app.app_context():
                assert CropListing.query.filter_by(farmer_id=farmer_id).count() == initial_count
            post("/crop/add", {"crop_id":str(cid),"quantity":"2","price":"100","location":"Test","harvest_date":(date.today()+timedelta(days=1)).isoformat(),"grade":"A","exceptional_reason":"Premium grade and transport"})
            with test_app.app_context():
                pr = PriceRequest.query.filter_by(status="pending").first()
                assert pr and db.session.get(CropListing,pr.listing_id).status == "pending_price"
                pr_id = pr.id
            client.get("/logout")
            client.post("/login", data={"email":os.getenv("ADMIN_EMAIL","admin@agriconnect.local"),"password":os.getenv("ADMIN_PASSWORD","Admin12345"),"csrf_token":token()})
            post("/admin/price-request/"+str(pr_id), {"decision":"approved","reason":"Reviewed"})
            with test_app.app_context():
                assert db.session.get(PriceRequest,pr_id).status == "approved"
                assert db.session.get(CropListing,db.session.get(PriceRequest,pr_id).listing_id).status == "preorder"
            client.get("/logout")
            client.post("/login", data={"email":"farmer@test.local","password":"Farmer123","csrf_token":token()})
            post("/crop/add", {"crop_id":str(cid),"quantity":"5","price":"30","location":"Upcoming test farm","harvest_date":(date.today()+timedelta(days=5)).isoformat(),"grade":"A"})
            with test_app.app_context():
                preorder_listing = CropListing.query.filter_by(farmer_id=farmer_id,status="preorder").first()
                assert preorder_listing
                preorder_listing_id=preorder_listing.id
                preorder_stock=preorder_listing.quantity_kg
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            post("/preorder/start/"+str(preorder_listing_id), {"quantity":"2"})
            with test_app.app_context():
                pre = PreOrder.query.filter_by(listing_id=preorder_listing_id).first()
                assert pre and pre.status=="pending" and db.session.get(CropListing,preorder_listing_id).quantity_kg==preorder_stock
                pre_id=pre.id
            client.get("/logout")
            client.post("/login", data={"email":"farmer@test.local","password":"Farmer123","csrf_token":token()})
            post("/preorder/"+str(pre_id)+"/decision", {"decision":"accepted"})
            post("/crop/"+str(preorder_listing_id)+"/confirm-harvest", {})
            with test_app.app_context():
                assert db.session.get(PreOrder,pre_id).status=="converted"
                assert db.session.get(CropListing,preorder_listing_id).status=="active"
                assert db.session.get(CropListing,preorder_listing_id).quantity_kg==preorder_stock
            dashboard_html = client.get("/farmer").data
            add_html = client.get("/crop/add").data
            assert b"Verified market reference" in dashboard_html and b"forecast-display" in dashboard_html
            assert b"Price awareness" in add_html and b"Forecast is an estimate" in add_html
        def enquiry_check():
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            with test_app.app_context():
                lid = CropListing.query.filter_by(status="active").first().id
            post("/enquiry/start/"+str(lid), {"message":"Is this fresh?"})
            post("/enquiry/start/"+str(lid), {"message":"A follow-up"})
            with test_app.app_context():
                enq = Enquiry.query.first()
                assert enq and Enquiry.query.count() == 1
                eid = enq.id
            assert client.get("/enquiry/"+str(eid)).status_code == 200
            post("/enquiry/"+str(eid)+"/reply", {"message":"Yes, harvested today"})
            client.get("/logout")
            client.post("/login", data={"email":"third@test.local","password":"Farmer123","csrf_token":token()})
            assert client.get("/enquiry/"+str(eid)).status_code == 403
            client.get("/logout")
            client.post("/login", data={"email":"farmer@test.local","password":"Farmer123","csrf_token":token()})
            assert client.get("/enquiry/"+str(eid)).status_code == 200
        def payment_check():
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            with test_app.app_context():
                listing = CropListing.query.filter_by(status="active").first()
                lid = listing.id
                initial = listing.quantity_kg
                second_listing = CropListing(
                    crop_id=listing.crop_id, farmer_id=listing.farmer_id, quantity_kg=10,
                    price_per_kg=listing.price_per_kg, location="Second test plot",
                    harvest_date=date.today() + timedelta(days=1), grade="A", status="active",
                )
                db.session.add(second_listing)
                db.session.commit()
                second_lid = second_listing.id
            post("/cart/add/"+str(lid), {"quantity":str(initial+1)})
            with test_app.app_context():
                assert Cart.query.filter_by(buyer_id=User.query.filter_by(email="buyer@test.local").first().id).first() is None
            post("/cart/add/"+str(lid), {"quantity":"2"})
            post("/cart/add/"+str(second_lid), {"quantity":"2"})
            assert client.get("/cart").status_code == 200
            post("/checkout", {"payment_method":"online"})
            with test_app.app_context():
                order = Order.query.filter_by(buyer_id=User.query.filter_by(email="buyer@test.local").first().id,payment_method="online").order_by(Order.id.desc()).first()
                pay = Payment.query.filter_by(order_id=order.id).first()
                oid, rp_oid, amount = order.id, pay.razorpay_order_id, pay.amount_paise
                assert order.total == 156 and amount == 15600
                assert len(order.items) == 2
                assert round(sum(item.shipping for item in order.items), 2) == round(order.shipping, 2)
            payment_html = client.get("/payment/"+str(oid))
            assert payment_html.status_code == 200
            assert b"data:image/png;base64," in payment_html.data
            forged = {"order_id":oid,"razorpay_order_id":rp_oid,"razorpay_payment_id":"pay_bad","razorpay_signature":"no"}
            assert post("/payment/verify", json_data=forged).status_code == 400
            signature = hmac.new(b"test_secret",(rp_oid+"|pay_good").encode(),hashlib.sha256).hexdigest()
            good = dict(forged,razorpay_payment_id="pay_good",razorpay_signature=signature)
            assert post("/payment/verify",json_data=good).status_code == 200
            assert post("/payment/verify",json_data=good).status_code == 200
            with test_app.app_context():
                assert abs(db.session.get(CropListing,lid).quantity_kg - (initial-2)) < .01
                assert Transaction.query.filter_by(order_id=oid,kind="payment").count() == 1
                pay_id = Payment.query.filter_by(order_id=oid).first().id
                cod_before = db.session.get(CropListing,lid).quantity_kg
            # Refunds have explicit bounds and retain provider reference records.
            client.get("/logout")
            client.post("/login", data={"email":os.getenv("ADMIN_EMAIL","admin@agriconnect.local"),"password":os.getenv("ADMIN_PASSWORD","Admin12345"),"csrf_token":token()})
            post("/admin/refund/"+str(pay_id), {"amount":"1.00"})
            with test_app.app_context():
                assert Refund.query.filter_by(payment_id=pay_id).count() == 1
            post("/admin/refund/"+str(pay_id), {"amount":"1000.00"})
            with test_app.app_context():
                assert Refund.query.filter_by(payment_id=pay_id).count() == 1
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            # Verify COD stock reservation happens only after farmer acceptance.
            post("/cart/add/"+str(lid), {"quantity":"1"})
            post("/checkout", {"payment_method":"cod"})
            with test_app.app_context():
                cod_order = Order.query.filter_by(buyer_id=User.query.filter_by(email="buyer@test.local").first().id, payment_method="cod").order_by(Order.id.desc()).first()
                cod_item = cod_order.items[0]
                cod_oid, cod_item_id = cod_order.id, cod_item.id
                assert abs(db.session.get(CropListing,lid).quantity_kg-cod_before) < .01
            client.get("/logout")
            client.post("/login", data={"email":"farmer@test.local","password":"Farmer123","csrf_token":token()})
            post("/order/"+str(cod_oid)+"/status", {"item_id":str(cod_item_id),"status":"accepted","shipment_method":"self","vehicle_details":"Test vehicle"})
            with test_app.app_context():
                assert abs(db.session.get(CropListing,lid).quantity_kg-(cod_before-1)) < .01
            post("/order/"+str(cod_oid)+"/status", {"item_id":str(cod_item_id),"status":"accepted","shipment_method":"self","vehicle_details":"Test vehicle"})
            with test_app.app_context():
                assert abs(db.session.get(CropListing,lid).quantity_kg-(cod_before-1)) < .01
            for next_status in ("packed","shipped","out_for_delivery","delivered"):
                post("/order/"+str(cod_oid)+"/status", {"item_id":str(cod_item_id),"status":next_status})
            with test_app.app_context():
                cod_order_item = db.session.get(OrderItem, cod_item_id)
                payout = Payout.query.filter_by(order_item_id=cod_item_id).first()
                expected_shipping_credit = float(money(Decimal(str(cod_order_item.shipping)) * Decimal("0.90")))
                assert payout and payout.shipping_credit == expected_shipping_credit
                assert round(cod_order_item.shipping - payout.shipping_credit, 2) == round(cod_order_item.shipping * 0.10, 2)
            post("/order/"+str(cod_oid)+"/cod-collected", {})
            with test_app.app_context():
                assert Transaction.query.filter_by(order_id=cod_oid,kind="cod").count() == 1
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            post("/review/"+str(cod_item_id), {"stars":"5","body":"Good harvest"})
            post("/review/"+str(cod_item_id), {"stars":"5","body":"Duplicate"})
            with test_app.app_context():
                assert Review.query.filter_by(order_item_id=cod_item_id).count() == 1
            # Signature verification for webhooks is independent from form CSRF.
            secret = "selftest-webhook-secret"
            previous_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET")
            os.environ["RAZORPAY_WEBHOOK_SECRET"] = secret
            try:
                body = json.dumps({"event":"payment.captured","payload":{"payment":{"entity":{"id":"pay_good","order_id":rp_oid,"amount":amount,"status":"captured"}}}}).encode()
                assert client.post("/webhook/razorpay", data=body, content_type="application/json", headers={"X-Razorpay-Signature":"bad"}).status_code == 400
                wh_sig = hmac.new(secret.encode(),body,hashlib.sha256).hexdigest()
                assert client.post("/webhook/razorpay", data=body, content_type="application/json", headers={"X-Razorpay-Signature":wh_sig}).status_code == 200
                assert client.post("/webhook/razorpay", data=body, content_type="application/json", headers={"X-Razorpay-Signature":wh_sig}).status_code == 200
            finally:
                if previous_secret is None:
                    os.environ.pop("RAZORPAY_WEBHOOK_SECRET",None)
                else:
                    os.environ["RAZORPAY_WEBHOOK_SECRET"] = previous_secret
        def prediction_check():
            client.get("/logout")
            with test_app.app_context():
                from ml_models.predictor import predict_price, InsufficientData
                try:
                    predict_price([], 7)
                except InsufficientData:
                    pass
                else:
                    raise AssertionError("Insufficient data was accepted")
            assert client.get("/price-prediction?crop=Tomato&days=7").status_code == 200
            with test_app.app_context():
                import tempfile
                tomato = Crop.query.filter_by(name="Tomato").first()
                market_scope = {
                    "state": "Test State",
                    "district": "Test District",
                    "market": "Test Market",
                }
                observations = []
                for n in range(50):
                    observed_date = date.today() - timedelta(days=49 - n)
                    value = 24 + n * .08 + (n % 7) * .12
                    observations.append((observed_date, value))
                    db.session.add(MarketPrice(
                        crop_id=tomato.id, state=market_scope["state"],
                        district=market_scope["district"], market=market_scope["market"],
                        price=value, price_date=observed_date, is_verified=True,
                        source="SELFTEST",
                    ))
                    db.session.add(MarketPrice(
                        crop_id=tomato.id, state=market_scope["state"],
                        district=market_scope["district"], market=market_scope["market"],
                        price=value + 10, price_date=observed_date, is_verified=False,
                        source="SAMPLE-DEMO",
                    ))
                duplicate_price = observations[-1][1] + 2
                db.session.add(MarketPrice(
                    crop_id=tomato.id, state=market_scope["state"],
                    district=market_scope["district"], market=market_scope["market"],
                    price=duplicate_price, price_date=observations[-1][0],
                    is_verified=True, source="SELFTEST",
                ))
                db.session.commit()
                scoped_rows, is_sample = market_price_rows(
                    tomato.id, **market_scope
                )
                assert not is_sample and len(scoped_rows) == 51
                assert all(row.is_verified for row in scoped_rows)
                fallback_rows, fallback_is_sample = market_price_rows(
                    tomato.id, state="Unknown State", district="Unknown District",
                    market="Unknown Market",
                )
                assert not fallback_is_sample
                assert len(fallback_rows) >= 51
                observations.extend([(observations[-1][0], duplicate_price)])
                with tempfile.TemporaryDirectory() as model_dir:
                    for horizon in (7, 15, 30):
                        if horizon == 30:
                            try:
                                predict_price(
                                    [(row.price_date, row.price) for row in scoped_rows],
                                    horizon,
                                    scope={"crop_id": tomato.id, **market_scope},
                                    model_dir=model_dir,
                                )
                                raise AssertionError("30-day horizon should require at least 90 daily points")
                            except InsufficientData:
                                continue
                        result = predict_price(
                            [(row.price_date, row.price) for row in scoped_rows],
                            horizon,
                            scope={"crop_id": tomato.id, **market_scope},
                            model_dir=model_dir,
                        )
                        assert result["points"] == 50
                        assert result["validation_samples"] > 0
                        assert result["baseline_mae"] >= 0 and result["rmse"] >= 0
                        assert result["predicted_price"] is not None
                        assert result["estimate_source"] in ("model", "baseline")
                        if not result["beats_baseline"]:
                            assert result["estimate_source"] == "baseline"
                            assert result["predicted_price"] == result["forecast"][-1]
                        if result["confidence_lower"] is not None:
                            assert result["confidence_lower"] <= result["confidence_upper"]
                        else:
                            assert not result["beats_baseline"]
                        assert len(result["forecast"]) == horizon
                    metrics_path = os.path.join(model_dir, "metrics.json")
                    assert os.path.isfile(metrics_path)
                    updated_history = observations + [
                        (observations[-1][0] + timedelta(days=1), 30.0)
                    ]
                    refreshed = predict_price(
                        updated_history, 7,
                        scope={"crop_id": tomato.id, **market_scope},
                        model_dir=model_dir,
                    )
                    assert refreshed["points"] == 51
                    assert len([
                        name for name in os.listdir(model_dir)
                        if name.endswith(".joblib")
                    ]) == 1
                onion = Crop.query.filter_by(name="Onion").first()
                for n in range(35):
                    db.session.add(MarketPrice(crop_id=onion.id, price=22+n*.04, price_date=date.today()-timedelta(days=34-n), is_verified=False, source="SAMPLE-DEMO"))
                db.session.commit()
            sample_response = client.get("/price-prediction?crop=Onion&days=7")
            assert (
                sample_response.status_code == 200
                and b"SAMPLE" in sample_response.data
                and b"synthetic SAMPLE-DEMO observations" in sample_response.data
            )
            model_directory = os.path.join(ROOT, "ml_models")
            model_files_before = {
                name for name in os.listdir(model_directory)
                if name.endswith(".joblib")
            }
            metrics_path = os.path.join(model_directory, "metrics.json")
            metrics_before = None
            if os.path.isfile(metrics_path):
                with open(metrics_path, "rb") as metrics_file:
                    metrics_before = metrics_file.read()
            sample_response = client.get("/price-prediction?crop=Onion&days=15")
            assert sample_response.status_code == 200
            assert {
                name for name in os.listdir(model_directory)
                if name.endswith(".joblib")
            } == model_files_before
            metrics_after = None
            if os.path.isfile(metrics_path):
                with open(metrics_path, "rb") as metrics_file:
                    metrics_after = metrics_file.read()
            assert metrics_after == metrics_before
        def admin_route_check():
            client.get("/logout")
            client.post("/login", data={"email":os.getenv("ADMIN_EMAIL","admin@agriconnect.local"),"password":os.getenv("ADMIN_PASSWORD","Admin12345"),"csrf_token":token()})
            assert client.get("/admin").status_code == 200
            post("/admin/crops", {"name": "Mung Bean"})
            with test_app.app_context():
                assert Crop.query.filter_by(name="Mung Bean", slug="mung-bean").first()
            assert client.get("/crop/add").status_code == 403
            assert client.get("/checkout").status_code == 403
            client.get("/logout")
            assert client.get("/marketplace").status_code == 200
            assert client.get("/login").status_code == 200
            assert client.get("/").status_code == 200
        def extended_workflow_check():
            with test_app.app_context():
                farmer1 = User.query.filter_by(email="farmer@test.local").first()
                buyer = User.query.filter_by(email="buyer@test.local").first()
                crop = Crop.query.filter_by(name="Tomato").first()
                farmer2 = User(name="Farmer Two", email="farmer2@test.local", role="farmer", phone="8888888888")
                farmer2.set_password("Farmer222")
                farmer2.farmer_profile = FarmerProfile(verification_status="verified", state="Test")
                db.session.add(farmer2)
                db.session.flush()
                l2 = CropListing(crop_id=crop.id, farmer_id=farmer2.id, quantity_kg=30, price_per_kg=32,
                    location="Second farm", state="Test", harvest_date=date.today(), status="active")
                db.session.add(l2)
                bulk_req = BulkRequest(buyer_id=buyer.id,crop_id=crop.id,quantity=3,required_date=date.today()+timedelta(days=5))
                db.session.add(bulk_req)
                db.session.flush()
                q1 = BulkQuote(request_id=bulk_req.id, farmer_id=farmer1.id, quoted_price=31)
                q2 = BulkQuote(request_id=bulk_req.id, farmer_id=farmer2.id, listing_id=l2.id, quoted_price=32)
                db.session.add_all([q1,q2])
                db.session.flush()
                l1 = CropListing.query.filter_by(farmer_id=farmer1.id,crop_id=crop.id,status="active").first()
                q1.listing_id = l1.id
                quote_id = q1.id
                active_sub = Subscription(buyer_id=buyer.id, farmer_id=farmer1.id, next_due=date.today(), basket_name="Weekly sample")
                paused_sub = Subscription(buyer_id=buyer.id, farmer_id=farmer1.id, next_due=date.today(), status="paused", basket_name="Paused")
                db.session.add_all([active_sub,paused_sub])
                db.session.flush()
                db.session.add_all([BasketItem(subscription_id=active_sub.id,listing_id=l1.id,quantity=.5),BasketItem(subscription_id=paused_sub.id,listing_id=l1.id,quantity=.5)])
                sub_id=active_sub.id
                db.session.commit()
                assert Subscription.query.filter_by(status="active").filter(Subscription.next_due <= date.today()).count() >= 1
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            post("/bulk/accept/"+str(quote_id), {})
            with test_app.app_context():
                order = Order.query.filter_by(buyer_id=User.query.filter_by(email="buyer@test.local").first().id).order_by(Order.id.desc()).first()
                assert order.total == 93 and len(order.items) == 1 and order.items[0].farmer_id == User.query.filter_by(email="farmer@test.local").first().id
                existing = Order.query.filter_by(buyer_id=order.buyer_id, payment_method="cod").count()
            with test_app.app_context():
                test_app.cli.commands["run-subscriptions"].callback()
            with test_app.app_context():
                subscription = db.session.get(Subscription,sub_id)
                assert subscription.cycle_key == date.today().isoformat(), (
                    subscription.cycle_key,
                    date.today().isoformat(),
                )
                after = Order.query.filter_by(buyer_id=subscription.buyer_id,payment_method="cod").count()
                assert after == existing + 1
            with test_app.app_context():
                test_app.cli.commands["run-subscriptions"].callback()
            with test_app.app_context():
                assert Order.query.filter_by(buyer_id=subscription.buyer_id,payment_method="cod").count() == existing+1
                assert db.session.get(Subscription,sub_id).status == "active"
            # Admin-published MSP/scheme entries and reference-required subsidy transfer.
            client.get("/logout")
            client.post("/login", data={"email":os.getenv("ADMIN_EMAIL","admin@agriconnect.local"),"password":os.getenv("ADMIN_PASSWORD","Admin12345"),"csrf_token":token()})
            with test_app.app_context():
                crop_id = Crop.query.filter_by(name="Tomato").first().id
            post("/admin/support-price", {"crop_id":str(crop_id),"price":"25","valid_from":date.today().isoformat(),"source":"Test notice"})
            post("/admin/scheme", {"name":"Test scheme","description":"Support for farmers","eligibility":"Verified farmers"})
            with test_app.app_context():
                scheme = Scheme.query.filter_by(name="Test scheme").first()
                farmer_id = User.query.filter_by(email="farmer@test.local").first().id
                sub = Subsidy(farmer_id=farmer_id,scheme_id=scheme.id,amount=500,status="approved")
                db.session.add(sub)
                db.session.commit()
                subsidy_id= sub.id
            post("/farmer/subsidy/"+str(subsidy_id), {"status":"transferred"})
            with test_app.app_context():
                assert db.session.get(Subsidy,subsidy_id).status == "approved"
            post("/farmer/subsidy/"+str(subsidy_id), {"status":"transferred","reference":"DBT-TEST-1"})
            with test_app.app_context():
                assert db.session.get(Subsidy,subsidy_id).status == "transferred"
            # Complaint state transitions require admin review.
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            post("/complaints", {"subject":"Test issue","details":"Testing complaint workflow"})
            with test_app.app_context():
                complaint_id = Complaint.query.filter_by(reporter_id=User.query.filter_by(email="buyer@test.local").first().id).first().id
            client.get("/logout")
            client.post("/login", data={"email":os.getenv("ADMIN_EMAIL","admin@agriconnect.local"),"password":os.getenv("ADMIN_PASSWORD","Admin12345"),"csrf_token":token()})
            post("/admin/complaint/"+str(complaint_id), {"status":"investigating","resolution":"Under review"})
            with test_app.app_context():
                assert db.session.get(Complaint,complaint_id).status == "investigating"
        def privacy_check():
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            assert b"9999999999" not in client.get("/marketplace").data
            client.get("/logout")
            client.post("/login", data={"email":"farmer@test.local","password":"Farmer123","csrf_token":token()})
            post("/profile/phone-visibility", {"phone_public":"yes"})
            post("/profile/payout", {"payout_account":"farmer@upi"})
            client.get("/logout")
            client.post("/login", data={"email":"farmer2@test.local","password":"Farmer222","csrf_token":token()})
            post("/profile/payout", {"payout_account":"farmer@upi"})
            with test_app.app_context():
                assert FraudFlag.query.filter_by(category="duplicate_payout_account").count() >= 2
            client.get("/logout")
            client.post("/login", data={"email":"buyer@test.local","password":"Farmer123","csrf_token":token()})
            assert b"9999999999" in client.get("/marketplace").data
            client.get("/logout")
            assert b"9999999999" not in client.get("/marketplace").data
        check("Farmer, buyer and admin auth", auth_check)
        check("Fair price, listing persistence, image and marketplace", listing_check)
        check("Enquiry authorization and replies", enquiry_check)
        check("Cart, payments, COD, refunds, webhook and reviews", payment_check)
        check("Prediction insufficient data and sample labels", prediction_check)
        check("Admin and payment gateway configuration safety", admin_route_check)
        check("Subscriptions, bulk quotes, MSP, subsidy and complaints", extended_workflow_check)
        check("Phone privacy and duplicate payout fraud flags", privacy_check)
        with test_app.app_context():
            db.session.remove()
            db.engine.dispose()
        try:
            for name, ok, message in outcomes:
                click.echo(("PASS" if ok else "FAIL") + " " + name + ((": " + message) if message else ""))
            if not all(x[1] for x in outcomes):
                raise click.ClickException("Self-test failed.")
            click.echo("Self-test complete.")
        finally:
            try:
                os.remove(temp)
            except FileNotFoundError:
                pass
            for path in test_uploads:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            try:
                os.rmdir(test_upload_dir)
            except FileNotFoundError:
                pass


app = create_app()

if __name__ == "__main__":
    app.run()
