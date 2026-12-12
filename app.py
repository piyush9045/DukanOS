from datetime import date, datetime, timedelta
from collections import defaultdict
import csv
import io
import json
import os
import secrets

from dotenv import load_dotenv
from google import genai

from flask import (
    Flask, render_template, request, redirect, url_for, flash,
    make_response
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text, func, or_

load_dotenv()


app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
os.makedirs(app.instance_path, exist_ok=True)

database_url = os.environ.get(
    "DATABASE_URL",
    "sqlite:///" + os.path.join(app.instance_path, "dukanos.db")
)
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config.update(
    SQLALCHEMY_DATABASE_URI=database_url,
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True} if not database_url.startswith("sqlite") else {},
)

db = SQLAlchemy(app)

ALLOWED_UNITS = ["KG", "Gram", "Litre", "ML", "Packet", "Piece", "Box", "Dozen"]
PAYMENT_METHODS = ["Cash", "UPI", "Card", "Other"]


class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    category = db.Column(db.String(50), nullable=False, default="General")
    price = db.Column(db.Float, nullable=False, default=0)
    quantity = db.Column(db.Float, nullable=False, default=0)
    unit = db.Column(db.String(20), nullable=False, default="Piece")
    low_stock_threshold = db.Column(db.Float, nullable=False, default=10)
    expiry_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

    @property
    def is_low_stock(self):
        return self.quantity <= self.low_stock_threshold

    @property
    def is_out_of_stock(self):
        return self.quantity <= 0

    @property
    def expiry_status(self):
        if not self.expiry_date:
            return "none"
        days = (self.expiry_date - date.today()).days
        if days < 0:
            return "expired"
        if days <= 7:
            return "urgent"
        if days <= 30:
            return "soon"
        return "safe"


class StockMovement(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id", ondelete="SET NULL"), nullable=True)
    product_name = db.Column(db.String(100), nullable=False, default="Deleted Product")
    movement_type = db.Column(db.String(20), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    previous_stock = db.Column(db.Float, nullable=False)
    new_stock = db.Column(db.Float, nullable=False)
    note = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    product = db.relationship("Product", backref="stock_movements")


class Supplier(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(30))
    email = db.Column(db.String(120))
    company = db.Column(db.String(120))
    notes = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, server_default=db.func.now())


class Sale(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    invoice_no = db.Column(db.String(30), unique=True, nullable=False)
    customer_name = db.Column(db.String(120), default="Walk-in Customer")
    customer_phone = db.Column(db.String(30))
    subtotal = db.Column(db.Float, nullable=False, default=0)
    discount = db.Column(db.Float, nullable=False, default=0)
    total = db.Column(db.Float, nullable=False, default=0)
    payment_method = db.Column(db.String(30), default="Cash")
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    items = db.relationship("SaleItem", backref="sale", cascade="all, delete-orphan")


class SaleItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sale.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=True)
    product_name = db.Column(db.String(100), nullable=False)
    quantity = db.Column(db.Float, nullable=False)
    unit_price = db.Column(db.Float, nullable=False)
    line_total = db.Column(db.Float, nullable=False)


def record_stock_movement(product, movement_type, previous_stock, note=""):
    db.session.add(StockMovement(
        product_id=product.id,
        product_name=product.name,
        movement_type=movement_type,
        quantity=abs(product.quantity - previous_stock),
        previous_stock=previous_stock,
        new_stock=product.quantity,
        note=note,
    ))


def init_db():
    db.create_all()
    inspector = inspect(db.engine)
    tables = inspector.get_table_names()

    # Additive migrations preserve older DukanOS databases and existing records.
    if "product" in tables:
        cols = {c["name"] for c in inspector.get_columns("product")}
        with db.engine.begin() as conn:
            if "unit" not in cols:
                conn.execute(text("ALTER TABLE product ADD COLUMN unit VARCHAR(20) NOT NULL DEFAULT 'Piece'"))
            if "low_stock_threshold" not in cols:
                conn.execute(text("ALTER TABLE product ADD COLUMN low_stock_threshold FLOAT NOT NULL DEFAULT 10"))
            if "expiry_date" not in cols:
                conn.execute(text("ALTER TABLE product ADD COLUMN expiry_date DATE"))

    if "stock_movement" in tables:
        cols = {c["name"] for c in inspector.get_columns("stock_movement")}
        if "product_name" not in cols:
            with db.engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE stock_movement ADD COLUMN product_name VARCHAR(100) NOT NULL DEFAULT 'Product'"
                ))
                conn.execute(text(
                    "UPDATE stock_movement SET product_name = "
                    "(SELECT name FROM product WHERE product.id = stock_movement.product_id) "
                    "WHERE product_id IS NOT NULL"
                ))


