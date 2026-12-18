import os
import re
import uuid
import secrets
import logging
from datetime import datetime, timezone
from functools import wraps

import boto3
from botocore.exceptions import ClientError
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# CaptureMoments - single-file Flask backend.
# AWS mode uses DynamoDB for persistent records and S3 for optional portfolio uploads.
# SQLite mode is for local learning/testing only; set AWS_MODE=aws for AWS deployment.

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["ALLOWED_EXTENSIONS"] = {"jpg", "jpeg", "png", "webp"}

if not app.config["SECRET_KEY"]:
    raise RuntimeError("Set SECRET_KEY in your environment before starting the app.")

AWS_MODE = os.environ.get("AWS_MODE", "local").lower()
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
USERS_TABLE_NAME = os.environ.get("USERS_TABLE", "CaptureMomentsUsers")
PHOTOGRAPHERS_TABLE_NAME = os.environ.get("PHOTOGRAPHERS_TABLE", "CaptureMomentsPhotographers")
BOOKINGS_TABLE_NAME = os.environ.get("BOOKINGS_TABLE", "CaptureMomentsBookings")
S3_BUCKET = os.environ.get("S3_BUCKET", "")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "")
DATABASE_PATH = os.environ.get("DATABASE_PATH", "capturemoments_local.db")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("capturemoments")

dynamodb = None
users_table = photographers_table = bookings_table = None
s3_client = sns_client = None

if AWS_MODE == "aws":
    dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
    users_table = dynamodb.Table(USERS_TABLE_NAME)
    photographers_table = dynamodb.Table(PHOTOGRAPHERS_TABLE_NAME)
    bookings_table = dynamodb.Table(BOOKINGS_TABLE_NAME)
    s3_client = boto3.client("s3", region_name=AWS_REGION) if S3_BUCKET else None
    sns_client = boto3.client("sns", region_name=AWS_REGION) if SNS_TOPIC_ARN else None