@app.context_processor
def inject_globals():
    return {"today": date.today()}


@app.route("/")
def dashboard():
    products = Product.query.order_by(Product.name.asc()).all()
    today = date.today()
    today_start = datetime.combine(today, datetime.min.time())
    month_start = datetime.combine(today.replace(day=1), datetime.min.time())

    today_sales = db.session.query(func.coalesce(func.sum(Sale.total), 0)).filter(
        Sale.created_at >= today_start
    ).scalar() or 0
    month_sales = db.session.query(func.coalesce(func.sum(Sale.total), 0)).filter(
        Sale.created_at >= month_start
    ).scalar() or 0

    period = request.args.get("period", "this_week")
    if period == "last_week":
        week_start = today - timedelta(days=today.weekday() + 7)
    else:
        period = "this_week"
        week_start = today - timedelta(days=today.weekday())

    week_end = week_start + timedelta(days=7)
    sales_data = Sale.query.filter(
        Sale.created_at >= datetime.combine(week_start, datetime.min.time()),
        Sale.created_at < datetime.combine(week_end, datetime.min.time()),
    ).all()

    daily_sales = [0.0] * 7
    for sale in sales_data:
        index = (sale.created_at.date() - week_start).days if sale.created_at else -1
        if 0 <= index < 7:
            daily_sales[index] += sale.total

    low_stock = [p for p in products if p.is_low_stock]
    expiring = Product.query.filter(
        Product.expiry_date.isnot(None),
        Product.expiry_date <= today + timedelta(days=30),
    ).order_by(Product.expiry_date).all()
    recent_sales = Sale.query.order_by(Sale.created_at.desc()).limit(5).all()

    return render_template(
        "dashboard.html",
        products=products,
        low_stock=low_stock,
        expiring=expiring,
        today_sales=today_sales,
        month_sales=month_sales,
        recent_sales=recent_sales,
        stock_value=sum((p.price or 0) * (p.quantity or 0) for p in products),
        chart_labels=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        chart_values=daily_sales,
        chart_total=sum(daily_sales),
        chart_period=period,
    )


@app.route("/products")
def products():
    search = request.args.get("q", "").strip()
    status = request.args.get("status", "all")
    query = Product.query
    if search:
        term = f"%{search}%"
        query = query.filter(or_(Product.name.ilike(term), Product.category.ilike(term)))
    if status == "low":
        query = query.filter(Product.quantity > 0, Product.quantity <= Product.low_stock_threshold)
    elif status == "out":
        query = query.filter(Product.quantity <= 0)
    elif status == "healthy":
        query = query.filter(Product.quantity > Product.low_stock_threshold)
    filtered_products = query.order_by(Product.name.asc()).all()
    return render_template(
        "products.html", products=filtered_products, units=ALLOWED_UNITS,
        search=search, status=status, total_products=Product.query.count()
    )


def product_form_values():
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "General").strip() or "General"
    unit = request.form.get("unit", "Piece").strip()
    price = float(request.form.get("price", 0))
    quantity = float(request.form.get("quantity", 0))
    threshold = float(request.form.get("low_stock_threshold", 10))
    expiry_raw = request.form.get("expiry_date", "").strip()
    expiry = date.fromisoformat(expiry_raw) if expiry_raw else None
    if (not name or len(name) > 100 or len(category) > 50 or unit not in ALLOWED_UNITS
            or price <= 0 or quantity < 0 or threshold < 0):
        raise ValueError("Invalid product details")
    return name, category, unit, price, quantity, threshold, expiry