else:
    import sqlite3
    from contextlib import closing

    def db():
        con = sqlite3.connect(DATABASE_PATH)
        con.row_factory = sqlite3.Row
        return con

    with closing(db()) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            email TEXT PRIMARY KEY, name TEXT NOT NULL, password_hash TEXT NOT NULL,
            role TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS photographers (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
            city TEXT NOT NULL, specialty TEXT NOT NULL, price REAL NOT NULL,
            bio TEXT NOT NULL, image_url TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS bookings (
            id TEXT PRIMARY KEY, user_email TEXT NOT NULL, photographer_id TEXT NOT NULL,
            event_type TEXT NOT NULL, event_date TEXT NOT NULL, location TEXT NOT NULL,
            notes TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
        );
        """)
        count = con.execute("SELECT COUNT(*) FROM photographers").fetchone()[0]
        if count == 0:
            samples = [
                ("p-101", "Aarav Photography", "aarav.demo@example.com", "Tirupati", "Wedding & Events", 12000, "Candid storytelling, weddings and family celebrations.", "https://images.unsplash.com/photo-1516035069371-THOOK"),
                ("p-102", "LensCraft Studio", "lens.demo@example.com", "Chennai", "Portraits & Fashion", 4500, "Natural portraits, professional headshots and fashion sessions.", ""),
                ("p-103", "Frame & Focus", "frame.demo@example.com", "Bengaluru", "Events & Products", 6500, "Clean event coverage and product photography.", "")
            ]
            con.executemany("INSERT INTO photographers VALUES (?,?,?,?,?,?,?,?)", samples)
            con.commit()

def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def valid_email(value):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value or ""))

def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]

app.jinja_env.globals["csrf_token"] = csrf_token

@app.before_request
def protect_post_requests():
    if request.method == "POST":
        supplied = request.form.get("_csrf", "")
        expected = session.get("_csrf", "")
        if not expected or not secrets.compare_digest(supplied, expected):
            abort(400, description="Your form session expired. Refresh the page and try again.")

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "email" not in session:
            flash("Please sign in to continue.", "warning")
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def role_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if session.get("role") not in roles:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator

def get_user(email):
    if AWS_MODE == "aws":
        try:
            return users_table.get_item(Key={"email": email}).get("Item")
        except ClientError:
            logger.exception("DynamoDB user lookup failed")
            raise
    from contextlib import closing
    with closing(db()) as con:
        row = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        return dict(row) if row else None

def create_user(email, name, password_hash, role):
    item = {"email": email, "name": name, "password_hash": password_hash,
            "role": role, "created_at": now_iso()}
    if AWS_MODE == "aws":
        users_table.put_item(Item=item, ConditionExpression="attribute_not_exists(email)")
    else:
        from contextlib import closing
        with closing(db()) as con:
            con.execute("INSERT INTO users VALUES (?,?,?,?,?)",
                        (email, name, password_hash, role, item["created_at"]))
            con.commit()

def list_photographers():
    if AWS_MODE == "aws":
        try:
            response = photographers_table.scan()
            items = response.get("Items", [])
            while response.get("LastEvaluatedKey"):
                response = photographers_table.scan(ExclusiveStartKey=response["LastEvaluatedKey"])
                items.extend(response.get("Items", []))
            return sorted(items, key=lambda x: x.get("name", "").lower())
        except ClientError:
            logger.exception("DynamoDB photographer listing failed")
            raise
    from contextlib import closing
    with closing(db()) as con:
        return [dict(x) for x in con.execute("SELECT * FROM photographers ORDER BY name")]

def get_photographer(photographer_id):
    if AWS_MODE == "aws":
        return photographers_table.get_item(Key={"photographer_id": photographer_id}).get("Item")
    from contextlib import closing
    with closing(db()) as con:
        row = con.execute("SELECT * FROM photographers WHERE id=?", (photographer_id,)).fetchone()
        return dict(row) if row else None

def create_booking(item):
    if AWS_MODE == "aws":
        bookings_table.put_item(Item=item, ConditionExpression="attribute_not_exists(booking_id)")
    else:
        from contextlib import closing
        with closing(db()) as con:
            con.execute("""INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?,?)""",
                (item["booking_id"], item["user_email"], item["photographer_id"],
                 item["event_type"], item["event_date"], item["location"],
                 item["notes"], item["status"], item["created_at"]))
            con.commit()

def list_user_bookings(email):
    if AWS_MODE == "aws":
        response = bookings_table.query(
            IndexName="user_email-created_at-index",
            KeyConditionExpression="user_email = :e",
            ExpressionAttributeValues={":e": email},
            ScanIndexForward=False
        )
        items = response.get("Items", [])
        while response.get("LastEvaluatedKey"):
            response = bookings_table.query(
                IndexName="user_email-created_at-index",
                KeyConditionExpression="user_email = :e",
                ExpressionAttributeValues={":e": email},
                ScanIndexForward=False, ExclusiveStartKey=response["LastEvaluatedKey"])
            items.extend(response.get("Items", []))
        return items
    from contextlib import closing
    with closing(db()) as con:
        return [dict(x) for x in con.execute(
            "SELECT * FROM bookings WHERE user_email=? ORDER BY created_at DESC", (email,))]

def list_photographer_bookings(email):
    if AWS_MODE == "aws":
        response = bookings_table.query(
            IndexName="photographer_email-created_at-index",
            KeyConditionExpression="photographer_email = :e",
            ExpressionAttributeValues={":e": email},
            ScanIndexForward=False
        )
        return response.get("Items", [])
    from contextlib import closing
    with closing(db()) as con:
        return [dict(x) for x in con.execute("""
            SELECT b.* FROM bookings b JOIN photographers p ON p.id=b.photographer_id
            WHERE p.email=? ORDER BY b.created_at DESC""", (email,))]

def update_booking_status(booking_id, email, status, role):
    if AWS_MODE == "aws":
        key = {"booking_id": booking_id}
        item = bookings_table.get_item(Key=key).get("Item")
        if not item:
            return False
        allowed = item.get("user_email") == email if role == "customer" else item.get("photographer_email") == email
        if not allowed:
            return False
        bookings_table.update_item(
            Key=key, UpdateExpression="SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": status})
        return True
    from contextlib import closing
    with closing(db()) as con:
        row = con.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
        if not row:
            return False
        item = dict(row)
        if role == "customer" and item["user_email"] != email:
            return False
        if role == "photographer":
            p = con.execute("SELECT email FROM photographers WHERE id=?", (item["photographer_id"],)).fetchone()
            if not p or p["email"] != email:
                return False
        con.execute("UPDATE bookings SET status=? WHERE id=?", (status, booking_id))
        con.commit()
        return True

def notify_booking(message):
    if AWS_MODE == "aws" and sns_client and SNS_TOPIC_ARN:
        try:
            sns_client.publish(TopicArn=SNS_TOPIC_ARN, Subject="CaptureMoments booking update",
                               Message=message)
        except ClientError:
            logger.exception("SNS notification failed; booking remains saved")

@app.context_processor
def common_context():
    return {"current_user": session.get("name"), "current_role": session.get("role")}

@app.route("/")
def index():
    try:
        photographers = list_photographers()
    except Exception:
        photographers = []
        flash("Photographer listings are temporarily unavailable. Check AWS configuration.", "danger")
    return render_template("index.html", photographers=photographers)

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "customer")
        if not name or len(name) > 80 or not valid_email(email) or len(password) < 8 or role not in {"customer", "photographer"}:
            flash("Enter a valid name/email, choose a role, and use a password of at least 8 characters.", "danger")
            return render_template("register.html")
        try:
            create_user(email, name, generate_password_hash(password), role)
            if role == "photographer":
                pid = "p-" + uuid.uuid4().hex[:10]
                profile = {"photographer_id": pid, "name": name, "email": email,
                           "city": request.form.get("city", "").strip()[:80] or "Not specified",
                           "specialty": request.form.get("specialty", "").strip()[:80] or "General Photography",
                           "price": 5000, "bio": "New photographer on CaptureMoments.", "image_url": ""}
                if AWS_MODE == "aws":
                    photographers_table.put_item(Item=profile)
                else:
                    from contextlib import closing
                    with closing(db()) as con:
                        con.execute("INSERT INTO photographers VALUES (?,?,?,?,?,?,?,?)",
                            (pid, name, email, profile["city"], profile["specialty"], 5000, profile["bio"], ""))
                        con.commit()
            flash("Account created successfully. Please sign in.", "success")
            return redirect(url_for("login"))
        except Exception:
            logger.exception("Registration failed")
            flash("Account could not be created. The email may already be registered or the database is unavailable.", "danger")
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        try:
            user = get_user(email)
            if user and check_password_hash(user["password_hash"], password):
                session.clear()
                session["email"] = email
                session["name"] = user["name"]
                session["role"] = user["role"]
                csrf_token()
                return redirect(url_for("dashboard"))
            flash("Incorrect email or password.", "danger")
        except Exception:
            logger.exception("Login failed")
            flash("Sign in is temporarily unavailable. Check database configuration.", "danger")
    return render_template("login.html")

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have signed out.", "success")
    return redirect(url_for("index"))

@app.route("/dashboard")
@login_required
def dashboard():
    if session["role"] == "photographer":
        bookings = list_photographer_bookings(session["email"])
        return render_template("dashboard.html", bookings=bookings, photographers=[])
    bookings = list_user_bookings(session["email"])
    photographers = list_photographers()
    return render_template("dashboard.html", bookings=bookings, photographers=photographers)

@app.route("/photographers")
def photographers():
    return render_template("photographers.html", photographers=list_photographers())

@app.route("/book/<photographer_id>", methods=["GET", "POST"])
@login_required
@role_required("customer")
def book(photographer_id):
    photographer = get_photographer(photographer_id)
    if not photographer:
        abort(404)
    if request.method == "POST":
        event_type = request.form.get("event_type", "").strip()
        event_date = request.form.get("event_date", "")
        location = request.form.get("location", "").strip()
        notes = request.form.get("notes", "").strip()
        try:
            parsed_date = datetime.strptime(event_date, "%Y-%m-%d").date()
            if parsed_date < datetime.now().date():
                raise ValueError()
        except ValueError:
            flash("Choose a valid date that is today or later.", "danger")
            return render_template("book.html", photographer=photographer, now_date=datetime.now().date().isoformat())
        if not event_type or len(event_type) > 80 or not location or len(location) > 160 or len(notes) > 1000:
            flash("Complete the required fields. Notes must be under 1,000 characters.", "danger")
            return render_template("book.html", photographer=photographer, now_date=datetime.now().date().isoformat())
        item = {"booking_id": str(uuid.uuid4()), "user_email": session["email"],
                "photographer_id": photographer_id, "photographer_email": photographer["email"],
                "customer_name": session["name"], "photographer_name": photographer["name"],
                "event_type": event_type, "event_date": event_date, "location": location,
                "notes": notes, "status": "Pending", "created_at": now_iso()}
        try:
            create_booking(item)
            notify_booking(f"New booking request from {session['name']} for {event_type} on {event_date}.")
            flash("Booking request submitted successfully.", "success")
            return redirect(url_for("dashboard"))
        except Exception:
            logger.exception("Booking creation failed")
            flash("Booking could not be saved. Check database permissions and try again.", "danger")
    return render_template("book.html", photographer=photographer, now_date=datetime.now().date().isoformat())

@app.route("/booking/<booking_id>/status", methods=["POST"])
@login_required
def booking_status(booking_id):
    status = request.form.get("status", "")
    allowed = {"Cancelled"} if session["role"] == "customer" else {"Confirmed", "Declined"}
    if status not in allowed:
        abort(400)
    try:
        if update_booking_status(booking_id, session["email"], status, session["role"]):
            flash(f"Booking marked as {status.lower()}.", "success")
        else:
            abort(404)
    except ClientError:
        logger.exception("Booking status update failed")
        flash("Could not update booking status. Check AWS permissions.", "danger")
    return redirect(url_for("dashboard"))

@app.route("/portfolio/upload", methods=["POST"])
@login_required
@role_required("photographer")
def portfolio_upload():
    if AWS_MODE != "aws" or not s3_client:
        flash("Portfolio uploads require AWS mode and an S3_BUCKET setting.", "warning")
        return redirect(url_for("dashboard"))
    file = request.files.get("photo")
    if not file or not file.filename:
        flash("Choose an image first.", "danger")
        return redirect(url_for("dashboard"))
    filename = secure_filename(file.filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in app.config["ALLOWED_EXTENSIONS"]:
        flash("Only JPG, PNG, and WEBP images are allowed.", "danger")
        return redirect(url_for("dashboard"))
    key = f"portfolio/{session['email']}/{uuid.uuid4().hex}.{ext}"
    try:
        s3_client.upload_fileobj(file, S3_BUCKET, key, ExtraArgs={"ContentType": file.mimetype})
        flash("Portfolio image uploaded to S3. Configure a CloudFront/public delivery policy before displaying it publicly.", "success")
    except ClientError:
        logger.exception("S3 upload failed")
        flash("Image upload failed. Check the bucket and IAM permissions.", "danger")
    return redirect(url_for("dashboard"))

@app.errorhandler(400)
def bad_request(error):
    return render_template("error.html", code=400, message=getattr(error, "description", "Bad request.")), 400

@app.errorhandler(403)
def forbidden(error):
    return render_template("error.html", code=403, message="You do not have permission to view this page."), 403

@app.errorhandler(404)
def not_found(error):
    return render_template("error.html", code=404, message="The requested page or booking was not found."), 404

@app.errorhandler(500)
def server_error(error):
    return render_template("error.html", code=500, message="Something went wrong. Please try again later."), 500

if __name__ == "__main__":
    # Local-only development server. Use Gunicorn behind HTTPS for deployment.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