@app.route("/add-product", methods=["POST"])
def add_product():
    try:
        values = product_form_values()
        name, category, unit, price, quantity, threshold, expiry = values
        product = Product(
            name=name, category=category, unit=unit, price=price,
            quantity=quantity, low_stock_threshold=threshold, expiry_date=expiry
        )
        db.session.add(product)
        db.session.flush()
        record_stock_movement(product, "IN", 0, "Opening stock")
        db.session.commit()
        flash("Product added successfully.", "success")
    except (ValueError, TypeError):
        db.session.rollback()
        flash("Please enter valid product details.", "error")
    return redirect(url_for("products"))


@app.route("/edit-product/<int:product_id>", methods=["GET", "POST"])
def edit_product(product_id):
    product = db.get_or_404(Product, product_id)
    if request.method == "POST":
        try:
            name, category, unit, price, quantity, threshold, expiry = product_form_values()
            previous = product.quantity
            product.name = name
            product.category = category
            product.unit = unit
            product.price = price
            product.quantity = quantity
            product.low_stock_threshold = threshold
            product.expiry_date = expiry
            if quantity != previous:
                record_stock_movement(
                    product, "IN" if quantity > previous else "OUT",
                    previous, "Stock adjusted from product edit"
                )
            db.session.commit()
            flash("Product updated successfully.", "success")
            return redirect(url_for("products"))
        except (ValueError, TypeError):
            db.session.rollback()
            flash("Please enter valid product details.", "error")
    return render_template("edit_product.html", product=product, units=ALLOWED_UNITS)


@app.route("/delete-product/<int:product_id>", methods=["POST"])
def delete_product(product_id):
    product = db.get_or_404(Product, product_id)
    # Older SQLite databases define stock_movement.product_id as NOT NULL.
    # Remove linked movements first so deletion remains compatible with those databases.
    StockMovement.query.filter_by(product_id=product.id).delete(synchronize_session=False)
    SaleItem.query.filter_by(product_id=product.id).update(
        {"product_id": None}, synchronize_session=False
    )
    db.session.delete(product)
    db.session.commit()
    flash("Product deleted successfully.", "success")
    return redirect(url_for("products"))


@app.route("/stock-history")
def stock_history():
    movements = StockMovement.query.order_by(StockMovement.created_at.desc()).limit(500).all()
    return render_template("stock_history.html", movements=movements)


@app.route("/billing", methods=["GET", "POST"])
def billing():
    available = Product.query.filter(Product.quantity > 0).order_by(Product.name).all()
    if request.method == "POST":
        try:
            product_ids = request.form.getlist("product_id[]")
            quantities = request.form.getlist("quantity[]")
            if not product_ids or len(product_ids) != len(quantities):
                raise ValueError("Add at least one valid item")

            discount = float(request.form.get("discount", 0))
            customer = request.form.get("customer_name", "").strip() or "Walk-in Customer"
            phone = request.form.get("customer_phone", "").strip()
            method = request.form.get("payment_method", "Cash")
            if discount < 0 or method not in PAYMENT_METHODS or len(customer) > 120 or len(phone) > 30:
                raise ValueError("Invalid billing details")

            prepared = []
            requested_by_product = defaultdict(float)
            subtotal = 0.0

            for raw_id, raw_qty in zip(product_ids, quantities):
                product = db.session.get(Product, int(raw_id))
                quantity = float(raw_qty)
                if not product or quantity <= 0:
                    raise ValueError("Invalid product or quantity")
                requested_by_product[product.id] += quantity
                line_total = quantity * product.price
                subtotal += line_total
                prepared.append((product, quantity, line_total))

            for product_id, requested_qty in requested_by_product.items():
                product = db.session.get(Product, product_id)
                if requested_qty > product.quantity:
                    raise ValueError("Requested quantity exceeds available stock")

            if discount > subtotal:
                raise ValueError("Discount cannot exceed subtotal")

            invoice_no = "DK-" + datetime.now().strftime("%y%m%d%H%M%S%f")[-15:]
            sale = Sale(
                invoice_no=invoice_no, customer_name=customer, customer_phone=phone,
                subtotal=subtotal, discount=discount, total=subtotal - discount,
                payment_method=method,
            )
            db.session.add(sale)
            db.session.flush()

            for product, quantity, line_total in prepared:
                previous = product.quantity
                product.quantity -= quantity
                db.session.add(SaleItem(
                    sale_id=sale.id, product_id=product.id, product_name=product.name,
                    quantity=quantity, unit_price=product.price, line_total=line_total,
                ))
                record_stock_movement(product, "OUT", previous, f"Sold on invoice {invoice_no}")

            db.session.commit()
            flash(f"Bill {invoice_no} created successfully.", "success")
            return redirect(url_for("invoice", sale_id=sale.id))

        except (ValueError, TypeError, OverflowError):
            db.session.rollback()
            flash("Please check the selected products, quantities and discount. Stock cannot go below zero.", "error")

    return render_template("billing.html", products=available)


@app.route("/invoice/<int:sale_id>")
def invoice(sale_id):
    return render_template("invoice.html", sale=db.get_or_404(Sale, sale_id))


@app.route("/sales")
def sales():
    search = request.args.get("q", "").strip()
    payment = request.args.get("payment", "all")
    start_raw = request.args.get("start", "").strip()
    end_raw = request.args.get("end", "").strip()

    query = Sale.query
    if search:
        term = f"%{search}%"
        query = query.filter(or_(
            Sale.invoice_no.ilike(term),
            Sale.customer_name.ilike(term),
            Sale.customer_phone.ilike(term),
        ))
    if payment in PAYMENT_METHODS:
        query = query.filter(Sale.payment_method == payment)

    try:
        if start_raw:
            start_date = date.fromisoformat(start_raw)
            query = query.filter(Sale.created_at >= datetime.combine(start_date, datetime.min.time()))
        if end_raw:
            end_date = date.fromisoformat(end_raw)
            query = query.filter(Sale.created_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
        if start_raw and end_raw and date.fromisoformat(start_raw) > date.fromisoformat(end_raw):
            raise ValueError
    except ValueError:
        flash("Please choose a valid date range.", "error")
        return redirect(url_for("sales"))

    records = query.order_by(Sale.created_at.desc()).all()
    filtered_total = sum(s.total for s in records)
    all_time_total = db.session.query(func.coalesce(func.sum(Sale.total), 0)).scalar() or 0
    return render_template(
        "sales.html", sales=records, total=all_time_total,
        filtered_total=filtered_total, search=search, payment=payment,
        start_date=start_raw, end_date=end_raw, payment_methods=PAYMENT_METHODS,
    )


@app.route("/sales/export")
def export_sales():
    records = Sale.query.order_by(Sale.created_at.desc()).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Invoice", "Customer", "Phone", "Date", "Payment method", "Subtotal", "Discount", "Total"])
    for sale in records:
        writer.writerow([
            sale.invoice_no, sale.customer_name, sale.customer_phone or "",
            sale.created_at.isoformat(sep=" ") if sale.created_at else "",
            sale.payment_method, sale.subtotal, sale.discount, sale.total,
        ])
    response = make_response("\ufeff" + output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=dukanos-sales.csv"
    return response


@app.route("/suppliers", methods=["GET", "POST"])
def suppliers():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip()
        if not name or len(name) > 120:
            flash("Supplier name is required and must be under 120 characters.", "error")
        else:
            db.session.add(Supplier(
                name=name,
                phone=request.form.get("phone", "").strip()[:30],
                email=email[:120],
                company=request.form.get("company", "").strip()[:120],
                notes=request.form.get("notes", "").strip()[:300],
            ))
            db.session.commit()
            flash("Supplier saved successfully.", "success")
        return redirect(url_for("suppliers"))
    return render_template("suppliers.html", suppliers=Supplier.query.order_by(Supplier.name).all())


@app.route("/suppliers/<int:supplier_id>/edit", methods=["GET", "POST"])
def edit_supplier(supplier_id):
    supplier = db.get_or_404(Supplier, supplier_id)
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Supplier name is required.", "error")
        else:
            supplier.name = name[:120]
            supplier.company = request.form.get("company", "").strip()[:120]
            supplier.phone = request.form.get("phone", "").strip()[:30]
            supplier.email = request.form.get("email", "").strip()[:120]
            supplier.notes = request.form.get("notes", "").strip()[:300]
            db.session.commit()
            flash("Supplier updated successfully.", "success")
            return redirect(url_for("suppliers"))
    return render_template("edit_supplier.html", supplier=supplier)


@app.route("/suppliers/<int:supplier_id>/delete", methods=["POST"])
def delete_supplier(supplier_id):
    supplier = db.get_or_404(Supplier, supplier_id)
    db.session.delete(supplier)
    db.session.commit()
    flash("Supplier deleted.", "success")
    return redirect(url_for("suppliers"))


@app.route("/insights")
def insights():
    products = Product.query.all()
    low_stock = sorted(
        [p for p in products if p.is_low_stock],
        key=lambda p: (p.quantity <= 0, p.quantity - p.low_stock_threshold)
    )
    suggestions = []
    for product in low_stock:
        target = max(1, round(product.low_stock_threshold * 2 - product.quantity, 2))
        suggestions.append({
            "name": product.name,
            "message": f"Consider restocking about {target:g} {product.unit} to bring stock near twice the alert level.",
            "level": "Critical" if product.is_out_of_stock else "Watch",
        })

    today = date.today()
    expiring = Product.query.filter(
        Product.expiry_date.isnot(None),
        Product.expiry_date <= today + timedelta(days=30),
    ).order_by(Product.expiry_date).all()
    expired_count = sum(1 for p in products if p.expiry_date and p.expiry_date < today)
    out_count = sum(1 for p in products if p.is_out_of_stock)
    return render_template(
        "insights.html", suggestions=suggestions, expiring=expiring,
        products=products, expired_count=expired_count, out_count=out_count,
    )


@app.route("/reports")
def reports():
    today = date.today()
    month_start = datetime.combine(today.replace(day=1), datetime.min.time())
    month_total = db.session.query(func.coalesce(func.sum(Sale.total), 0)).filter(
        Sale.created_at >= month_start
    ).scalar() or 0
    month_count = Sale.query.filter(Sale.created_at >= month_start).count()
    all_total = db.session.query(func.coalesce(func.sum(Sale.total), 0)).scalar() or 0
    all_count = Sale.query.count()

    top = db.session.query(
        SaleItem.product_name,
        func.sum(SaleItem.quantity).label("qty"),
        func.sum(SaleItem.line_total).label("revenue"),
    ).group_by(SaleItem.product_name).order_by(
        func.sum(SaleItem.line_total).desc()
    ).limit(8).all()

    monthly_labels = []
    monthly_values = []
    for offset in range(5, -1, -1):
        month_index = today.month - 1 - offset
        year = today.year + month_index // 12
        month = month_index % 12 + 1
        start = datetime(year, month, 1)
        next_month = datetime(year + (month == 12), 1 if month == 12 else month + 1, 1)
        amount = db.session.query(func.coalesce(func.sum(Sale.total), 0)).filter(
            Sale.created_at >= start, Sale.created_at < next_month
        ).scalar() or 0
        monthly_labels.append(start.strftime("%b"))
        monthly_values.append(float(amount))

    return render_template(
        "reports.html", month_total=month_total, month_count=month_count,
        all_total=all_total, all_count=all_count, top=top,
        monthly_labels=monthly_labels, monthly_values=monthly_values,
    )



@app.route("/ai-assistant")
def ai_assistant():
    return render_template("ai_assistant.html")


def build_store_context():
    """Build a compact, factual snapshot from the current store database."""
    products = Product.query.order_by(Product.name.asc()).all()
    sales_total = db.session.query(func.coalesce(func.sum(Sale.total), 0)).scalar() or 0
    sales_count = Sale.query.count()
    today = date.today()
    month_start = datetime.combine(today.replace(day=1), datetime.min.time())
    month_sales = db.session.query(func.coalesce(func.sum(Sale.total), 0)).filter(
        Sale.created_at >= month_start
    ).scalar() or 0

    low = [
        {"name": p.name, "stock": p.quantity, "unit": p.unit,
         "threshold": p.low_stock_threshold}
        for p in products if p.is_low_stock
    ][:30]
    expiring = [
        {"name": p.name, "expiry": p.expiry_date.isoformat(),
         "stock": p.quantity, "unit": p.unit}
        for p in products if p.expiry_date and p.expiry_date <= today + timedelta(days=30)
    ][:30]
    top_products = db.session.query(
        SaleItem.product_name,
        func.sum(SaleItem.quantity).label("qty"),
        func.sum(SaleItem.line_total).label("revenue"),
    ).group_by(SaleItem.product_name).order_by(
        func.sum(SaleItem.quantity).desc()
    ).limit(10).all()

    return {
        "snapshot_date": today.isoformat(),
        "product_count": len(products),
        "inventory_value_at_current_price": round(
            sum((p.price or 0) * (p.quantity or 0) for p in products), 2
        ),
        "all_time_sales_revenue": round(float(sales_total), 2),
        "all_time_invoice_count": sales_count,
        "current_month_revenue": round(float(month_sales), 2),
        "low_stock_products": low,
        "products_expiring_within_30_days": expiring,
        "top_selling_products_by_quantity": [
            {"name": row[0], "quantity_sold": float(row[1] or 0),
             "sales_value": round(float(row[2] or 0), 2)}
            for row in top_products
        ],
    }
@app.route("/api/ai-chat", methods=["POST"])
def ai_chat():
    # Check Gemini API key
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        return {
            "error": "Gemini API key is not configured. Check your .env file."
        }, 503

    # Read incoming request
    data = request.get_json(silent=True) or {}

    question = data.get("message", "").strip()

    if not question:
        return {"error": "Please enter a message."}, 400

    if len(question) > 1200:
        return {"error": "Message is too long. Keep it under 1200 characters."}, 400

    # Read conversation history
    raw_history = data.get("history", [])
    history = []

    if isinstance(raw_history, list):
        for item in raw_history[-4:]:

            if not isinstance(item, dict):
                continue

            role = item.get("role")
            content = item.get("content")

            if role in ("user", "assistant") and isinstance(content, str):
                history.append({
                    "role": role,
                    "content": content[:1200]
                })

    try:
        # Connect to Gemini
        client = genai.Client(api_key=api_key)

        # Get store information
        store_context = build_store_context()

        instructions = (
            "You are DukanOS AI, a retail assistant for an Indian kirana store. "
            "Use the supplied store data as the source of truth. "
            "Never invent stock, sales, prices or dates. "
            "Reply in concise Hindi, Hinglish or English based on the user. "
            "Give practical and actionable answers. "
            "Do not claim to modify store records. "
            "Keep customer and supplier contact details confidential. "
            "Currency is INR."
        )

        # Prepare conversation
        conversation_parts = []

        for item in history:
            role = "ASSISTANT" if item["role"] == "assistant" else "USER"

            conversation_parts.append(
                f"{role}: {item['content']}"
            )

        conversation_parts.append(f"USER: {question}")

        prompt = (
            instructions
            + "\n\nSTORE DATA:\n"
            + json.dumps(store_context, ensure_ascii=False)
            + "\n\nCONVERSATION:\n"
            + "\n".join(conversation_parts)
            + "\n\nASSISTANT:"
        )

        # Generate Gemini response
        response = client.models.generate_content(
    model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    contents=prompt,
    config={
        "max_output_tokens": 200,
    }
)

        answer = response.text or "I could not generate a response. Please try again."

        return {"reply": answer}, 200

    except Exception:
        app.logger.exception("DukanOS Gemini request failed")

        return {
            "error": "AI Assistant is temporarily unavailable. Please try again."
        }, 502


@app.route("/health")
def health():
    return {"status": "ok"}, 200


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="The page you requested could not be found."), 404


@app.errorhandler(500)
def server_error(_error):
    db.session.rollback()
    return render_template("error.html", code=500, message="Something went wrong. Please try again."), 500


with app.app_context():
    init_db()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG", "0") == "1")
